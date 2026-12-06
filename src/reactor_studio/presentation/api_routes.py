"""REST API route dispatcher for Reactor Studio."""

from __future__ import annotations

import re
from typing import Any

from reactor_studio.application.studio_service import StudioError, StudioService
from reactor_studio.config import DEFAULT_MODEL

_SCENE_ID_RE = re.compile(r"^/api/scenes/([^/]+)$")
_SCENE_CHUNKS_RE = re.compile(r"^/api/scenes/([^/]+)/chunks$")
_TAKE_ASSIGN_RE = re.compile(r"^/api/takes/([^/]+)/assign$")
_TAKE_OPEN_RE = re.compile(r"^/api/takes/([^/]+)/open$")
_TAKE_VIDEO_RE = re.compile(r"^/api/takes/([^/]+)/video$")
_TAKE_ID_RE = re.compile(r"^/api/takes/([^/]+)$")
_REF_ID_RE = re.compile(r"^/api/references/([^/]+)$")
_REF_FILE_RE = re.compile(r"^/api/references/([^/]+)/file$")
_REACTOR_SESSION_KILL_RE = re.compile(r"^/api/reactor/sessions/([^/]+)/terminate$")


def match_video_route(path: str) -> str | None:
    match = _TAKE_VIDEO_RE.match(path)
    return match.group(1) if match else None


