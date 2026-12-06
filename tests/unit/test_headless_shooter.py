"""Pruebas unitarias del rodaje por lotes: flujos de motor, capturas y guardarraíles.

Todo se ejercita con un cliente falso: ningún test abre una sesión real ni
consume créditos de Reactor.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from reactor_sdk import ReactorStatus, RateLimitedError

from reactor_studio.infrastructure.headless_shooter import (
    BatchShootError,
    HeadlessShooter,
)
from reactor_studio.infrastructure.reactor_client import AsyncLoop, BudgetExceededError, CostMeter

LONGLIVE = "reactor/longlive-v2"
OMNI = "reactor/fast-h3-omni"


class FakeClient:
    """Stand-in del cliente Reactor: emite mensajes guionizados por comando."""

    instances: list["FakeClient"] = []

    def __init__(
        self,
        *,
        model_name: str,
        jwt: str,
        fire_ready: bool = True,
        fail_connects: int = 0,
        retry_after_ms: float | None = None,
    ) -> None:
        self.model_name = model_name
        self.jwt = jwt
        self.fire_ready = fire_ready
        self.fail_connects = fail_connects
        self.retry_after_ms = retry_after_ms
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.uploads: list[tuple[str | None, str | None, bytes]] = []
        self.downloads: list[tuple[float, Path]] = []
        self.connected = False
        self.disconnected = False
        self.emissions: dict[str, list[dict[str, Any]]] = {}
        self._status_handlers: dict[Any, list[Any]] = {}
        self._message_handlers: list[Any] = []
        FakeClient.instances.append(self)

    def on_status(self, status: Any):
        def register(fn: Any) -> Any:
            self._status_handlers.setdefault(status, []).append(fn)
            return fn

        return register

    def on_message(self, fn: Any) -> Any:
        self._message_handlers.append(fn)
        return fn

    def on_error(self, fn: Any) -> Any:
        return fn

    async def connect(self) -> None:
        if self.fail_connects > 0:
            self.fail_connects -= 1
            raise RateLimitedError("demasiadas sesiones abiertas", retry_after_ms=self.retry_after_ms)
        self.connected = True
        if self.fire_ready:
            for handler in self._status_handlers.get(ReactorStatus.READY, []):
                handler(None)

    def get_session_id(self) -> str:
        return "sesion-lotes-01"

    async def send_command(self, command: str, data: dict[str, Any]) -> None:
        self.commands.append((command, dict(data)))
        for message in self.emissions.get(command, []):
            for handler in self._message_handlers:
                handler(message)

    async def upload_file(self, payload: bytes, name: str | None = None, mime_type: str | None = None):
        self.uploads.append((name, mime_type, payload))
        return {"id": f"file-{len(self.uploads)}"}

    async def download_clip(self, seconds: float, path: Path) -> None:
        target = Path(path)
        self.downloads.append((seconds, target))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    async def disconnect(self) -> None:
        self.disconnected = True


def longlive_plan() -> dict[str, Any]:
    return {
        "model": LONGLIVE,
        "aspect": None,
        "plan": [
            {
                "command": "set_shot",
                "scene_id": "s1",
                "scene_title": "Una",
                "at_session_chunk": 0,
                "chunks": 2,
                "data": {"prompt": "a"},
            },
            {
                "command": "schedule_shot",
                "scene_id": "s2",
                "scene_title": "Dos",
                "at_session_chunk": 2,
                "chunks": 2,
                "data": {"prompt": "b"},
            },
        ],
    }


def omni_plan() -> dict[str, Any]:
    return {
        "model": OMNI,
        "aspect": "16:9",
        "plan": [
            {
                "command": "enqueue",
                "scene_id": "s1",
                "scene_title": "Una",
                "data": {"seconds": 8.0, "reference_images": ["Picture:r1"], "metadata": "s1"},
            },
            {
                "command": "enqueue",
                "scene_id": "s2",
                "scene_title": "Dos",
                "data": {
                    "seconds": 8.0,
                    "first_frame_image": "Keyframe:r2",
                    "continue_from_clip_id": "PREVIOUS_CLIP_ID",
                    "continue_mode": "latent",
                    "metadata": "s2",
                },
            },
        ],
    }


def chunk_messages() -> list[dict[str, Any]]:
    return [
        {"type": "chunk_complete", "data": {"session_chunk": 2}},
        {"type": "chunk_complete", "data": {"session_chunk": 4}},
        {"type": "generation_complete", "data": {"total_chunks": 4}},
    ]


def clip_messages(clip_id: str) -> list[dict[str, Any]]:
    return [
        {"type": "clip_generated", "data": {"clip": {"clip_id": clip_id, "seconds": 8.0}}},
        {"type": "clip_finished", "data": {"clip": {"clip_id": clip_id, "seconds": 8.0}}},
    ]


class HeadlessShooterTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeClient.instances.clear()
        self._tmp = tempfile.TemporaryDirectory(prefix="batch-")
        self.tmp = Path(self._tmp.name)
        self.loop = AsyncLoop(name="test-batch")

    def tearDown(self) -> None:
        self.loop.stop()
        self._tmp.cleanup()

    def make_shooter(self, model: str, meter: CostMeter | None = None, **kwargs: Any) -> HeadlessShooter:
        factory = kwargs.pop("client_factory", None) or (
            lambda **client_kwargs: FakeClient(**client_kwargs)
        )
        kwargs.setdefault("connect_backoff", 0.01)
        return HeadlessShooter(
            self.loop,
            model=model,
            jwt="jwt-de-prueba",
            meter=meter,
            reference_loader=lambda rid: (f"{rid}.png", "image/png", b"pngbytes"),
            client_factory=factory,
            **kwargs,
        )

    def destination_for(self, entry: dict[str, Any], seconds: float) -> Path:
        return self.tmp / "out" / f"{entry['scene_id']}.mp4"

    def test_longlive_captures_at_chunk_boundaries_and_disconnects(self) -> None:
        def factory(**client_kwargs: Any) -> FakeClient:
            client = FakeClient(**client_kwargs)
            client.emissions["start"] = chunk_messages()
            return client

        shooter = self.make_shooter(LONGLIVE, client_factory=factory)
        result = shooter.shoot(longlive_plan(), self.destination_for)

        client = FakeClient.instances[0]
        self.assertTrue(client.connected)
        self.assertTrue(client.disconnected)
        self.assertEqual([command for command, _ in client.commands], ["set_shot", "start", "schedule_shot"])
        self.assertEqual(len(client.downloads), 2)
        self.assertEqual([round(seconds, 3) for seconds, _ in client.downloads], [2.417, 2.417])
        self.assertEqual([take.scene_id for take in result.takes], ["s1", "s2"])
        for take in result.takes:
            self.assertTrue(take.path.exists())
        self.assertEqual(result.session_id, "sesion-lotes-01")
        self.assertEqual(result.warnings, [])

    def test_longlive_warns_when_a_boundary_is_never_crossed(self) -> None:
        def factory(**client_kwargs: Any) -> FakeClient:
            client = FakeClient(**client_kwargs)
            client.emissions["start"] = [
                {"type": "chunk_complete", "data": {"session_chunk": 2}},
                {"type": "generation_complete", "data": {"total_chunks": 2}},
            ]
            return client

        shooter = self.make_shooter(LONGLIVE, client_factory=factory)
        result = shooter.shoot(longlive_plan(), self.destination_for)

        self.assertEqual([take.scene_id for take in result.takes], ["s1"])
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("Dos", result.warnings[0])
        self.assertTrue(FakeClient.instances[0].disconnected)

    def test_omni_chains_clips_and_uploads_references(self) -> None:
        def factory(**client_kwargs: Any) -> FakeClient:
            client = FakeClient(**client_kwargs)
            client.emissions["enqueue"] = clip_messages("clip-1")
            return client

        shooter = self.make_shooter(OMNI, client_factory=factory)
        result = shooter.shoot(omni_plan(), self.destination_for)

        client = FakeClient.instances[0]
        commands = [command for command, _ in client.commands]
        self.assertEqual(commands, ["set_canvas", "set_autoplay", "set_flush_on_clip_end", "enqueue", "enqueue"])
        first = dict(client.commands[3][1])
        second = dict(client.commands[4][1])
        self.assertEqual(first["reference_images"], [{"id": "file-1"}])
        self.assertNotIn("continue_from_clip_id", first)
        self.assertEqual(second["continue_from_clip_id"], "clip-1")
        self.assertEqual(second["continue_mode"], "latent")
        self.assertEqual(second["first_frame_image"], {"id": "file-2"})
        self.assertEqual(client.uploads[0], ("r1.png", "image/png", b"pngbytes"))
        self.assertEqual([take.clip_id for take in result.takes], ["clip-1", "clip-1"])
        self.assertTrue(client.disconnected)

    def test_budget_ceiling_stops_the_shoot_and_disconnects(self) -> None:
        meter = CostMeter(10.0, ceiling_usd=0.0)

        def factory(**client_kwargs: Any) -> FakeClient:
            client = FakeClient(**client_kwargs)
            client.emissions["start"] = chunk_messages()
            return client

        shooter = self.make_shooter(LONGLIVE, meter=meter, client_factory=factory)
        with self.assertRaises(BudgetExceededError):
            shooter.shoot(longlive_plan(), self.destination_for)

        self.assertTrue(FakeClient.instances[0].disconnected)

    def test_command_error_aborts_the_shoot(self) -> None:
        def factory(**client_kwargs: Any) -> FakeClient:
            client = FakeClient(**client_kwargs)
            client.emissions["start"] = [
                {"type": "command_error", "data": {"command": "start", "reason": "sin saldo"}}
            ]
            return client

        shooter = self.make_shooter(LONGLIVE, client_factory=factory)
        with self.assertRaises(BatchShootError) as caught:
            shooter.shoot(longlive_plan(), self.destination_for)

        self.assertIn("sin saldo", str(caught.exception))
        self.assertTrue(FakeClient.instances[0].disconnected)

    def test_a_session_that_never_reaches_ready_is_abandoned(self) -> None:
        shooter = self.make_shooter(
            LONGLIVE,
            client_factory=lambda **kwargs: FakeClient(fire_ready=False, **kwargs),
            ready_timeout=0.2,
        )
        with self.assertRaises(BatchShootError):
            shooter.shoot(longlive_plan(), self.destination_for)

        self.assertTrue(FakeClient.instances[0].disconnected)

    def test_an_empty_plan_is_refused_before_connecting(self) -> None:
        shooter = self.make_shooter(LONGLIVE)
        with self.assertRaises(BatchShootError):
            shooter.shoot({"model": LONGLIVE, "plan": []}, self.destination_for)

        self.assertEqual(FakeClient.instances, [])

    def test_rate_limited_connect_is_retried_and_then_succeeds(self) -> None:
        remaining = [2]

        def factory(**client_kwargs: Any) -> FakeClient:
            fail = 1 if remaining[0] > 0 else 0
            remaining[0] -= fail
            client = FakeClient(fail_connects=fail, retry_after_ms=5, **client_kwargs)
            client.emissions["start"] = chunk_messages()
            return client

        shooter = self.make_shooter(LONGLIVE, client_factory=factory)
        result = shooter.shoot(longlive_plan(), self.destination_for)

        self.assertEqual(len(FakeClient.instances), 3)
        self.assertTrue(FakeClient.instances[0].disconnected)
        self.assertTrue(FakeClient.instances[-1].connected)
        self.assertTrue(FakeClient.instances[-1].disconnected)
        self.assertEqual(len(result.takes), 2)

    def test_rate_limited_beyond_the_attempts_raises_a_clear_message(self) -> None:
        shooter = self.make_shooter(
            LONGLIVE,
            client_factory=lambda **kwargs: FakeClient(fail_connects=99, **kwargs),
        )
        with self.assertRaises(BatchShootError) as caught:
            shooter.shoot(longlive_plan(), self.destination_for)

        self.assertIn("RATE_LIMITED", str(caught.exception))
        self.assertIn("ráfaga de 3", str(caught.exception))
        self.assertEqual(len(FakeClient.instances), 4)
        self.assertTrue(all(client.disconnected for client in FakeClient.instances))


if __name__ == "__main__":
    unittest.main()
