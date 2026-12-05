"""Core domain models, invariants, and schema normalization for Reactor Studio."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from reactor_studio.config import (
    DEFAULT_DURATION,
    DEFAULT_FPS,
    DEFAULT_MODEL,
    DEFAULT_RESOLUTION,
    MAX_BIBLE_CHARS,
    MAX_PROMPT_CHARS,
    MAX_TITLE_CHARS,
    MODEL_BY_ID,
    MODEL_DURATIONS,
    MODEL_RESOLUTIONS,
)

SCHEMA_VERSION = 1

CUT_KINDS = frozenset({"soft", "hard"})
CONTINUATION_KINDS = frozenset({"none", "latent", "frame"})

TAKE_QUEUED = "queued"
TAKE_GENERATING = "generating"
TAKE_CAPTURING = "capturing"
TAKE_COMPLETED = "completed"
TAKE_FAILED = "failed"
TAKE_CANCELLED = "cancelled"
TAKE_STATUSES = frozenset(
    {TAKE_QUEUED, TAKE_GENERATING, TAKE_CAPTURING, TAKE_COMPLETED, TAKE_FAILED, TAKE_CANCELLED}
)


class DomainValidationError(ValueError):
    """Raised when a domain invariant or input constraint is violated."""


def model_spec(model: str) -> dict[str, Any]:
    spec = MODEL_BY_ID.get(model)
    if spec is None:
        raise DomainValidationError(f"Modelo no soportado: {model}")
    return spec


def clamp_duration_for_model(model: str, duration: float) -> tuple[float, bool]:
    """Snap a duration onto the model's allowed set; report whether it moved."""
    supported = MODEL_DURATIONS.get(model)
    if supported is None:
        raise DomainValidationError(f"Modelo no soportado: {model}")
    try:
        wanted = float(duration)
    except (TypeError, ValueError):
        wanted = float(DEFAULT_DURATION)
    if wanted in supported:
        return wanted, False
    nearest = min(supported, key=lambda candidate: abs(candidate - wanted))
    return float(nearest), True


def clamp_resolution_for_model(model: str, resolution: str) -> tuple[str, bool]:
    allowed = MODEL_RESOLUTIONS.get(model)
    if allowed is None:
        raise DomainValidationError(f"Modelo no soportado: {model}")
    if resolution in allowed:
        return resolution, False
    default = str(model_spec(model)["default_resolution"])
    return default, True


def seconds_to_chunks(model: str, seconds: float) -> int:
    """Convert a target scene length into whole model chunks (longlive-v2 scheduling)."""
    spec = model_spec(model)
    chunk_seconds = float(spec.get("chunk_seconds") or 0.0)
    if chunk_seconds <= 0:
        raise DomainValidationError(f"{model} no genera por chunks.")
    run_chunks = int(spec.get("run_chunks") or 0)
    chunks = max(1, round(float(seconds) / chunk_seconds))
    if run_chunks:
        chunks = min(chunks, run_chunks)
    return chunks


