"""Pruebas unitarias del SessionManager: tokens, adjunción y guardarraíles de coste.

Todo se ejercita con dobles: ningún test abre una sesión real ni consume créditos.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from reactor_studio.application.events import EventBus
from reactor_studio.application.session_manager import SessionManager, SessionManagerError
from reactor_studio.infrastructure.reactor_client import PricingCache, ReactorClientError

LONGLIVE = "reactor/longlive-v2"
OMNI = "reactor/fast-h3-omni"
FAKE_KEY = "rk_clave_de_prueba"


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeRecorder:
    """Stand-in for SessionRecorder that never touches the network."""

    instances: list["FakeRecorder"] = []

    def __init__(self, loop: Any, *, model: str, session_id: str, jwt: str) -> None:
        self.loop = loop
        self.model = model
        self.session_id = session_id
        self.jwt = jwt
        self.attached = False
        self.detached = False
        self.clips: list[tuple[float, str]] = []
        self.frames = 3
        self.messages = {"chunk_complete": 2}
        self.last_error = None
        FakeRecorder.instances.append(self)

    def attach(self) -> None:
        self.attached = True

    def detach(self) -> None:
        self.detached = True

    def record_clip(self, seconds: float, path: Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        self.clips.append((seconds, str(target)))
        return target

    def record_full(self, path: Path) -> Path:
        return self.record_clip(0.0, path)

    def stats(self) -> dict[str, Any]:
        return {"rtt_ms": 42.0, "candidate_type": "prflx"}


class FailingRecorder(FakeRecorder):
    def attach(self) -> None:
        from reactor_studio.infrastructure.reactor_client import ReactorSessionError

        raise ReactorSessionError("no se pudo adjuntar")


def make_manager(
    tmp: Path,
    *,
    key: str | None = FAKE_KEY,
    idle_seconds: int = 30,
    budget: float = 5.0,
    clock: FakeClock | None = None,
    recorder_factory: Any = FakeRecorder,
) -> tuple[SessionManager, dict[str, Any], EventBus]:
    events = EventBus()
    pricing = PricingCache(
        fallback={LONGLIVE: {"credits_per_sec": 17, "usd_per_sec": 0.0017}, OMNI: {"credits_per_sec": 250, "usd_per_sec": 0.025}},
        fetcher=lambda **_kwargs: (_ for _ in ()).throw(ReactorClientError("offline")),
    )
    calls: dict[str, Any] = {"tokens": [], "bound": [], "terminated": []}

    def token_minter(api_key, models, **kwargs):
        calls["tokens"].append((api_key, models, kwargs))
        return {"jwt": "jwt-primario", "expires_at": 9999999999}

    def bound_minter(api_key, model, session_id, **kwargs):
        calls["bound"].append((api_key, model, session_id, kwargs))
        return {"jwt": "jwt-bound", "expires_at": 9999999999}

    def terminator(api_key, model, session_id, **kwargs):
        calls["terminated"].append((api_key, model, session_id))

    manager = SessionManager(
        events=events,
        pricing=pricing,
        key_provider=lambda: key,
        outputs_dir=tmp / "outputs",
        idle_seconds=idle_seconds,
        budget_ceiling_usd=budget,
        token_minter=token_minter,
        bound_minter=bound_minter,
        terminator=terminator,
        recorder_factory=recorder_factory,
        loop=object(),
        clock=clock or FakeClock(),
        autostart_watchdog=False,
    )
    return manager, calls, events


class TokenTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeRecorder.instances.clear()
        self._tmp = tempfile.TemporaryDirectory(prefix="sm-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_key_is_503(self) -> None:
        manager, _calls, _events = make_manager(self.tmp, key=None)
        with self.assertRaises(SessionManagerError) as caught:
            manager.browser_token(LONGLIVE)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.code, "missing_api_key")

    def test_token_is_scoped_to_one_model_and_one_session(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        token = manager.browser_token(OMNI)

        self.assertEqual(token["jwt"], "jwt-primario")
        api_key, models, kwargs = calls["tokens"][0]
        self.assertEqual(api_key, FAKE_KEY)
        self.assertEqual(models, [OMNI])
        self.assertEqual(kwargs["max_sessions"], 1)
        self.assertLessEqual(kwargs["max_session_duration_seconds"], 86400)

    def test_invalid_model_is_rejected(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        with self.assertRaises(SessionManagerError) as caught:
            manager.browser_token("sin-barra")
        self.assertEqual(caught.exception.status_code, 422)

    def test_binding_a_session_uses_the_bound_minter(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        token = manager.browser_token(OMNI, "sesion-abc")

        self.assertEqual(token["jwt"], "jwt-bound")
        self.assertEqual(token["session_id"], "sesion-abc")
        self.assertEqual(calls["tokens"], [])
        api_key, model, session_id, _kwargs = calls["bound"][0]
        self.assertEqual((api_key, model, session_id), (FAKE_KEY, OMNI, "sesion-abc"))

    def test_blank_session_id_still_mints_a_creating_token(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        token = manager.browser_token(OMNI, "   ")

        self.assertEqual(token["jwt"], "jwt-primario")
        self.assertNotIn("session_id", token)
        self.assertEqual(calls["bound"], [])
        self.assertEqual(len(calls["tokens"]), 1)

    def test_invalid_model_is_rejected_before_binding(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        with self.assertRaises(SessionManagerError) as caught:
            manager.browser_token("sin-barra", "sesion-abc")
        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(calls["bound"], [])

    def test_bound_token_failure_becomes_502_without_leaking_the_key(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)

        def failing(*_args, **_kwargs):
            raise ReactorClientError("la sesión ya está cerrada")

        manager._bound_minter = failing
        with self.assertRaises(SessionManagerError) as caught:
            manager.browser_token(OMNI, "sesion-abc")
        self.assertEqual(caught.exception.status_code, 502)
        self.assertEqual(caught.exception.code, "token_error")
        self.assertNotIn(FAKE_KEY, caught.exception.message)

    def test_upstream_token_failure_becomes_502(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)

        def failing(*_args, **_kwargs):
            raise ReactorClientError("saldo agotado")

        manager._token_minter = failing
        with self.assertRaises(SessionManagerError) as caught:
            manager.browser_token(LONGLIVE)
        self.assertEqual(caught.exception.status_code, 502)
        self.assertNotIn(FAKE_KEY, caught.exception.message)


class AttachTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeRecorder.instances.clear()
        self._tmp = tempfile.TemporaryDirectory(prefix="sm-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_attach_uses_a_bound_token_for_the_same_session(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        snapshot = manager.attach("sesion-abc", LONGLIVE)

        self.assertTrue(snapshot["attached"])
        self.assertEqual(snapshot["session_id"], "sesion-abc")
        api_key, model, session_id, _kwargs = calls["bound"][0]
        self.assertEqual((api_key, model, session_id), (FAKE_KEY, LONGLIVE, "sesion-abc"))
        self.assertTrue(FakeRecorder.instances[0].attached)

    def test_attach_requires_session_id(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        with self.assertRaises(SessionManagerError) as caught:
            manager.attach("  ", LONGLIVE)
        self.assertEqual(caught.exception.status_code, 422)

    def test_second_session_is_rejected_while_attached(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        with self.assertRaises(SessionManagerError) as caught:
            manager.attach("sesion-2", LONGLIVE)
        self.assertEqual(caught.exception.code, "already_attached")

    def test_attaching_the_same_session_is_idempotent(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        snapshot = manager.attach("sesion-1", LONGLIVE)
        self.assertTrue(snapshot["attached"])
        self.assertEqual(len(FakeRecorder.instances), 1)

    def test_failed_attach_does_not_leave_a_session_attached(self) -> None:
        manager, _calls, _events = make_manager(self.tmp, recorder_factory=FailingRecorder)
        with self.assertRaises(SessionManagerError) as caught:
            manager.attach("sesion-1", LONGLIVE)
        self.assertEqual(caught.exception.code, "attach_failed")
        self.assertFalse(manager.attached)

    def test_detach_releases_the_recorder_without_killing_the_session(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        result = manager.detach()

        self.assertTrue(result["detached"])
        self.assertFalse(manager.attached)
        self.assertTrue(FakeRecorder.instances[0].detached)
        self.assertEqual(calls["terminated"], [])

    def test_detach_with_terminate_calls_the_kill_switch(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        manager.detach(terminate=True)
        self.assertEqual(calls["terminated"], [(FAKE_KEY, LONGLIVE, "sesion-1")])

    def test_terminate_without_session_is_conflict(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        with self.assertRaises(SessionManagerError) as caught:
            manager.terminate()
        self.assertEqual(caught.exception.code, "not_attached")


class CaptureTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeRecorder.instances.clear()
        self._tmp = tempfile.TemporaryDirectory(prefix="sm-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_capture_without_session_is_conflict(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        with self.assertRaises(SessionManagerError) as caught:
            manager.capture_clip(8.0, self.tmp / "outputs" / "t.mp4")
        self.assertEqual(caught.exception.code, "not_attached")

    def test_capture_writes_the_file_and_resets_idle(self) -> None:
        clock = FakeClock()
        manager, _calls, _events = make_manager(self.tmp, clock=clock)
        manager.attach("sesion-1", LONGLIVE)
        clock.advance(10)

        destination = self.tmp / "outputs" / "toma.mp4"
        path = manager.capture_clip(8.0, destination)

        self.assertTrue(Path(path).exists())
        self.assertEqual(FakeRecorder.instances[0].clips[0][0], 8.0)
        self.assertEqual(manager.snapshot()["idle_for_seconds"], 0.0)

    def test_non_positive_duration_is_rejected(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        with self.assertRaises(SessionManagerError) as caught:
            manager.capture_clip(0, self.tmp / "outputs" / "t.mp4")
        self.assertEqual(caught.exception.status_code, 422)

    def test_stats_come_from_the_recorder(self) -> None:
        manager, _calls, _events = make_manager(self.tmp)
        manager.attach("sesion-1", LONGLIVE)
        snapshot = manager.snapshot(include_stats=True)
        self.assertEqual(snapshot["connection"]["rtt_ms"], 42.0)
        self.assertEqual(snapshot["recorder"]["frames"], 3)


class GuardrailTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeRecorder.instances.clear()
        self._tmp = tempfile.TemporaryDirectory(prefix="sm-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_budget_ceiling_terminates_the_session(self) -> None:
        manager, calls, _events = make_manager(self.tmp, budget=0.0)
        manager.attach("sesion-1", LONGLIVE)
        manager._patrol()

        self.assertEqual(calls["terminated"], [(FAKE_KEY, LONGLIVE, "sesion-1")])
        self.assertFalse(manager.attached)

    def test_budget_warning_fires_at_eighty_percent(self) -> None:
        manager, calls, events = make_manager(self.tmp, budget=1.0)
        manager.attach("sesion-1", LONGLIVE)
        # Gasto fijado entre el 80 % y el techo: aviso sí, corte no. Sin depender del reloj.
        manager._meter._rate = 1.0
        manager._meter._accumulated = 0.85
        manager._patrol()

        self.assertEqual(calls["terminated"], [], "Por debajo del techo no debe terminar la sesión.")
        self.assertTrue(manager.attached)
        messages = " ".join(entry["message"] for entry in events.recent_telemetry())
        self.assertIn("techo de $1.00", messages)

    def test_idle_timeout_terminates_the_session(self) -> None:
        clock = FakeClock()
        manager, calls, _events = make_manager(self.tmp, idle_seconds=30, clock=clock)
        manager.attach("sesion-1", LONGLIVE)

        clock.advance(20)
        manager._patrol()
        self.assertEqual(calls["terminated"], [], "Aún dentro del límite no debe terminar.")

        clock.advance(15)
        manager._patrol()
        self.assertEqual(calls["terminated"], [(FAKE_KEY, LONGLIVE, "sesion-1")])
        self.assertFalse(manager.attached)

    def test_heartbeat_prevents_the_idle_kill(self) -> None:
        clock = FakeClock()
        manager, calls, _events = make_manager(self.tmp, idle_seconds=30, clock=clock)
        manager.attach("sesion-1", LONGLIVE)

        for _ in range(4):
            clock.advance(20)
            manager.touch()
            manager._patrol()

        self.assertEqual(calls["terminated"], [])
        self.assertTrue(manager.attached)

    def test_patrol_is_a_noop_without_a_session(self) -> None:
        manager, calls, _events = make_manager(self.tmp)
        manager._patrol()
        self.assertEqual(calls["terminated"], [])


if __name__ == "__main__":
    unittest.main()
