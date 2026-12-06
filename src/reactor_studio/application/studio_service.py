"""Central application facade coordinating state, references, scripts, sessions, takes, and SSE."""

from __future__ import annotations

import copy
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reactor_studio import __version__
from reactor_studio.application.assistant_service import AssistantService
from reactor_studio.application.events import EventBus
from reactor_studio.application.session_manager import SessionManager, SessionManagerError
from reactor_studio.config import (
    DEFAULT_MODEL,
    DEFAULT_RESOLUTION,
    MAX_BIBLE_CHARS,
    MAX_PROMPT_CHARS,
    MAX_VISION_REFERENCES,
    MODEL_BY_ID,
    REACTOR_CONCURRENT_SESSION_LIMIT,
    RESOLUTION_LABELS,
    RuntimeSettings,
    STUDIO_MODELS,
)
from reactor_studio.domain.models import (
    TAKE_CAPTURING,
    TAKE_COMPLETED,
    TAKE_FAILED,
    DomainValidationError,
    build_enqueue_payload,
    build_shot_plan,
    new_scene,
    new_take,
    seconds_to_chunks,
    validate_scene_update,
)
from reactor_studio.domain.presets import CINEMATOGRAPHY_PRESETS, TASK_OPTIONS
from reactor_studio.domain.script_parser import parse_script_document
from reactor_studio.infrastructure.meta_client import MetaAPIError, MetaClient
from reactor_studio.infrastructure.headless_shooter import (
    BatchShootError,
    HeadlessShooter,
)
from reactor_studio.infrastructure.reactor_client import (
    AsyncLoop,
    BudgetExceededError,
    CostMeter,
    PricingCache,
    ReactorClientError,
    list_active_sessions,
    terminate_session,
)
from reactor_studio.infrastructure.reference_store import ReferenceStore
from reactor_studio.infrastructure.storage import ProjectRepository


