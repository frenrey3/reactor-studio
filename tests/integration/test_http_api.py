"""Pruebas de integración del servidor HTTP local, SSE y seguridad.

Arrancan el servidor real en un puerto efímero y hablan con él por HTTP. No se
consume ningún crédito de Reactor ni de Meta: no hay claves configuradas.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reactor_studio.application.events import EventBus
from reactor_studio.application.session_manager import SessionManager
from reactor_studio.application.studio_service import StudioService
from reactor_studio.config import REACTOR_CONCURRENT_SESSION_LIMIT, RuntimeSettings
from reactor_studio.infrastructure.reactor_client import PricingCache, ReactorClientError
from reactor_studio.presentation.http_server import create_studio_server

LONGLIVE = "reactor/longlive-v2"
OMNI = "reactor/fast-h3-omni"

# PNG transparente de 1×1 px, suficiente para ejercitar la bóveda de referencias.
ONE_PIXEL_PNG = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _offline_fetcher(**_kwargs: Any) -> dict[str, Any]:
    raise ReactorClientError("sin red en tests")


class ServerHarness:
    """Runs StudioService + StudioHTTPServer on an ephemeral port for one test."""

    def __init__(self, *, max_body_bytes: int = 24 * 1024 * 1024) -> None:
        self._max_body_bytes = max_body_bytes
        self._tmp = tempfile.TemporaryDirectory(prefix="reactor-studio-test-")
        root = Path(self._tmp.name)
        (root / "web").mkdir(parents=True, exist_ok=True)
        (root / "web" / "index.html").write_text("<!doctype html><title>Studio</title>", encoding="utf-8")
        (root / "outputs").mkdir(parents=True, exist_ok=True)
        (root / "data" / "references").mkdir(parents=True, exist_ok=True)

        self.settings = RuntimeSettings(
            project_root=root,
            state_path=root / "data" / "project.json",
            references_dir=root / "data" / "references",
            schemas_dir=root / "data" / "schemas",
            outputs_dir=root / "outputs",
            web_dir=root / "web",
            host="127.0.0.1",
            port=0,
            idle_disconnect_seconds=5,
        )
        events = EventBus()
        pricing = PricingCache(
            fallback={
                LONGLIVE: {"credits_per_sec": 17, "usd_per_sec": 0.0017},
                OMNI: {"credits_per_sec": 250, "usd_per_sec": 0.025},
            },
            fetcher=_offline_fetcher,
        )
        sessions = SessionManager(
            events=events,
            pricing=pricing,
            key_provider=lambda: None,
            outputs_dir=self.settings.outputs_dir,
            idle_seconds=5,
            autostart_watchdog=False,
        )
        self.service = StudioService(
            settings=self.settings,
            sessions=sessions,
            pricing=pricing,
            auto_read_env=False,
        )
        self.server = create_studio_server(
            self.service, host="127.0.0.1", port=0, max_body_bytes=max_body_bytes
        )
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "ServerHarness":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5)
        self._tmp.cleanup()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any, bytes]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        request = urllib.request.Request(self.base + path, data=data, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read()
            status = error.code
            error.close()

        if b"text/event-stream" in raw[:200] or path == "/api/events":
            return status, None, raw
        try:
            return status, json.loads(raw.decode("utf-8")), raw
        except (UnicodeDecodeError, json.JSONDecodeError):
            return status, None, raw


class BootstrapTest(unittest.TestCase):
    def test_bootstrap_exposes_capabilities_without_secrets(self) -> None:
        with ServerHarness() as harness:
            status, payload, raw = harness.request("GET", "/api/bootstrap")

        self.assertEqual(status, 200)
        self.assertIn("version", payload)
        self.assertEqual(len(payload["state"]["scenes"]), 1)
        models = {model["id"] for model in payload["capabilities"]["models"]}
        self.assertEqual(models, {LONGLIVE, OMNI})
        self.assertFalse(payload["capabilities"]["reactor_configured"])
        self.assertFalse(payload["capabilities"]["meta_configured"])
        self.assertFalse(payload["session"]["attached"])
        text = raw.decode("utf-8").lower()
        self.assertNotIn("rk_", text)

    def test_static_index_is_served(self) -> None:
        with ServerHarness() as harness:
            status, _payload, raw = harness.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<title>Studio</title>", raw)

    def test_unknown_api_route_is_404(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("GET", "/api/inexistente")
        self.assertEqual(status, 404)
        self.assertEqual(payload["code"], "not_found")


class SceneApiTest(unittest.TestCase):
    def test_scene_crud_and_validation(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("POST", "/api/scenes", {"title": "Faro"})
            self.assertEqual(status, 201)
            scene_id = payload["scene"]["id"]

            status, payload, _raw = harness.request(
                "PATCH", f"/api/scenes/{scene_id}", {"prompt": "Un faro al atardecer", "duration": 10.125}
            )
            self.assertEqual(status, 200)
            self.assertEqual(payload["scene"]["prompt"], "Un faro al atardecer")

            status, payload, _raw = harness.request("PATCH", f"/api/scenes/{scene_id}", {"prompt": "x" * 5001})
            self.assertEqual(status, 422)
            self.assertEqual(payload["code"], "validation_error")

            status, _payload, _raw = harness.request("DELETE", f"/api/scenes/{scene_id}")
            self.assertEqual(status, 200)

            status, payload, _raw = harness.request("DELETE", "/api/scenes/no-existe")
            self.assertEqual(status, 404)

    def test_last_scene_cannot_be_deleted(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("GET", "/api/state")
            only_scene = payload["scenes"][0]["id"]
            status, payload, _raw = harness.request("DELETE", f"/api/scenes/{only_scene}")
            self.assertEqual(status, 409)
            self.assertEqual(payload["code"], "last_scene")

    def test_reorder_requires_the_full_set(self) -> None:
        with ServerHarness() as harness:
            harness.request("POST", "/api/scenes", {"title": "B"})
            _status, payload, _raw = harness.request("GET", "/api/state")
            ids = [scene["id"] for scene in payload["scenes"]]

            status, _payload, _raw = harness.request("PUT", "/api/scenes/reorder", {"scene_ids": list(reversed(ids))})
            self.assertEqual(status, 200)

            status, payload, _raw = harness.request("PUT", "/api/scenes/reorder", {"scene_ids": ids[:1]})
            self.assertEqual(status, 422)

    def test_model_switch_reconciles_capabilities(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request(
                "POST", "/api/references", {"data_uri": ONE_PIXEL_PNG, "label": "Cara"}
            )
            ref_id = payload["reference"]["id"]

            _status, payload, _raw = harness.request("POST", "/api/scenes", {"title": "Omni"})
            scene_id = payload["scene"]["id"]
            harness.request("PATCH", f"/api/scenes/{scene_id}", {"model": OMNI})
            harness.request("PATCH", f"/api/scenes/{scene_id}", {"reference_ids": [ref_id]})

            status, payload, _raw = harness.request("PATCH", f"/api/scenes/{scene_id}", {"model": LONGLIVE})
            self.assertEqual(status, 200)
            self.assertEqual(payload["scene"]["reference_ids"], [])
            self.assertFalse(payload["scene"]["generate_audio"])
            self.assertIn("no acepta", payload["notice"] or "")


class ShootPlanTest(unittest.TestCase):
    def test_longlive_plan_schedules_chunks(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request("GET", "/api/state")
            first = payload["scenes"][0]["id"]
            harness.request("PATCH", f"/api/scenes/{first}", {"model": LONGLIVE, "prompt": "Un faro", "duration": 10})
            harness.request("POST", "/api/scenes", {"title": "B"})
            _status, payload, _raw = harness.request("GET", "/api/state")
            second = payload["scenes"][1]["id"]
            harness.request(
                "PATCH", f"/api/scenes/{second}", {"model": LONGLIVE, "prompt": "Olas", "duration": 10, "cut": "hard"}
            )

            status, plan, _raw = harness.request("POST", "/api/shoot-plan", {"model": LONGLIVE})
            self.assertEqual(status, 200)
            self.assertEqual(plan["scene_count"], 2)
            self.assertEqual(plan["plan"][0]["command"], "set_shot")
            self.assertEqual(plan["plan"][1]["command"], "schedule_scene_cut")
            self.assertEqual(plan["plan"][1]["at_session_chunk"], plan["plan"][0]["chunks"])
            self.assertIsNotNone(plan["estimated_usd"])

    def test_omni_plan_carries_reference_placeholders(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request(
                "POST", "/api/references", {"data_uri": ONE_PIXEL_PNG, "label": "Cara"}
            )
            ref_id = payload["reference"]["id"]
            _status, payload, _raw = harness.request("POST", "/api/scenes", {"title": "Toma"})
            scene_id = payload["scene"]["id"]
            harness.request("PATCH", f"/api/scenes/{scene_id}", {"model": OMNI, "prompt": "Un faro", "duration": 8.0})
            harness.request("PATCH", f"/api/scenes/{scene_id}", {"reference_ids": [ref_id]})

            status, plan, _raw = harness.request(
                "POST", "/api/shoot-plan", {"model": OMNI, "scene_ids": [scene_id]}
            )
            self.assertEqual(status, 200)
            entry = plan["plan"][0]
            self.assertEqual(entry["command"], "enqueue")
            self.assertEqual(entry["data"]["seconds"], 8.0)
            self.assertEqual(entry["data"]["metadata"], scene_id)
            self.assertEqual(entry["data"]["reference_images"], [f"Picture:{ref_id}"])
            self.assertEqual(plan["aspect"], "16:9")

    def test_mixed_models_are_rejected(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request("POST", "/api/scenes", {"title": "Omni"})
            scene_id = payload["scene"]["id"]
            harness.request("PATCH", f"/api/scenes/{scene_id}", {"model": OMNI, "prompt": "Un faro"})

            status, payload, _raw = harness.request("POST", "/api/shoot-plan", {"model": LONGLIVE})
            self.assertEqual(status, 422)
            self.assertEqual(payload["code"], "model_mismatch")

    def test_empty_prompt_is_rejected(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("POST", "/api/shoot-plan", {"model": OMNI})
            self.assertEqual(status, 422)
            self.assertEqual(payload["code"], "empty_prompt")

    def test_delete_take_removes_record_and_mp4(self) -> None:
        with ServerHarness() as harness:
            _status, state, _raw = harness.request("GET", "/api/state")
            scene = state["scenes"][0]
            mp4 = harness.settings.outputs_dir / "reactor_deadbeef.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
            harness.service._state["takes"].append(
                {
                    "id": "deadbeef-1234",
                    "scene_id": scene["id"],
                    "scene_title": scene["title"],
                    "model": OMNI,
                    "duration": 8.0,
                    "resolution": "1344x768",
                    "status": "completed",
                    "output_path": str(mp4),
                }
            )
            harness.service._persist_locked()

            req = urllib.request.Request(f"{harness.base}/api/takes/deadbeef-1234/video?download=1")
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("attachment", resp.headers.get("Content-Disposition", ""))
                self.assertTrue(resp.read().startswith(b"\x00\x00\x00\x18ftyp"))

            status, payload, _raw = harness.request("DELETE", "/api/takes/deadbeef-1234")
            self.assertEqual(status, 200)
            self.assertEqual(payload["deleted_id"], "deadbeef-1234")
            self.assertFalse(mp4.exists())
            _status, state, _raw = harness.request("GET", "/api/state")
            self.assertEqual(state["takes"], [])


class ReferenceAndScriptTest(unittest.TestCase):
    def test_reference_roundtrip(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/references", {"data_uri": ONE_PIXEL_PNG, "label": "Cara del farero"}
            )
            self.assertEqual(status, 201)
            ref_id = payload["reference"]["id"]
            self.assertEqual(payload["reference"]["media"], "image")
            self.assertTrue(payload["reference"]["exists"])

            status, _payload, raw = harness.request("GET", f"/api/references/{ref_id}/file")
            self.assertEqual(status, 200)
            self.assertTrue(raw.startswith(b"\x89PNG"))

            status, _payload, _raw = harness.request("DELETE", f"/api/references/{ref_id}")
            self.assertEqual(status, 200)
            status, _payload, _raw = harness.request("GET", f"/api/references/{ref_id}/file")
            self.assertEqual(status, 404)

    def test_invalid_reference_is_rejected(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/references", {"data_uri": "data:text/plain;base64,aG9sYQ=="}
            )
            self.assertEqual(status, 422)
            self.assertEqual(payload["code"], "invalid_reference")

    def test_script_preview_and_import(self) -> None:
        script = "# Escena 1 · Faro\nUn faro al atardecer.\n\n# Escena 2 · Mar\nOlas rompiendo."
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/scripts/preview", {"filename": "g.md", "content": script}
            )
            self.assertEqual(status, 200)
            self.assertEqual(payload["scene_count"], 2)

            status, payload, _raw = harness.request(
                "POST", "/api/scripts/import", {"filename": "g.md", "content": script, "target": "both"}
            )
            self.assertEqual(status, 201)
            self.assertEqual(len(payload["imported_scenes"]), 2)
            self.assertTrue(payload["bible_updated"])

    def test_empty_script_is_rejected(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/scripts/preview", {"filename": "g.txt", "content": "  "}
            )
            self.assertEqual(status, 422)
            self.assertEqual(payload["code"], "script_parse_error")


class CostGuardTest(unittest.TestCase):
    def test_capture_requires_confirmation(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request("GET", "/api/state")
            scene_id = payload["scenes"][0]["id"]
            status, payload, _raw = harness.request(
                "POST", "/api/takes", {"scene_id": scene_id, "confirmed": False}
            )
            self.assertEqual(status, 400)
            self.assertEqual(payload["code"], "confirmation_required")

    def test_capture_without_session_is_conflict(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request("GET", "/api/state")
            scene_id = payload["scenes"][0]["id"]
            status, payload, _raw = harness.request(
                "POST", "/api/takes", {"scene_id": scene_id, "confirmed": True}
            )
            self.assertEqual(status, 409)
            self.assertEqual(payload["code"], "not_attached")

    def test_capture_timeout_marks_take_failed_instead_of_leaving_it_capturing(self) -> None:
        with ServerHarness() as harness:
            _status, state, _raw = harness.request("GET", "/api/state")
            scene = state["scenes"][0]
            sessions = harness.service.sessions
            sessions._recorder = object()
            sessions._session_id = "sesion-timeout"
            sessions._model = scene["model"]

            with patch.object(sessions, "capture_clip", side_effect=TimeoutError):
                status, payload, _raw = harness.request(
                    "POST", "/api/takes", {"scene_id": scene["id"], "confirmed": True}
                )

            self.assertEqual(status, 504)
            self.assertEqual(payload["code"], "capture_timeout")
            _status, state, _raw = harness.request("GET", "/api/state")
            self.assertEqual(state["takes"][0]["status"], "failed")
            self.assertTrue(state["takes"][0]["error"])

    def test_session_token_requires_a_key(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("POST", "/api/session/token", {"model": LONGLIVE})
            self.assertEqual(status, 503)
            self.assertEqual(payload["code"], "missing_api_key")

    def test_session_token_with_session_id_mints_a_bound_token(self) -> None:
        """El navegador necesita un token vinculado para actuar sobre su propia sesión."""
        with ServerHarness() as harness:
            sessions = harness.service.sessions
            creating: list[tuple[Any, ...]] = []
            bound: list[tuple[Any, ...]] = []

            def token_minter(api_key: str, models: list[str], **kwargs: Any) -> dict[str, Any]:
                creating.append((api_key, models, kwargs))
                return {"jwt": "jwt-creador", "expires_at": 1}

            def bound_minter(api_key: str, model: str, session_id: str, **kwargs: Any) -> dict[str, Any]:
                bound.append((api_key, model, session_id, kwargs))
                return {"jwt": "jwt-vinculado", "expires_at": 1}

            sessions._key_provider = lambda: "rk_clave_de_prueba"
            sessions._token_minter = token_minter
            sessions._bound_minter = bound_minter

            status, payload, _raw = harness.request(
                "POST", "/api/session/token", {"model": OMNI, "session_id": "sesion-abc"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(payload["jwt"], "jwt-vinculado")
            self.assertEqual(payload["session_id"], "sesion-abc")
            self.assertEqual(bound[0][:3], ("rk_clave_de_prueba", OMNI, "sesion-abc"))
            self.assertEqual(creating, [])

            status, payload, _raw = harness.request("POST", "/api/session/token", {"model": OMNI})
            self.assertEqual(status, 200)
            self.assertEqual(payload["jwt"], "jwt-creador")
            self.assertNotIn("session_id", payload)
            self.assertEqual(len(creating), 1)

    def test_batch_shoot_requires_confirmation(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("POST", "/api/shoot-batch", {"model": LONGLIVE})
            self.assertEqual(status, 400)
            self.assertEqual(payload["code"], "confirmation_required")

    def test_batch_shoot_without_key_is_503(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/shoot-batch", {"model": LONGLIVE, "confirmed": True}
            )
            self.assertEqual(status, 503)
            self.assertEqual(payload["code"], "missing_api_key")

    def test_batch_shoot_reports_full_concurrent_capacity(self) -> None:
        with ServerHarness() as harness:
            harness.service.sessions._key_provider = lambda: "rk_test_key"
            active_sessions = [
                {"session_id": f"session-{index}", "model": LONGLIVE, "state": "active"}
                for index in range(REACTOR_CONCURRENT_SESSION_LIMIT)
            ]
            with patch(
                "reactor_studio.application.studio_service.list_active_sessions",
                return_value=active_sessions,
            ):
                status, payload, _raw = harness.request(
                    "POST", "/api/shoot-batch", {"model": LONGLIVE, "confirmed": True}
                )

            self.assertEqual(status, 429)
            self.assertEqual(payload["code"], "concurrent_session_limit")
            self.assertIn("session-", payload["error"])

    def test_live_sessions_require_a_key(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("GET", "/api/reactor/sessions")
            self.assertEqual(status, 503)
            self.assertEqual(payload["code"], "missing_api_key")

    def test_terminating_a_foreign_session_requires_a_key(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request(
                "POST", "/api/reactor/sessions/sesion-1/terminate", {"model": LONGLIVE}
            )
            self.assertEqual(status, 503)
            self.assertEqual(payload["code"], "missing_api_key")

    def test_terminate_without_session_is_conflict(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("POST", "/api/session/terminate", {})
            self.assertEqual(status, 409)
            self.assertEqual(payload["code"], "not_attached")

    def test_assistant_requires_confirmation_and_key(self) -> None:
        with ServerHarness() as harness:
            _status, payload, _raw = harness.request("GET", "/api/state")
            scene_id = payload["scenes"][0]["id"]
            status, payload, _raw = harness.request(
                "POST",
                "/api/assistant/consult",
                {"scene_id": scene_id, "task": "Proponer ideas de escena", "confirmed": False},
            )
            self.assertEqual(status, 400)
            self.assertEqual(payload["code"], "confirmation_required")

            status, payload, _raw = harness.request(
                "POST",
                "/api/assistant/consult",
                {"scene_id": scene_id, "task": "Proponer ideas de escena", "confirmed": True},
            )
            self.assertEqual(status, 422)


class SecurityTest(unittest.TestCase):
    def test_foreign_origin_is_rejected_on_mutations(self) -> None:
        with ServerHarness() as harness:
            status, _payload, _raw = harness.request(
                "POST", "/api/scenes", {"title": "X"}, headers={"Origin": "http://evil.example"}
            )
            self.assertEqual(status, 403)

    def test_local_origin_is_allowed(self) -> None:
        with ServerHarness() as harness:
            status, _payload, _raw = harness.request(
                "POST", "/api/scenes", {"title": "X"}, headers={"Origin": "http://127.0.0.1:8766"}
            )
            self.assertEqual(status, 201)

    def test_path_traversal_is_blocked(self) -> None:
        with ServerHarness() as harness:
            for path in ("/../pyproject.toml", "/..%2f..%2fpyproject.toml", "/%2e%2e/config.py"):
                status, _payload, raw = harness.request("GET", path)
                self.assertIn(status, (404, 301, 302), msg=f"{path} devolvió {status}")
                self.assertNotIn(b"build-system", raw)

    def test_missing_take_video_is_404(self) -> None:
        with ServerHarness() as harness:
            status, payload, _raw = harness.request("GET", "/api/takes/no-existe/video")
            self.assertEqual(status, 404)

    def test_oversized_body_is_rejected(self) -> None:
        # Con un límite pequeño y configurable se prueba el 413 sin mover decenas de MB.
        with ServerHarness(max_body_bytes=1024) as harness:
            status, _payload, _raw = harness.request(
                "POST", "/api/bible", {"character_bible": "x" * 4096}
            )
            self.assertEqual(status, 413)


class SseTest(unittest.TestCase):
    def test_event_stream_delivers_telemetry(self) -> None:
        with ServerHarness() as harness:
            request = urllib.request.Request(harness.base + "/api/events")
            with urllib.request.urlopen(request, timeout=10) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("text/event-stream", response.headers.get("Content-Type", ""))
                harness.service.events.emit_telemetry("OK", "TEST", "hola-sse")
                # read1 devuelve en cuanto hay datos, sin bloquearse hasta llenar el buffer.
                chunks = b""
                for _ in range(200):
                    if b"hola-sse" in chunks:
                        break
                    chunk = response.read1(4096)
                    if not chunk:
                        break
                    chunks += chunk
            self.assertIn(b"hola-sse", chunks)


if __name__ == "__main__":
    unittest.main()