def match_reference_file_route(path: str) -> str | None:
    match = _REF_FILE_RE.match(path)
    return match.group(1) if match else None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def dispatch_api_request(
    service: StudioService,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Route an API request to StudioService and return (http_status, json_payload)."""
    data = body if isinstance(body, dict) else {}

    # ── Bootstrap, estado y tarifas ──
    if method == "GET" and path == "/api/bootstrap":
        return 200, service.get_bootstrap()

    if method == "GET" and path == "/api/state":
        return 200, service.get_state()

    if method == "GET" and path == "/api/pricing":
        return 200, service.get_pricing()

    if method == "POST" and path == "/api/credentials/reload":
        return 200, service.reload_credentials()

    # ── Sesión Reactor en vivo ──
    if method == "GET" and path == "/api/session":
        return 200, service.session_snapshot()

    if method == "POST" and path == "/api/session/token":
        model = str(data.get("model") or DEFAULT_MODEL)
        raw_session = data.get("session_id")
        session_id = str(raw_session).strip() if raw_session else None
        return 200, service.session_token(model, session_id)

    if method == "POST" and path == "/api/session/attach":
        return 200, service.session_attach(
            str(data.get("session_id") or ""), str(data.get("model") or DEFAULT_MODEL)
        )

    if method == "POST" and path == "/api/session/heartbeat":
        return 200, service.session_heartbeat()

    if method == "POST" and path == "/api/session/detach":
        return 200, service.session_detach(terminate=bool(data.get("terminate", False)))

    if method == "POST" and path == "/api/session/terminate":
        return 200, service.session_terminate()

    if method == "GET" and path == "/api/reactor/sessions":
        return 200, service.reactor_live_sessions()

    reactor_kill = _REACTOR_SESSION_KILL_RE.match(path)
    if method == "POST" and reactor_kill:
        return 200, service.terminate_reactor_session(
            reactor_kill.group(1), str(data.get("model") or "")
        )

    # ── Plan de rodaje ──
    if method == "POST" and path == "/api/shoot-plan":
        raw_ids = data.get("scene_ids")
        scene_ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else None
        return 200, service.build_shoot_plan(str(data.get("model") or DEFAULT_MODEL), scene_ids)

    if method == "POST" and path == "/api/shoot-batch":
        raw_ids = data.get("scene_ids")
        scene_ids = [str(item) for item in raw_ids] if isinstance(raw_ids, list) else None
        return 200, service.shoot_batch(
            str(data.get("model") or DEFAULT_MODEL),
            scene_ids,
            confirmed=bool(data.get("confirmed", False)),
        )

    # ── Escenas ──
    if method == "POST" and path == "/api/scenes":
        scene = service.create_scene(
            title=data.get("title"), duplicate_from_id=data.get("duplicate_from_id")
        )
        return 201, {"scene": scene}

    if method == "PUT" and path == "/api/scenes/reorder":
        return 200, {"scenes": service.reorder_scenes(data.get("scene_ids", []))}

    scene_chunks = _SCENE_CHUNKS_RE.match(path)
    if method == "GET" and scene_chunks:
        return 200, service.scene_chunks(scene_chunks.group(1))

    scene_match = _SCENE_ID_RE.match(path)
    if scene_match:
        scene_id = scene_match.group(1)
        if method == "PATCH":
            return 200, service.update_scene(scene_id, data)
        if method == "DELETE":
            return 200, service.delete_scene(scene_id)

    # ── Biblia de continuidad ──
    if method == "PUT" and path == "/api/bible":
        return 200, service.update_character_bible(data.get("character_bible", ""))

    # ── Bóveda de referencias ──
    if method == "POST" and path == "/api/references":
        ref = service.add_reference(
            data_uri=str(data.get("data_uri") or ""),
            label=str(data.get("label") or ""),
            kind=str(data.get("kind") or "image"),
            source_name=str(data.get("source_name") or ""),
            timestamp_sec=_as_float(data.get("timestamp_sec")),
            width=data.get("width") if isinstance(data.get("width"), int) else None,
            height=data.get("height") if isinstance(data.get("height"), int) else None,
        )
        return 201, {"reference": ref}

    ref_match = _REF_ID_RE.match(path)
    if method == "DELETE" and ref_match:
        return 200, service.delete_reference(ref_match.group(1))

    # ── Importador de guiones ──
    if method == "POST" and path == "/api/scripts/preview":
        return 200, service.preview_script(
            filename=str(data.get("filename") or "guion.txt"),
            content=str(data.get("content") or ""),
            model=str(data.get("model") or DEFAULT_MODEL),
        )

    if method == "POST" and path == "/api/scripts/import":
        resolution = data.get("resolution")
        return 201, service.import_script(
            filename=str(data.get("filename") or "guion.txt"),
            content=str(data.get("content") or ""),
            target=str(data.get("target") or "scenes"),
            model=str(data.get("model") or DEFAULT_MODEL),
            resolution=str(resolution) if isinstance(resolution, str) and resolution else None,
            replace_empty_scene=bool(data.get("replace_empty_scene", True)),
        )

    # ── Asistente creativo Meta ──
    if method == "POST" and path == "/api/assistant/consult":
        raw_refs = data.get("reference_ids")
        return 200, service.consult_assistant(
            scene_id=str(data.get("scene_id") or ""),
            task=str(data.get("task") or ""),
            question=str(data.get("question") or ""),
            character_bible=data.get("character_bible"),
            reference_ids=[str(item) for item in raw_refs] if isinstance(raw_refs, list) else [],
            confirmed=bool(data.get("confirmed", False)),
        )

    if method == "POST" and path == "/api/assistant/apply":
        scene = service.apply_assistant_prompt(
            scene_id=str(data.get("scene_id") or ""),
            expected_original_prompt=str(data.get("expected_original_prompt", "")),
            proposed_prompt=str(data.get("proposed_prompt", "")),
            confirmed=bool(data.get("confirmed", False)),
        )
        return 200, {"scene": scene}

    # ── Tomas ──
    if method == "POST" and path == "/api/takes":
        take = service.capture_take(
            str(data.get("scene_id") or ""),
            seconds=_as_float(data.get("seconds")),
            confirmed=bool(data.get("confirmed", False)),
        )
        return 201, {"take": take}

    if method == "POST" and path == "/api/takes/full":
        take = service.capture_session_take(
            str(data.get("scene_id") or ""), confirmed=bool(data.get("confirmed", False))
        )
        return 201, {"take": take}

    take_assign = _TAKE_ASSIGN_RE.match(path)
    if method == "POST" and take_assign:
        return 200, service.assign_take_to_scene(take_assign.group(1), str(data.get("scene_id") or ""))

    take_open = _TAKE_OPEN_RE.match(path)
    if method == "POST" and take_open:
        return 200, service.open_take_in_system_player(take_open.group(1))

    take_video = _TAKE_VIDEO_RE.match(path)
    if method == "DELETE" and take_video:
        return 200, service.delete_take_video(take_video.group(1))

    take_match = _TAKE_ID_RE.match(path)
    if method == "DELETE" and take_match:
        return 200, service.delete_take(take_match.group(1))

    raise StudioError(f"Ruta API no encontrada: {method} {path}", status_code=404, code="not_found")