class StudioError(Exception):
    """Domain or application error with an HTTP-friendly status code."""

    def __init__(self, message: str, status_code: int = 400, code: str = "studio_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class StudioService:
    """Thread-safe service boundary consumed by the HTTP/SSE presentation layer."""

    def __init__(
        self,
        settings: RuntimeSettings | None = None,
        *,
        meta_client: MetaClient | None = None,
        sessions: SessionManager | None = None,
        pricing: PricingCache | None = None,
        auto_read_env: bool = True,
    ) -> None:
        self.settings = settings or RuntimeSettings()
        self.repository = ProjectRepository(self.settings.state_path)
        self.references = ReferenceStore(self.settings.references_dir)
        self.events = EventBus()
        self.pricing = pricing or PricingCache(fallback=self._fallback_rates())
        self._lock = threading.RLock()
        self._batch_loop: AsyncLoop | None = None
        self._active_capture_ids: set[str] = set()

        if meta_client is None and auto_read_env:
            meta_key = self.settings.read_meta_api_key()
            if meta_key:
                meta_client = MetaClient(meta_key, model=self.settings.read_meta_model())

        self.assistant = AssistantService(meta_client)
        self.sessions = sessions or SessionManager(
            events=self.events,
            pricing=self.pricing,
            key_provider=self.settings.read_reactor_api_key,
            outputs_dir=self.settings.outputs_dir,
            idle_seconds=self.settings.idle_disconnect_seconds,
            budget_ceiling_usd=self.settings.session_budget_ceiling_usd,
            max_session_duration_seconds=self.settings.max_session_duration_seconds,
        )

        self._state = self.repository.load()
        recovered_takes = 0
        for take in self._state.get("takes", []):
            if take.get("status") == TAKE_CAPTURING:
                take["status"] = TAKE_FAILED
                take["error"] = "Captura interrumpida al cerrar el estudio."
                take["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                recovered_takes += 1
        if recovered_takes:
            self._persist_locked()
        self.events.emit_telemetry(
            "INFO",
            "BOOT",
            f"Reactor Studio v{__version__} inicializado · {len(self._state['scenes'])} escena(s) · "
            f"{len(self._state.get('references', []))} referencia(s) · {len(self._state.get('takes', []))} toma(s).",
        )
        if self.sessions.is_configured():
            self.events.emit_telemetry("OK", "REACTOR", "REACTOR_API_KEY detectada en memoria.")
        else:
            self.events.emit_telemetry("WARN", "REACTOR", "REACTOR_API_KEY no configurada · rodaje en modo espera.")
        if self.assistant.is_configured:
            self.events.emit_telemetry(
                "OK", "META", f"MODEL_API_KEY detectada en memoria · modelo {self.assistant.model_name}."
            )
        else:
            self.events.emit_telemetry("WARN", "META", "MODEL_API_KEY no configurada · asistente creativo inactivo.")

        pricing_error = self.pricing.last_error()
        if pricing_error:
            self.events.emit_telemetry("WARN", "COSTE", f"Tarifas en modo local: {pricing_error}")

    @staticmethod
    def _fallback_rates() -> dict[str, dict[str, float]]:
        return {
            str(spec["id"]): {
                "credits_per_sec": float(spec.get("credits_per_sec") or 0.0),
                "usd_per_sec": float(spec.get("usd_per_sec") or 0.0),
            }
            for spec in STUDIO_MODELS
        }

    # ── Bootstrap & estado ────────────────────────────────────────────────

    def get_bootstrap(self) -> dict[str, Any]:
        """Return full studio snapshot, model specs, presets, pricing, and status (no keys)."""
        with self._lock:
            return {
                "version": __version__,
                "state": self._serialize_state(),
                "capabilities": {
                    "reactor_configured": self.sessions.is_configured(),
                    "meta_configured": self.assistant.is_configured,
                    "meta_model": self.assistant.model_name or self.settings.read_meta_model(),
                    "models": self._decorate_models(),
                    "default_model": DEFAULT_MODEL,
                    "resolution_labels": dict(RESOLUTION_LABELS),
                    "assistant_tasks": list(TASK_OPTIONS),
                    "presets": list(CINEMATOGRAPHY_PRESETS),
                    "limits": {
                        "max_prompt_chars": MAX_PROMPT_CHARS,
                        "max_bible_chars": MAX_BIBLE_CHARS,
                        "max_vision_references": MAX_VISION_REFERENCES,
                    },
                },
                "session": self.sessions.snapshot(),
                "telemetry": self.events.recent_telemetry(),
            }

    def _decorate_models(self) -> list[dict[str, Any]]:
        rates = self.pricing.rates()
        decorated: list[dict[str, Any]] = []
        for spec in STUDIO_MODELS:
            entry = dict(spec)
            model_id = str(entry["id"])
            live_rate = rates.get(model_id)
            if isinstance(live_rate, dict):
                entry["credits_per_sec"] = live_rate.get("credits_per_sec", entry["credits_per_sec"])
                entry["usd_per_sec"] = live_rate.get("usd_per_sec", entry["usd_per_sec"])
            entry["resolution_labels"] = {
                resolution: RESOLUTION_LABELS.get(resolution, resolution)
                for resolution in entry.get("resolutions", ())  # type: ignore[union-attr]
            }
            decorated.append(entry)
        return decorated

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._serialize_state()

    def get_pricing(self) -> dict[str, Any]:
        rates = self.pricing.rates()
        return {"models": rates, "error": self.pricing.last_error()}

    def reload_credentials(self) -> dict[str, Any]:
        """Re-read REACTOR_API_KEY / MODEL_API_KEY / META_MODEL from process or Windows User env."""
        with self._lock:
            meta_key = self.settings.read_meta_api_key()
            meta_model = self.settings.read_meta_model()
            self.assistant.client = MetaClient(meta_key, model=meta_model) if meta_key else None

            if self.sessions.is_configured():
                self.events.emit_telemetry("OK", "REACTOR", "REACTOR_API_KEY recargada en memoria.")
            else:
                self.events.emit_telemetry("WARN", "REACTOR", "REACTOR_API_KEY sigue sin configurarse.")

            if self.assistant.is_configured:
                self.events.emit_telemetry(
                    "OK", "META", f"MODEL_API_KEY recargada en memoria · modelo {self.assistant.model_name}."
                )
            else:
                self.events.emit_telemetry("WARN", "META", "MODEL_API_KEY sigue sin configurarse.")

            return self.get_bootstrap()

    # ── CRUD de escenas ───────────────────────────────────────────────────

    def create_scene(self, title: str | None = None, *, duplicate_from_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            if duplicate_from_id:
                source = self._find_scene(duplicate_from_id)
                scene = copy.deepcopy(source)
                scene["id"] = str(uuid.uuid4())
                scene["title"] = (title or f"{source['title']} (Copia)").strip()[:160]
            else:
                existing_titles = {
                    str(item.get("title") or "").strip().casefold() for item in self._state["scenes"]
                }
                next_number = len(self._state["scenes"]) + 1
                default_title = f"Escena {next_number}"
                while default_title.casefold() in existing_titles:
                    next_number += 1
                    default_title = f"Escena {next_number}"
                inherited = (
                    self._state["scenes"][-1] if self._state["scenes"] else None
                )
                scene = new_scene(
                    title or default_title,
                    model=str(inherited.get("model", DEFAULT_MODEL)) if inherited else DEFAULT_MODEL,
                    resolution=str(inherited.get("resolution", DEFAULT_RESOLUTION)) if inherited else DEFAULT_RESOLUTION,
                )
            self._state["scenes"].append(scene)
            self._persist_locked()
            self.events.emit_telemetry("INFO", "GUION", f"Escena creada: «{scene['title']}».")
            self._broadcast_state_locked()
            return copy.deepcopy(scene)

    def update_scene(self, scene_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            scene = self._find_scene(scene_id)
            valid_ref_ids = {ref["id"] for ref in self._state.get("references", [])}
            try:
                updated, notice = validate_scene_update(scene, patch, valid_reference_ids=valid_ref_ids)
            except DomainValidationError as error:
                raise StudioError(str(error), status_code=422, code="validation_error") from error
            index = self._state["scenes"].index(scene)
            self._state["scenes"][index] = updated
            self._persist_locked()
            if notice:
                self.events.emit_telemetry("WARN", "PARAMS", notice)
            self._broadcast_state_locked()
            return {"scene": copy.deepcopy(updated), "notice": notice}

    def delete_scene(self, scene_id: str) -> dict[str, Any]:
        with self._lock:
            # Primero se resuelve la existencia: un id inexistente es 404, no 409.
            scene = self._find_scene(scene_id)
            if len(self._state["scenes"]) <= 1:
                raise StudioError(
                    "El proyecto debe conservar al menos una escena.", status_code=409, code="last_scene"
                )
            self._state["scenes"] = [item for item in self._state["scenes"] if item["id"] != scene_id]
            self._persist_locked()
            self.events.emit_telemetry("INFO", "GUION", f"Escena eliminada: «{scene['title']}».")
            self._broadcast_state_locked()
            return {"deleted_id": scene_id}

    def reorder_scenes(self, ordered_ids: list[str]) -> list[dict[str, Any]]:
        with self._lock:
            if not isinstance(ordered_ids, list):
                raise StudioError("Se requiere una lista de identificadores de escena.", 422)
            current_map = {scene["id"]: scene for scene in self._state["scenes"]}
            if len(ordered_ids) != len(current_map) or set(ordered_ids) != set(current_map.keys()):
                raise StudioError("El orden recibido no coincide con las escenas del proyecto.", 422)
            self._state["scenes"] = [current_map[scene_id] for scene_id in ordered_ids]
            self._persist_locked()
            self.events.emit_telemetry("INFO", "TIMELINE", "Orden narrativo de la línea de tiempo actualizado.")
            self._broadcast_state_locked()
            return copy.deepcopy(self._state["scenes"])

    def update_character_bible(self, character_bible: str) -> dict[str, Any]:
        if not isinstance(character_bible, str) or len(character_bible) > MAX_BIBLE_CHARS:
            raise StudioError(f"La biblia debe ser texto de hasta {MAX_BIBLE_CHARS} caracteres.", status_code=422)
        with self._lock:
            self._state["character_bible"] = character_bible
            self._persist_locked()
            self.events.emit_telemetry("OK", "BIBLIA", f"Biblia de continuidad guardada ({len(character_bible)} chars).")
            self._broadcast_state_locked()
            return {"character_bible": character_bible}

    # ── Bóveda de referencias (imágenes, keyframes y audio) ───────────────

    def add_reference(
        self,
        *,
        data_uri: str,
        label: str = "",
        kind: str = "image",
        source_name: str = "",
        timestamp_sec: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        try:
            record = self.references.save_data_uri(
                data_uri,
                label=label,
                kind=kind,
                source_name=source_name,
                timestamp_sec=timestamp_sec,
                width=width,
                height=height,
            )
        except DomainValidationError as error:
            raise StudioError(str(error), status_code=422, code="invalid_reference") from error

        with self._lock:
            self._state.setdefault("references", []).append(record)
            self._persist_locked()
            tag = "AUDIO" if record["media"] == "audio" else ("KEYFRAME" if record["kind"] == "video_keyframe" else "REF")
            self.events.emit_telemetry("OK", tag, f"Referencia guardada: {record['label']}")
            self._broadcast_state_locked()
            return self._decorate_reference(record)

    def delete_reference(self, ref_id: str) -> dict[str, Any]:
        with self._lock:
            ref = self._find_reference(ref_id)
            self._state["references"] = [
                item for item in self._state.get("references", []) if item["id"] != ref_id
            ]
            for scene in self._state["scenes"]:
                scene["reference_ids"] = [
                    item for item in scene.get("reference_ids", []) if item != ref_id
                ]
                scene["audio_reference_ids"] = [
                    item for item in scene.get("audio_reference_ids", []) if item != ref_id
                ]
                if scene.get("first_frame_id") == ref_id:
                    scene["first_frame_id"] = None
                if scene.get("last_frame_id") == ref_id:
                    scene["last_frame_id"] = None
            self.references.delete_file(str(ref.get("filename") or ""))
            self._persist_locked()
            self.events.emit_telemetry("INFO", "REF", f"Referencia eliminada: {ref.get('label', ref_id[:8])}")
            self._broadcast_state_locked()
            return {"deleted_id": ref_id}

    def resolve_reference_file(self, ref_id: str) -> tuple[Path, str]:
        with self._lock:
            ref = self._find_reference(ref_id)
            filename = str(ref.get("filename") or "")
            mime = str(ref.get("mime") or "image/jpeg")
        path = self.references.resolve_path(filename)
        if path is None:
            raise StudioError("Archivo de referencia no encontrado en disco.", 404, "reference_missing")
        return path, mime

    def _reference_data_uri(self, ref_id: str) -> str:
        with self._lock:
            ref = self._find_reference(ref_id)
        try:
            return self.references.load_data_uri(ref)
        except DomainValidationError as error:
            raise StudioError(str(error), status_code=422) from error

    # ── Importador de guiones ─────────────────────────────────────────────

    def preview_script(self, *, filename: str, content: str, model: str = DEFAULT_MODEL) -> dict[str, Any]:
        try:
            return parse_script_document(filename, content, model=model)
        except DomainValidationError as error:
            raise StudioError(str(error), status_code=422, code="script_parse_error") from error

    def import_script(
        self,
        *,
        filename: str,
        content: str,
        target: str = "scenes",
        model: str = DEFAULT_MODEL,
        resolution: str | None = None,
        replace_empty_scene: bool = True,
    ) -> dict[str, Any]:
        """Import parsed scenes into the timeline and/or append script context into the Bible."""
        if target not in {"scenes", "bible", "both"}:
            raise StudioError("Destino de importación no válido (usa scenes, bible o both).", 422)

        parsed = self.preview_script(filename=filename, content=content, model=model)
        spec = MODEL_BY_ID.get(model) or MODEL_BY_ID[DEFAULT_MODEL]
        target_resolution = resolution or str(spec["default_resolution"])
        if target_resolution not in spec.get("resolutions", ()):  # type: ignore[operator]
            target_resolution = str(spec["default_resolution"])

        created_scenes: list[dict[str, Any]] = []
        bible_updated = False

        with self._lock:
            if target in {"scenes", "both"}:
                if (
                    replace_empty_scene
                    and len(self._state["scenes"]) == 1
                    and not (self._state["scenes"][0].get("prompt") or "").strip()
                ):
                    self._state["scenes"] = []

                for item in parsed["scenes"]:
                    scene = new_scene(
                        item["title"],
                        prompt=item["prompt"],
                        model=model,
                        duration=item["duration"],
                        resolution=target_resolution,
                    )
                    self._state["scenes"].append(scene)
                    created_scenes.append(copy.deepcopy(scene))

            if target in {"bible", "both"}:
                addition = content.strip() if target == "bible" else (parsed.get("bible_excerpt") or content.strip())
                existing_bible = (self._state.get("character_bible") or "").strip()
                combined = f"{existing_bible}\n\n{addition}".strip() if existing_bible else addition
                self._state["character_bible"] = combined[:MAX_BIBLE_CHARS]
                bible_updated = True

            self._persist_locked()
            self.events.emit_telemetry(
                "OK",
                "IMPORT",
                f"Guion «{parsed['filename']}» importado ({len(created_scenes)} escena(s)"
                f"{' + Biblia actualizada' if bible_updated else ''}).",
            )
            self._broadcast_state_locked()

        return {
            "filename": parsed["filename"],
            "format": parsed["format"],
            "imported_scenes": created_scenes,
            "bible_updated": bible_updated,
        }

    # ── Plan de rodaje (lo ejecuta el navegador sobre la sesión viva) ─────

    def build_shoot_plan(self, model: str, scene_ids: list[str] | None = None) -> dict[str, Any]:
        """Compute the exact command sequence the browser must send for a shoot."""
        if model not in MODEL_BY_ID:
            raise StudioError("Modelo de Reactor no válido.", 422, "invalid_model")
        spec = MODEL_BY_ID[model]

        with self._lock:
            if scene_ids:
                scenes = [self._find_scene(str(item)) for item in scene_ids]
            else:
                scenes = [copy.deepcopy(scene) for scene in self._state["scenes"]]
            scenes = copy.deepcopy(scenes)

        mismatched = [scene["title"] for scene in scenes if scene.get("model") != model]
        if mismatched:
            raise StudioError(
                f"{len(mismatched)} escena(s) usan otro motor y no pueden rodarse en esta sesión: "
                f"{', '.join(mismatched[:3])}…",
                status_code=422,
                code="model_mismatch",
            )
        empty = [scene["title"] for scene in scenes if not str(scene.get("prompt") or "").strip()]
        if empty:
            raise StudioError(
                f"{len(empty)} escena(s) sin prompt no pueden rodarse.", status_code=422, code="empty_prompt"
            )

        rate = self.pricing.usd_per_sec(model)
        total_seconds = float(sum(float(scene["duration"]) for scene in scenes))
        # La generación nunca es más rápida que el tiempo real de reproducción, así que
        # el coste mínimo es el vídeo generado; se añade el overhead de sesión medido.
        overhead_seconds = 12.0
        estimate_usd = (total_seconds + overhead_seconds) * rate if rate is not None else None

        if spec.get("supports_queue"):
            plan: list[dict[str, Any]] = []
            previous_clip_scene: str | None = None
            for scene in scenes:
                entry: dict[str, Any] = {
                    "command": "enqueue",
                    "scene_id": scene["id"],
                    "scene_title": scene["title"],
                    "reference_ids": list(scene.get("reference_ids") or []),
                    "audio_reference_ids": list(scene.get("audio_reference_ids") or []),
                    "first_frame_id": scene.get("first_frame_id"),
                    "last_frame_id": scene.get("last_frame_id"),
                    "continues_previous": scene.get("continuation", "none") != "none"
                    and previous_clip_scene is not None,
                }
                try:
                    entry["data"] = build_enqueue_payload(
                        scene,
                        reference_images=[f"Picture:{rid}" for rid in entry["reference_ids"]],
                        reference_audios=[f"Audio:{rid}" for rid in entry["audio_reference_ids"]],
                        first_frame=f"Keyframe:{entry['first_frame_id']}" if entry["first_frame_id"] else None,
                        last_frame=f"Keyframe:{entry['last_frame_id']}" if entry["last_frame_id"] else None,
                        continue_from_clip_id="PREVIOUS_CLIP_ID" if entry["continues_previous"] else None,
                    )
                except DomainValidationError as error:
                    raise StudioError(str(error), status_code=422, code="validation_error") from error
                # Los marcadores son instrucciones para el navegador, que los sustituye
                # por los FileRef reales que obtenga al subir cada archivo.
                entry["data"]["metadata"] = scene["id"]
                plan.append(entry)
                previous_clip_scene = scene["id"]
        else:
            try:
                raw_plan = build_shot_plan(scenes)
            except DomainValidationError as error:
                raise StudioError(str(error), status_code=422, code="validation_error") from error
            plan = [
                {
                    "command": item["command"],
                    "scene_id": item["scene_id"],
                    "scene_title": next(
                        (scene["title"] for scene in scenes if scene["id"] == item["scene_id"]), "Escena"
                    ),
                    "at_session_chunk": item["at_session_chunk"],
                    "chunks": item["chunks"],
                    "data": {key: value for key, value in item["data"].items()},
                }
                for item in raw_plan
            ]

        return {
            "model": model,
            "model_label": spec["label"],
            "resolution": str(spec["default_resolution"]),
            "aspect": None if not spec.get("supports_canvas") else self._aspect_for(scenes[0]),
            "scene_count": len(scenes),
            "total_video_seconds": round(total_seconds, 3),
            "estimated_usd": round(estimate_usd, 4) if estimate_usd is not None else None,
            "rate_usd_per_sec": rate,
            "run_seconds": spec.get("run_seconds"),
            "plan": plan,
        }

    @staticmethod
    def _aspect_for(scene: dict[str, Any]) -> str:
        from reactor_studio.config import ASPECT_BY_RESOLUTION

        return ASPECT_BY_RESOLUTION.get(str(scene.get("resolution")), "16:9")

    def scene_chunks(self, scene_id: str) -> dict[str, Any]:
        with self._lock:
            scene = self._find_scene(scene_id)
            model = scene["model"]
            duration = float(scene["duration"])
        spec = MODEL_BY_ID[model]
        if not spec.get("chunk_seconds"):
            raise StudioError(f"{spec['label']} no genera por chunks.", 422, "no_chunks")
        return {"model": model, "duration": duration, "chunks": seconds_to_chunks(model, duration)}

    # ── Tomas: captura desde la sesión viva ───────────────────────────────

    def capture_take(self, scene_id: str, *, seconds: float | None = None, confirmed: bool = False) -> dict[str, Any]:
        """Record the last N seconds of the live session into outputs/ as a scene take."""
        if not confirmed:
            raise StudioError(
                "Debes confirmar explícitamente la captura: mantiene la sesión facturando.",
                status_code=400,
                code="confirmation_required",
            )
        with self._lock:
            scene = self._find_scene(scene_id)
            session_model = self.sessions.model
            if not self.sessions.attached:
                raise StudioError(
                    "No hay ninguna sesión en vivo. Conecta el monitor antes de capturar.",
                    status_code=409,
                    code="not_attached",
                )
            if session_model != scene["model"]:
                raise StudioError(
                    f"La sesión en vivo usa {session_model} y la escena usa {scene['model']}.",
                    status_code=409,
                    code="model_mismatch",
                )
            duration = float(seconds) if seconds is not None else float(scene["duration"])
            take = new_take(scene, session_id=self.sessions.session_id, metadata=scene["id"])
            self._state["takes"].append(take)
            self._persist_locked()
            self._broadcast_state_locked()

        take_id = str(take["id"])
        destination = self.settings.outputs_dir / f"reactor_{take_id.replace('-', '')[:16]}.mp4"
        take["status"] = TAKE_CAPTURING
        with self._lock:
            self._active_capture_ids.add(take_id)
        self._persist_take(take)

        self.events.emit_telemetry(
            "INFO", "TOMA", f"Capturando «{scene['title']}» ({duration:g}s) desde la sesión en vivo…"
        )
        try:
            path = self.sessions.capture_clip(duration, destination)
        except Exception as error:  # noqa: BLE001 - toda falla debe cerrar el estado capturing
            raise self._capture_failure(take, error) from error
        finally:
            with self._lock:
                self._active_capture_ids.discard(take_id)

        snapshot = self.sessions.snapshot()
        cost = snapshot.get("cost", {})
        take["status"] = TAKE_COMPLETED
        take["output_path"] = str(path)
        take["error"] = None
        take["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        take["ready_seconds"] = cost.get("ready_seconds")
        take["usd_spent"] = cost.get("spent_usd")
        take["duration"] = duration
        self._persist_take(take)
        self.events.emit_telemetry("OK", "TOMA", f"Toma lista: {Path(path).name} ({duration:g}s).")
        return copy.deepcopy(self._decorate_take(take))

    def capture_session_take(self, scene_id: str, *, confirmed: bool = False) -> dict[str, Any]:
        """Record the whole live session as one take attached to a scene."""
        if not confirmed:
            raise StudioError(
                "Debes confirmar explícitamente la captura completa de la sesión.",
                status_code=400,
                code="confirmation_required",
            )
        with self._lock:
            scene = self._find_scene(scene_id)
            if not self.sessions.attached:
                raise StudioError("No hay ninguna sesión en vivo.", status_code=409, code="not_attached")
            take = new_take(scene, session_id=self.sessions.session_id, metadata=scene["id"])
            self._state["takes"].append(take)
            self._persist_locked()

        take_id = str(take["id"])
        destination = self.settings.outputs_dir / f"reactor_{take_id.replace('-', '')[:16]}.mp4"
        take["status"] = TAKE_CAPTURING
        with self._lock:
            self._active_capture_ids.add(take_id)
        self._persist_take(take)
        try:
            path = self.sessions.capture_full(destination)
        except Exception as error:  # noqa: BLE001 - toda falla debe cerrar el estado capturing
            raise self._capture_failure(take, error) from error
        finally:
            with self._lock:
                self._active_capture_ids.discard(take_id)

        take["status"] = TAKE_COMPLETED
        take["output_path"] = str(path)
        take["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._persist_take(take)
        self.events.emit_telemetry("OK", "TOMA", f"Sesión completa materializada: {Path(path).name}.")
        return copy.deepcopy(self._decorate_take(take))

    def _capture_failure(self, take: dict[str, Any], error: Exception) -> StudioError:
        if isinstance(error, TimeoutError):
            message = (
                "Reactor tardó demasiado en preparar el video. «Capturar escena» solo guarda video ya generado; "
                "termina primero «Rodar secuencia» y revisa la telemetría antes de volver a intentarlo."
            )
            status_code = 504
            code = "capture_timeout"
        elif isinstance(error, SessionManagerError):
            message = error.message
            status_code = error.status_code
            code = error.code
        elif isinstance(error, ReactorClientError):
            message = str(error)
            status_code = 502
            code = "capture_failed"
        else:
            message = f"Fallo inesperado al guardar el video ({type(error).__name__}); revisa la telemetría."
            status_code = 500
            code = "capture_failed"

        take["status"] = TAKE_FAILED
        take["error"] = message
        take["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._persist_take(take)
        self.events.emit_telemetry("ERROR", "TOMA", f"Captura fallida: {error}")
        return StudioError(message, status_code=status_code, code=code)

    def _persist_take(self, take: dict[str, Any]) -> None:
        with self._lock:
            for index, item in enumerate(self._state["takes"]):
                if item.get("id") == take["id"]:
                    self._state["takes"][index] = dict(take)
                    break
            self._persist_locked()
            self._broadcast_state_locked()

    def assign_take_to_scene(self, take_id: str, scene_id: str) -> dict[str, Any]:
        with self._lock:
            self._find_scene(scene_id)
            take = self._find_take(take_id)
            if take.get("status") == TAKE_CAPTURING:
                raise StudioError("No se puede mover una toma mientras se está capturando.", 409, "take_active")
            if self._valid_output_path(take.get("output_path")) is None:
                raise StudioError("Esta toma no tiene un MP4 disponible para mover.", 409, "video_not_available")
            take["scene_id"] = scene_id
            take["scene_title"] = self._find_scene(scene_id)["title"]
            self._persist_locked()
            self.events.emit_telemetry("INFO", "MEDIA", f"Toma asignada a «{take['scene_title']}».")
            self._broadcast_state_locked()
            return {"take": self._decorate_take(take)}

    def delete_take_video(self, take_id: str) -> dict[str, Any]:
        """Delete a captured MP4, preserving the take in the project history."""
        with self._lock:
            take = self._find_take(take_id)
            if take_id in self._active_capture_ids:
                raise StudioError("No se puede eliminar el vídeo mientras se captura.", 409, "take_active")
            video_path = self._valid_output_path(take.get("output_path"))
            if video_path is None:
                raise StudioError("Esta toma no tiene un MP4 disponible para eliminar.", 409, "video_not_available")

            staged = video_path.with_name(f".{video_path.name}.{uuid.uuid4().hex}.deleting")
            try:
                video_path.replace(staged)
            except OSError as error:
                raise StudioError(f"No se pudo preparar el vídeo para eliminar: {error}", 500, "video_delete_failed") from error

            original = take["output_path"]
            take["output_path"] = None
            take["video_deleted"] = True
            try:
                self._persist_locked()
            except OSError as error:
                take["output_path"] = original
                take.pop("video_deleted", None)
                staged.replace(video_path)
                raise StudioError(f"No se pudo guardar el cambio del proyecto: {error}", 500, "storage_error") from error

            try:
                staged.unlink()
            except OSError as error:
                take["output_path"] = original
                take.pop("video_deleted", None)
                self._persist_locked()
                staged.replace(video_path)
                raise StudioError(f"No se pudo eliminar el archivo MP4: {error}", 500, "video_delete_failed") from error

            self.events.emit_telemetry("INFO", "MEDIA", f"Vídeo eliminado: {video_path.name}")
            self._broadcast_state_locked()
            return {"take": self._decorate_take(take), "deleted_video": video_path.name}

    def delete_take(self, take_id: str) -> dict[str, Any]:
        """Delete a take record and remove its local MP4 file (if present)."""
        with self._lock:
            take = self._find_take(take_id)
            if take_id in self._active_capture_ids:
                raise StudioError("No se puede eliminar una toma en captura activa.", 409, "take_active")
            video_path = self._valid_output_path(take.get("output_path"))
            deleted_video: str | None = None
            if video_path is not None:
                try:
                    video_path.unlink()
                    deleted_video = video_path.name
                except OSError as error:
                    raise StudioError(
                        f"No se pudo eliminar el archivo MP4: {error}", 500, "video_delete_failed"
                    ) from error
            part_path = self.settings.outputs_dir / f"reactor_{take_id.replace('-', '')[:16]}.mp4.part"
            if part_path.is_file():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            self._state["takes"] = [item for item in self._state["takes"] if item.get("id") != take_id]
            self._persist_locked()
            self.events.emit_telemetry(
                "INFO",
                "MEDIA",
                f"Toma eliminada: «{take.get('scene_title', 'Escena')}»"
                + (f" ({deleted_video})" if deleted_video else ""),
            )
            self._broadcast_state_locked()
            return {"deleted_id": take_id, "deleted_video": deleted_video}

    def resolve_take_video_path(self, take_id: str) -> Path:
        """Strictly validate and return a captured MP4 path constrained to outputs/."""
        with self._lock:
            take = self._find_take(take_id)
            output_path = take.get("output_path")
        valid_path = self._valid_output_path(output_path)
        if valid_path is None:
            raise StudioError(
                "Solo se pueden servir clips MP4 capturados dentro de la carpeta local outputs.",
                status_code=404,
                code="video_not_available",
            )
        return valid_path

    def open_take_in_system_player(self, take_id: str) -> dict[str, str]:
        video_path = self.resolve_take_video_path(take_id)
        if os.name != "nt":
            raise StudioError("Abrir en el reproductor del sistema solo está soportado en Windows.", 501)
        try:
            os.startfile(str(video_path))  # type: ignore[attr-defined,no-untyped-call]
        except OSError as error:
            raise StudioError(f"No se pudo abrir el clip: {error}", 500) from error
        self.events.emit_telemetry("OK", "PLAYER", f"Clip abierto externamente: {video_path.name}")
        return {"opened": video_path.name}

    # ── Sesión Reactor ────────────────────────────────────────────────────

    def session_token(self, model: str, session_id: str | None = None) -> dict[str, Any]:
        try:
            return self.sessions.browser_token(model, session_id)
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

    def session_attach(self, session_id: str, model: str) -> dict[str, Any]:
        try:
            return self.sessions.attach(session_id, model)
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

    def session_detach(self, *, terminate: bool = False) -> dict[str, Any]:
        try:
            return self.sessions.detach(terminate=terminate)
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

    def session_terminate(self) -> dict[str, Any]:
        try:
            return self.sessions.terminate(reason="manual desde el estudio")
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

    def session_heartbeat(self) -> dict[str, Any]:
        self.sessions.touch()
        return self.sessions.snapshot(include_stats=True)

    def session_snapshot(self) -> dict[str, Any]:
        return self.sessions.snapshot(include_stats=self.sessions.attached)

    # ── Rodaje por lotes sin monitor ──────────────────────────────────────

    def shoot_batch(
        self,
        model: str,
        scene_ids: list[str] | None = None,
        *,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Shoot a whole plan on one ephemeral session, with no browser attached.

        El monitor en vivo factura cada segundo que la sesión existe, incluido el
        tiempo que el operador pasa pensando delante de él. Aquí la sesión la crea
        el backend, vive solo lo que dura la generación más la descarga de cada
        toma y se cierra en el mismo instante en que termina.
        """
        if not confirmed:
            raise StudioError(
                "Confirma el rodaje por lotes: abre una sesión facturable de Reactor.",
                400,
                "confirmation_required",
            )
        try:
            key = self.sessions.require_key()
            self._assert_concurrent_capacity(key)
            plan = self.build_shoot_plan(model, scene_ids)
            token = self.sessions.browser_token(model)
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

        meter = CostMeter(
            self.pricing.usd_per_sec(model), ceiling_usd=self.settings.session_budget_ceiling_usd
        )
        registered: dict[str, dict[str, Any]] = {}

        def destination_for(entry: dict[str, Any], seconds: float) -> Path:
            with self._lock:
                scene = self._find_scene(str(entry.get("scene_id") or ""))
                take = new_take(scene, session_id=None, metadata=scene["id"])
                take["status"] = TAKE_CAPTURING
                take["duration"] = float(seconds)
                self._active_capture_ids.add(str(take["id"]))
                self._state["takes"].append(take)
                registered[scene["id"]] = take
                self._persist_locked()
                self._broadcast_state_locked()
            return self.settings.outputs_dir / f"reactor_{take['id'].replace('-', '')[:16]}.mp4"

        def reference_loader(reference_id: str) -> tuple[str, str, bytes]:
            with self._lock:
                record = next(
                    (item for item in self._state.get("references", []) if item.get("id") == reference_id),
                    None,
                )
            if record is None:
                raise BatchShootError(f"La referencia {reference_id} no existe en la bóveda.")
            return (
                str(record.get("filename") or reference_id),
                str(record.get("mime") or "application/octet-stream"),
                self.references.load_bytes(record),
            )

        if self._batch_loop is None:
            self._batch_loop = AsyncLoop(name="reactor-batch")
        shooter = HeadlessShooter(
            self._batch_loop,
            model=model,
            jwt=token["jwt"],
            meter=meter,
            reference_loader=reference_loader,
            on_progress=lambda line: self.events.emit_telemetry("INFO", "LOTES", line),
        )
        estimate = plan.get("estimated_usd")
        self.events.emit_telemetry(
            "OK",
            "LOTES",
            f"Rodaje por lotes de {plan['scene_count']} escena(s) · {plan['total_video_seconds']}s de vídeo · "
            + (f"~${estimate:.4f}" if estimate is not None else "coste desconocido")
            + f" · techo ${self.settings.session_budget_ceiling_usd:.2f}.",
        )
        try:
            result = shooter.shoot(plan, destination_for)
        except BudgetExceededError as error:
            self._fail_batch_takes(registered, str(error))
            raise StudioError(str(error), status_code=409, code="budget_exceeded") from error
        except (BatchShootError, ReactorClientError) as error:
            message = str(error)
            if "RATE_LIMITED" in message:
                message = (
                    f"{message} Sesiones abiertas en tu cuenta ahora mismo: "
                    f"{self._summarize_sessions(self._active_sessions(key))}."
                )
            self._fail_batch_takes(registered, message)
            raise StudioError(message, status_code=502, code="batch_shoot_failed") from error
        finally:
            with self._lock:
                for take in registered.values():
                    self._active_capture_ids.discard(str(take["id"]))

        captured = {take.scene_id: take for take in result.takes}
        finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            for scene_id, take in registered.items():
                batch_take = captured.get(scene_id)
                if batch_take is None:
                    take["status"] = TAKE_FAILED
                    take["error"] = "La escena no se capturó en el rodaje por lotes."
                else:
                    take["status"] = TAKE_COMPLETED
                    take["output_path"] = str(batch_take.path)
                    take["clip_id"] = batch_take.clip_id
                    take["duration"] = batch_take.seconds
                    take["error"] = None
                take["finished_at"] = finished
                take["ready_seconds"] = round(result.ready_seconds, 2)
                take["usd_spent"] = result.spent_usd
                self._persist_take(take)
            self._broadcast_state_locked()

        for warning in result.warnings:
            self.events.emit_telemetry("WARN", "LOTES", warning)
        spent = result.spent_usd
        self.events.emit_telemetry(
            "OK",
            "LOTES",
            f"Rodaje por lotes completo: {len(result.takes)} toma(s) · READY {result.ready_seconds:.1f}s"
            + (f" · ~${spent:.4f}" if spent is not None else "")
            + ". Sesión cerrada.",
        )
        return {
            "session_id": result.session_id,
            "takes": [
                copy.deepcopy(self._decorate_take(registered[take.scene_id])) for take in result.takes
            ],
            "ready_seconds": round(result.ready_seconds, 2),
            "spent_usd": spent,
            "warnings": list(result.warnings),
        }

    def _require_reactor_key(self) -> str:
        try:
            return self.sessions.require_key()
        except SessionManagerError as error:
            raise StudioError(error.message, error.status_code, error.code) from error

    def _active_sessions(self, key: str) -> list[dict[str, Any]]:
        try:
            return list_active_sessions(key)
        except ReactorClientError as error:
            raise StudioError(str(error), status_code=502, code="reactor_sessions_failed") from error

    def _assert_concurrent_capacity(self, key: str) -> None:
        sessions = self._active_sessions(key)
        if len(sessions) >= REACTOR_CONCURRENT_SESSION_LIMIT:
            raise StudioError(
                f"Tu cuenta tiene {len(sessions)} sesiones activas y alcanzó el límite concurrente "
                f"de {REACTOR_CONCURRENT_SESSION_LIMIT}: {self._summarize_sessions(sessions)}.",
                status_code=429,
                code="concurrent_session_limit",
            )

    @staticmethod
    def _summarize_sessions(sessions: list[dict[str, Any]]) -> str:
        return "; ".join(
            f"{str(item.get('session_id') or 'sin ID')[:8]} · "
            f"{str(item.get('model') or 'modelo desconocido')} · "
            f"{str(item.get('state') or 'estado desconocido')}"
            for item in sessions
        ) or "ninguna"

    def reactor_live_sessions(self) -> dict[str, Any]:
        """List the account's open Reactor sessions: the ones eating the concurrent quota."""
        key = self._require_reactor_key()
        try:
            sessions = self._active_sessions(key)
        finally:
            del key
        return {"sessions": sessions}

    def terminate_reactor_session(self, session_id: str, model: str) -> dict[str, Any]:
        """End an open session of the account so its concurrent slot is freed."""
        key = self._require_reactor_key()
        clean_session = str(session_id or "").strip()
        clean_model = str(model or "").strip()
        if not clean_session or "/" not in clean_model:
            raise StudioError("Sesión o modelo de Reactor no válidos.", 422, "invalid_session")
        try:
            terminate_session(key, clean_model, clean_session)
        except ReactorClientError as error:
            raise StudioError(str(error), status_code=502, code="terminate_failed") from error
        finally:
            del key
        self.events.emit_telemetry(
            "WARN", "SESIÓN", f"Sesión {clean_session[:8]} terminada desde el estudio."
        )
        return {"terminated": clean_session}

    def _fail_batch_takes(self, registered: dict[str, dict[str, Any]], message: str) -> None:
        finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            for take in registered.values():
                if take["status"] == TAKE_CAPTURING:
                    take["status"] = TAKE_FAILED
                    take["error"] = message
                    take["finished_at"] = finished
                    self._persist_take(take)
            self._broadcast_state_locked()

    # ── Asistente creativo Meta ───────────────────────────────────────────

    def consult_assistant(
        self,
        *,
        scene_id: str,
        task: str,
        question: str,
        character_bible: str | None,
        reference_ids: list[str] | None = None,
        confirmed: bool,
    ) -> dict[str, Any]:
        if not confirmed:
            raise StudioError(
                "Debes confirmar explícitamente la consulta con posible coste antes de enviar a Meta.",
                status_code=400,
                code="confirmation_required",
            )
        selected = [str(rid) for rid in (reference_ids or []) if rid]
        if len(selected) > MAX_VISION_REFERENCES:
            raise StudioError(
                f"Puedes adjuntar como máximo {MAX_VISION_REFERENCES} referencias visuales.", status_code=422
            )

        with self._lock:
            scene = copy.deepcopy(self._find_scene(scene_id))
            if character_bible is not None:
                if not isinstance(character_bible, str) or len(character_bible) > MAX_BIBLE_CHARS:
                    raise StudioError(f"La biblia puede tener hasta {MAX_BIBLE_CHARS} caracteres.", 422)
                self._state["character_bible"] = character_bible
                self._persist_locked()
                self._broadcast_state_locked()
            bible_snapshot = self._state.get("character_bible", "")
            ref_records = [self._find_reference(rid) for rid in selected]
            model_spec = MODEL_BY_ID.get(scene["model"], {})
            model_label = str(model_spec.get("label", scene["model"]))
            supports_references = bool(model_spec.get("supports_references", False))
            supports_audio = bool(model_spec.get("supports_audio", False))
            aspect = self._aspect_for(scene)
            duration = float(scene.get("duration") or 0.0) or None

        reference_images: list[dict[str, str]] = []
        for record in ref_records:
            if str(record.get("media") or "image") != "image":
                continue
            try:
                reference_images.append(
                    {"label": str(record.get("label") or "Referencia"), "data_uri": self.references.load_data_uri(record)}
                )
            except DomainValidationError as error:
                raise StudioError(str(error), status_code=422) from error

        vision_suffix = f" + {len(reference_images)} ref(s) visual(es)" if reference_images else ""
        self.events.emit_telemetry(
            "INFO", "META", f"Consultando asistente ({task}{vision_suffix}) para «{scene['title']}»…"
        )
        try:
            result = self.assistant.consult(
                task=task,
                character_bible=bible_snapshot,
                scene_title=scene.get("title", ""),
                scene_prompt=scene.get("prompt", ""),
                question=question or "",
                reference_images=reference_images,
                model_label=model_label,
                supports_references=supports_references,
                aspect=aspect,
                supports_audio=supports_audio,
                duration=duration,
            )
        except DomainValidationError as error:
            raise StudioError(str(error), status_code=422) from error
        except MetaAPIError as error:
            self.events.emit_telemetry("ERROR", "META", str(error))
            raise StudioError(str(error), status_code=502, code="meta_api_error") from error

        self.events.emit_telemetry("OK", "META", "Sugerencia lista para revisión (no aplicada automáticamente).")
        result["scene_id"] = scene["id"]
        result["original_prompt"] = scene.get("prompt", "")
        return result

    def apply_assistant_prompt(
        self, *, scene_id: str, expected_original_prompt: str, proposed_prompt: str, confirmed: bool
    ) -> dict[str, Any]:
        if not confirmed:
            raise StudioError("Confirma antes de reemplazar el prompt de la escena.", 400)
        if not isinstance(proposed_prompt, str) or not proposed_prompt.strip():
            raise StudioError("El prompt propuesto no puede estar vacío.", 422)
        clean_prompt = proposed_prompt.strip()
        if len(clean_prompt) > MAX_PROMPT_CHARS:
            raise StudioError(f"El prompt admite hasta {MAX_PROMPT_CHARS} caracteres.", 422)

        with self._lock:
            scene = self._find_scene(scene_id)
            if scene.get("prompt", "") != expected_original_prompt:
                raise StudioError(
                    "La escena cambió desde que se realizó la consulta. Vuelve a revisar antes de aplicar.",
                    status_code=409,
                    code="stale_prompt",
                )
            scene["prompt"] = clean_prompt
            self._persist_locked()
            self.events.emit_telemetry("OK", "META", f"Prompt revisado aplicado a «{scene['title']}».")
            self._broadcast_state_locked()
            return copy.deepcopy(scene)

    # ── Internos ──────────────────────────────────────────────────────────

    def shutdown(self) -> None:
        self.sessions.shutdown()

    def _find_scene(self, scene_id: str) -> dict[str, Any]:
        scene = next((item for item in self._state["scenes"] if item["id"] == scene_id), None)
        if scene is None:
            raise StudioError("Escena no encontrada.", status_code=404, code="scene_not_found")
        return scene

    def _find_take(self, take_id: str) -> dict[str, Any]:
        take = next((item for item in self._state["takes"] if item.get("id") == take_id), None)
        if take is None:
            raise StudioError("Toma no encontrada.", status_code=404, code="take_not_found")
        return take

    def _find_reference(self, ref_id: str) -> dict[str, Any]:
        ref = next((item for item in self._state.get("references", []) if item["id"] == ref_id), None)
        if ref is None:
            raise StudioError("Referencia no encontrada.", status_code=404, code="reference_not_found")
        return ref

    def _valid_output_path(self, output_path: Any) -> Path | None:
        if not isinstance(output_path, str) or not output_path:
            return None
        outputs_directory = self.settings.outputs_dir.resolve()
        candidate = Path(output_path).resolve()
        try:
            inside = os.path.commonpath((str(outputs_directory), str(candidate))) == str(outputs_directory)
        except ValueError:
            inside = False
        if not inside or candidate.suffix.lower() != ".mp4" or not candidate.is_file():
            return None
        return candidate

    def _decorate_reference(self, ref: dict[str, Any]) -> dict[str, Any]:
        decorated = copy.deepcopy(ref)
        decorated["url"] = f"/api/references/{ref['id']}/file"
        decorated["exists"] = self.references.resolve_path(str(ref.get("filename") or "")) is not None
        return decorated

    def _decorate_take(self, take: dict[str, Any]) -> dict[str, Any]:
        decorated = copy.deepcopy(take)
        valid_path = self._valid_output_path(take.get("output_path"))
        decorated["has_video"] = valid_path is not None
        decorated["video_url"] = f"/api/takes/{take['id']}/video" if valid_path is not None else None
        decorated["video_filename"] = valid_path.name if valid_path is not None else None
        spec = MODEL_BY_ID.get(str(take.get("model"))) or {}
        decorated["model_label"] = str(spec.get("label", take.get("model")))
        decorated["supports_audio"] = bool(spec.get("supports_audio"))
        return decorated

    def _serialize_state(self) -> dict[str, Any]:
        scene_titles = {scene["id"]: scene.get("title", "Escena") for scene in self._state["scenes"]}
        takes = []
        for take in self._state["takes"]:
            decorated = self._decorate_take(take)
            decorated["scene_title"] = scene_titles.get(take.get("scene_id"), take.get("scene_title", "Escena"))
            takes.append(decorated)
        refs = [self._decorate_reference(ref) for ref in self._state.get("references", [])]
        return {
            "schema_version": self._state.get("schema_version", 1),
            "scenes": copy.deepcopy(self._state["scenes"]),
            "takes": takes,
            "references": refs,
            "character_bible": self._state.get("character_bible", ""),
        }

    def _persist_locked(self) -> None:
        self.repository.save(self._state)

    def _broadcast_state_locked(self) -> None:
        self.events.publish(
            "state",
            {"state": self._serialize_state(), "session": self.sessions.snapshot()},
        )