def new_scene(
    title: str = "Escena nueva",
    *,
    prompt: str = "",
    model: str = DEFAULT_MODEL,
    duration: float = DEFAULT_DURATION,
    resolution: str = DEFAULT_RESOLUTION,
    seed: int | None = None,
    reference_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Create a fresh scene dictionary with canonical studio defaults."""
    clean_title = (title or "").strip()[:MAX_TITLE_CHARS] or "Escena sin título"
    valid_model = model if model in MODEL_DURATIONS else DEFAULT_MODEL
    valid_duration, _ = clamp_duration_for_model(valid_model, duration)
    valid_resolution, _ = clamp_resolution_for_model(valid_model, resolution)
    return {
        "id": str(uuid.uuid4()),
        "title": clean_title,
        "prompt": str(prompt or "")[:MAX_PROMPT_CHARS],
        "model": valid_model,
        "duration": valid_duration,
        "resolution": valid_resolution,
        "fps": DEFAULT_FPS,
        "seed": int(seed) if isinstance(seed, int) and seed >= 0 else None,
        "cut": "soft",
        "continuation": "none",
        "reference_ids": [str(item) for item in (reference_ids or []) if item],
        "audio_reference_ids": [],
        "first_frame_id": None,
        "last_frame_id": None,
        "generate_audio": True,
        "notes": "",
    }


def new_state() -> dict[str, Any]:
    """Create a valid initial project state."""
    return {
        "schema_version": SCHEMA_VERSION,
        "scenes": [new_scene("Escena 1")],
        "takes": [],
        "references": [],
        "character_bible": "",
    }


def _clean_id_list(raw: Any, limit: int) -> list[str]:
    if not isinstance(raw, list):
        return []
    cleaned: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item not in cleaned:
            cleaned.append(item.strip())
        if len(cleaned) >= limit:
            break
    return cleaned


def _clean_optional_id(raw: Any) -> str | None:
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _reconcile_capabilities(scene: dict[str, Any], spec: dict[str, Any], notices: list[str]) -> None:
    """Drop or trim everything the new model cannot honour, so a scene never goes stale.

    Cambiar de motor puede dejar referencias, keyframes, continuación o audio que el
    nuevo modelo no admite. Sin este paso la escena quedaría inválida en memoria hasta
    la siguiente recarga desde disco.
    """
    label = spec["label"]

    if not spec.get("supports_continuation") and scene.get("continuation") not in (None, "none"):
        scene["continuation"] = "none"
        notices.append(f"{label} no soporta continuación entre clips; se desactivó.")

    if not spec.get("supports_audio") and scene.get("generate_audio"):
        scene["generate_audio"] = False
        notices.append(f"{label} no genera audio; la toma será muda.")

    if not spec.get("supports_keyframes") and (scene.get("first_frame_id") or scene.get("last_frame_id")):
        notices.append(f"{label} no admite keyframes; se retiraron.")
    scene["first_frame_id"] = scene.get("first_frame_id") if spec.get("supports_keyframes") else None
    scene["last_frame_id"] = scene.get("last_frame_id") if spec.get("supports_keyframes") else None

    for field, limit, plural in (
        ("reference_ids", int(spec.get("max_references") or 0), "imágenes de referencia"),
        ("audio_reference_ids", int(spec.get("max_audio_references") or 0), "referencias de audio"),
    ):
        current = list(scene.get(field) or [])
        if not current:
            scene[field] = []
            continue
        if limit == 0:
            notices.append(f"{label} no acepta {plural}; se retiraron.")
            scene[field] = []
        elif len(current) > limit:
            notices.append(f"{plural.capitalize()} recortadas a {limit} para {label}.")
            scene[field] = current[:limit]
        else:
            scene[field] = current


def normalize_scene(raw: dict[str, Any]) -> dict[str, Any]:
    """Ensure a persisted scene object conforms to current studio invariants."""
    scene_id = raw.get("id")
    if not isinstance(scene_id, str) or not scene_id.strip():
        scene_id = str(uuid.uuid4())

    title = raw.get("title")
    clean_title = title.strip()[:MAX_TITLE_CHARS] if isinstance(title, str) and title.strip() else "Escena sin título"
    prompt = raw.get("prompt") if isinstance(raw.get("prompt"), str) else ""

    model = raw.get("model") if raw.get("model") in MODEL_DURATIONS else DEFAULT_MODEL
    spec = model_spec(model)

    try:
        parsed_duration = float(raw.get("duration", DEFAULT_DURATION))
    except (TypeError, ValueError):
        parsed_duration = float(DEFAULT_DURATION)
    duration, _ = clamp_duration_for_model(model, parsed_duration)

    raw_resolution = raw.get("resolution", DEFAULT_RESOLUTION)
    resolution = raw_resolution if raw_resolution in MODEL_RESOLUTIONS[model] else str(spec["default_resolution"])

    seed = raw.get("seed")
    clean_seed = int(seed) if isinstance(seed, int) and not isinstance(seed, bool) and seed >= 0 else None

    cut = raw.get("cut") if raw.get("cut") in CUT_KINDS else "soft"
    continuation = raw.get("continuation") if raw.get("continuation") in CONTINUATION_KINDS else "none"

    max_refs = int(spec.get("max_references") or 0)
    max_audio = int(spec.get("max_audio_references") or 0)

    return {
        "id": scene_id,
        "title": clean_title,
        "prompt": prompt[:MAX_PROMPT_CHARS],
        "model": model,
        "duration": duration,
        "resolution": resolution,
        "fps": DEFAULT_FPS,
        "seed": clean_seed,
        "cut": cut,
        "continuation": continuation if spec.get("supports_continuation") else "none",
        "reference_ids": _clean_id_list(raw.get("reference_ids"), max_refs),
        "audio_reference_ids": _clean_id_list(raw.get("audio_reference_ids"), max_audio),
        "first_frame_id": _clean_optional_id(raw.get("first_frame_id")) if spec.get("supports_keyframes") else None,
        "last_frame_id": _clean_optional_id(raw.get("last_frame_id")) if spec.get("supports_keyframes") else None,
        "generate_audio": bool(raw.get("generate_audio", True)) if spec.get("supports_audio") else False,
        "notes": raw.get("notes")[:2000] if isinstance(raw.get("notes"), str) else "",
    }


def normalize_state(raw: Any) -> dict[str, Any]:
    """Validate and normalize loaded JSON state."""
    if not isinstance(raw, dict):
        raise DomainValidationError("El archivo del proyecto no contiene un objeto JSON.")
    raw_scenes = raw.get("scenes", [])
    raw_takes = raw.get("takes", raw.get("jobs", []))
    raw_references = raw.get("references", [])
    if not isinstance(raw_scenes, list) or not isinstance(raw_takes, list):
        raise DomainValidationError("El archivo del proyecto tiene una estructura inválida.")
    if not isinstance(raw_references, list):
        raw_references = []

    scenes = [normalize_scene(item) for item in raw_scenes if isinstance(item, dict)]
    if not scenes:
        scenes = [new_scene("Escena 1")]

    takes = [dict(take) for take in raw_takes if isinstance(take, dict) and take.get("id")]
    references = [dict(ref) for ref in raw_references if isinstance(ref, dict) and ref.get("id")]
    bible = raw.get("character_bible")
    if not isinstance(bible, str):
        bible = ""

    return {
        "schema_version": SCHEMA_VERSION,
        "scenes": scenes,
        "takes": takes,
        "references": references,
        "character_bible": bible[:MAX_BIBLE_CHARS],
    }


def validate_scene_update(
    existing: dict[str, Any],
    patch: dict[str, Any],
    *,
    valid_reference_ids: set[str] | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Validate partial scene updates and return (updated_scene, optional_adjustment_notice)."""
    if not isinstance(patch, dict):
        raise DomainValidationError("Los cambios de la escena deben ser un objeto JSON.")

    updated = dict(existing)
    notices: list[str] = []

    if "title" in patch:
        title = patch["title"]
        if not isinstance(title, str):
            raise DomainValidationError("El título de la escena debe ser texto.")
        updated["title"] = title.strip()[:MAX_TITLE_CHARS] or "Escena sin título"

    if "prompt" in patch:
        prompt = patch["prompt"]
        if not isinstance(prompt, str):
            raise DomainValidationError("El prompt debe ser texto.")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise DomainValidationError(f"Reactor Studio admite hasta {MAX_PROMPT_CHARS} caracteres.")
        updated["prompt"] = prompt

    if "notes" in patch:
        notes = patch["notes"]
        if not isinstance(notes, str):
            raise DomainValidationError("Las notas de dirección deben ser texto.")
        updated["notes"] = notes[:2000]

    if "seed" in patch:
        seed = patch["seed"]
        if seed in (None, ""):
            updated["seed"] = None
        elif isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise DomainValidationError("La semilla debe ser un entero no negativo o null.")
        else:
            updated["seed"] = seed

    model_changed = False
    if "model" in patch:
        model = patch["model"]
        if model not in MODEL_DURATIONS:
            raise DomainValidationError("El modelo seleccionado no está soportado.")
        model_changed = model != updated.get("model")
        updated["model"] = model

    spec = model_spec(updated["model"])

    if "duration" in patch:
        raw_duration = patch["duration"]
        if isinstance(raw_duration, bool):
            raise DomainValidationError("La duración debe ser un número válido.")
        try:
            wanted = float(raw_duration)
        except (TypeError, ValueError) as exc:
            raise DomainValidationError("La duración debe ser un número válido.") from exc
        if wanted in MODEL_DURATIONS[updated["model"]]:
            updated["duration"] = wanted
        elif model_changed:
            clamped, _ = clamp_duration_for_model(updated["model"], wanted)
            updated["duration"] = clamped
            notices.append(f"Duración ajustada a {_fmt(clamped)} s para {spec['label']}.")
        else:
            allowed = ", ".join(_fmt(value) for value in MODEL_DURATIONS[updated["model"]])
            raise DomainValidationError(f"Duración no compatible ({_fmt(wanted)} s). Admitidas: {allowed}.")
    elif model_changed:
        clamped, adjusted = clamp_duration_for_model(updated["model"], float(updated["duration"]))
        updated["duration"] = clamped
        if adjusted:
            notices.append(f"Duración ajustada a {_fmt(clamped)} s para {spec['label']}.")

    if "resolution" in patch:
        resolution = patch["resolution"]
        if resolution in MODEL_RESOLUTIONS[updated["model"]]:
            updated["resolution"] = resolution
        elif model_changed:
            clamped, _ = clamp_resolution_for_model(updated["model"], str(resolution))
            updated["resolution"] = clamped
            notices.append(f"Resolución ajustada a {clamped} para {spec['label']}.")
        else:
            allowed = ", ".join(sorted(MODEL_RESOLUTIONS[updated["model"]]))
            raise DomainValidationError(f"Resolución no admitida por {spec['label']}. Admitidas: {allowed}.")
    elif model_changed:
        clamped, adjusted = clamp_resolution_for_model(updated["model"], str(updated["resolution"]))
        updated["resolution"] = clamped
        if adjusted:
            notices.append(f"Resolución ajustada a {clamped} para {spec['label']}.")

    if model_changed:
        _reconcile_capabilities(updated, spec, notices)

    if "cut" in patch:
        cut = patch["cut"]
        if cut not in CUT_KINDS:
            raise DomainValidationError("El tipo de corte debe ser 'soft' o 'hard'.")
        updated["cut"] = cut

    if "continuation" in patch:
        continuation = patch["continuation"]
        if continuation not in CONTINUATION_KINDS:
            raise DomainValidationError("La continuación debe ser 'none', 'latent' o 'frame'.")
        if not spec.get("supports_continuation") and continuation != "none":
            notices.append(f"{spec['label']} no soporta continuación; se ignorará.")
            continuation = "none"
        updated["continuation"] = continuation

    if "generate_audio" in patch:
        wants_audio = bool(patch["generate_audio"])
        if wants_audio and not spec.get("supports_audio"):
            notices.append(f"{spec['label']} no genera audio; la toma será muda.")
            wants_audio = False
        updated["generate_audio"] = wants_audio

    max_refs = int(spec.get("max_references") or 0)
    max_audio = int(spec.get("max_audio_references") or 0)

    for field, limit, label in (
        ("reference_ids", max_refs, "imágenes de referencia"),
        ("audio_reference_ids", max_audio, "referencias de audio"),
    ):
        if field not in patch:
            continue
        raw_value = patch[field]
        if raw_value is None:
            updated[field] = []
            continue
        if not isinstance(raw_value, list):
            raise DomainValidationError(f"Las {label} deben enviarse como lista.")
        ids: list[str] = []
        for item in raw_value:
            if not isinstance(item, str) or not item.strip():
                raise DomainValidationError(f"Identificador de {label} no válido.")
            clean = item.strip()
            if valid_reference_ids is not None and clean not in valid_reference_ids:
                raise DomainValidationError(f"La referencia {clean[:8]} no existe en la bóveda.")
            if clean not in ids:
                ids.append(clean)
        if len(ids) > limit:
            raise DomainValidationError(f"{spec['label']} admite hasta {limit} {label}.")
        if ids and limit == 0:
            notices.append(f"{spec['label']} no acepta {label}; se ignorarán.")
            ids = []
        updated[field] = ids

    for field in ("first_frame_id", "last_frame_id"):
        if field not in patch:
            continue
        value = _clean_optional_id(patch[field])
        if value is not None and not spec.get("supports_keyframes"):
            notices.append(f"{spec['label']} no admite keyframes; se ignorará.")
        elif value is not None and valid_reference_ids is not None and value not in valid_reference_ids:
            raise DomainValidationError("El keyframe seleccionado no existe en la bóveda.")
        else:
            updated[field] = value

    updated["fps"] = DEFAULT_FPS
    notice = " ".join(notices) if notices else None
    return updated, notice


def _fmt(value: float) -> str:
    return f"{value:g}"


def build_shot_plan(scenes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn an ordered scene list into longlive-v2 chunk-scheduled shot commands.

    `schedule_shot` y `schedule_scene_cut` reciben `at_session_chunk`, medido en
    chunks totales desde el último `start`. Esto permite guionizar toda la
    secuencia por adelantado, con cortes frame-accurate y sin carrera de red.
    """
    plan: list[dict[str, Any]] = []
    cursor = 0
    for index, scene in enumerate(scenes):
        chunks = seconds_to_chunks(scene["model"], float(scene["duration"]))
        if index == 0:
            plan.append({"command": "set_shot", "at_session_chunk": 0, "data": {"prompt": scene["prompt"]},
                         "scene_id": scene["id"], "chunks": chunks})
        else:
            command = "schedule_scene_cut" if scene.get("cut") == "hard" else "schedule_shot"
            plan.append({
                "command": command,
                "at_session_chunk": cursor,
                "data": {"prompt": scene["prompt"], "at_session_chunk": cursor},
                "scene_id": scene["id"],
                "chunks": chunks,
            })
        cursor += chunks
    return plan


def build_enqueue_payload(
    scene: dict[str, Any],
    *,
    reference_images: list[Any] | None = None,
    reference_audios: list[Any] | None = None,
    first_frame: Any = None,
    last_frame: Any = None,
    continue_from_clip_id: str | None = None,
) -> dict[str, Any]:
    """Build the `enqueue` command payload for fast-h3-omni from validated FileRefs."""
    spec = model_spec(scene["model"])
    prompt = str(scene.get("prompt") or "").strip()
    if not prompt:
        raise DomainValidationError("Escribe la descripción cinematográfica antes de generar.")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise DomainValidationError(f"El prompt excede los {MAX_PROMPT_CHARS} caracteres.")

    duration = float(scene.get("duration") or 0.0)
    if duration not in MODEL_DURATIONS[scene["model"]]:
        raise DomainValidationError("La duración no pertenece al conjunto admitido por el modelo.")

    images = list(reference_images or [])
    audios = list(reference_audios or [])
    max_refs = int(spec.get("max_references") or 0)
    max_audio = int(spec.get("max_audio_references") or 0)
    if len(images) > max_refs:
        raise DomainValidationError(f"Demasiadas imágenes de referencia (máximo {max_refs}).")
    if len(audios) > max_audio:
        raise DomainValidationError(f"Demasiadas referencias de audio (máximo {max_audio}).")
    if audios and not images and not continue_from_clip_id:
        raise DomainValidationError(
            "El audio de referencia exige al menos una imagen de referencia o continuar desde otro clip."
        )
    if (first_frame is not None or last_frame is not None) and not images:
        raise DomainValidationError("Los keyframes exigen al menos una imagen de referencia en el mismo envío.")

    continuation = str(scene.get("continuation") or "none")
    if continuation != "none" and not continue_from_clip_id:
        raise DomainValidationError("La continuación exige un clip de origen generado en esta sesión.")
    if continuation == "frame" and first_frame is not None:
        raise DomainValidationError(
            "La continuación 'frame' aporta su propio primer frame: no se admite first_frame_image."
        )

    payload: dict[str, Any] = {"prompt": prompt, "seconds": duration}
    if images:
        payload["reference_images"] = images
    if audios:
        payload["reference_audios"] = audios
    if first_frame is not None:
        payload["first_frame_image"] = first_frame
    if last_frame is not None:
        payload["last_frame_image"] = last_frame
    if continue_from_clip_id:
        payload["continue_from_clip_id"] = continue_from_clip_id
        if continuation != "none":
            payload["continue_mode"] = continuation
    if isinstance(scene.get("seed"), int):
        payload["seed"] = int(scene["seed"])
    return payload


def new_take(
    scene: dict[str, Any],
    *,
    session_id: str | None = None,
    metadata: str = "",
) -> dict[str, Any]:
    """Create a persisted take record before any billable work starts."""
    return {
        "id": str(uuid.uuid4()),
        "scene_id": scene["id"],
        "scene_title": scene.get("title", "Escena"),
        "model": scene.get("model", DEFAULT_MODEL),
        "session_id": session_id,
        "clip_id": None,
        "duration": float(scene.get("duration") or DEFAULT_DURATION),
        "resolution": scene.get("resolution", DEFAULT_RESOLUTION),
        "metadata": metadata[:2000],
        "status": TAKE_QUEUED,
        "output_path": None,
        "error": None,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "finished_at": None,
        "ready_seconds": None,
        "usd_spent": None,
        "credits_spent": None,
    }
