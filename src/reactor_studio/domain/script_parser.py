"""Multi-format screenplay & subtitle parser (.txt, .md, .fountain, .srt)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from reactor_studio.config import (
    DEFAULT_DURATION,
    DEFAULT_MODEL,
    MAX_BIBLE_CHARS,
    MAX_PROMPT_CHARS,
    MAX_SCRIPT_CHARS,
    MAX_TITLE_CHARS,
    MODEL_DURATIONS,
)
from reactor_studio.domain.models import DomainValidationError, clamp_duration_for_model

_SRT_BLOCK_RE = re.compile(
    r"(?:^|\n)\s*\d+\s*\n"
    r"(\d{2}:\d{2}:\d{2}[,\.]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[,\.]\d{3})[^\n]*\n"
    r"(.*?)(?=\n\s*\n\s*\d+\s*\n|\Z)",
    re.DOTALL,
)

_HEADING_RE = re.compile(
    r"^(?:"
    r"#{1,4}\s+(?P<md>.+?)"
    r"|(?P<slug>(?:INT\.|EXT\.|INT\./EXT\.|EXT\./INT\.|I/E\.)[^\n]+)"
    r"|(?P<labeled>(?:ESCENA|SCENE|SC|ACTO|PLANO)\s*[-#:]?\s*\d+[^\n]*)"
    r"|(?P<timed>\d{1,2}:\d{2}\s*[–—-]\s*\d{1,2}:\d{2}\s*(?:\||:|-)?\s*[^\n]*)"
    r")$",
    re.IGNORECASE,
)

_TIME_RANGE_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[–—-]\s*(\d{1,2}):(\d{2})")

MAX_IMPORTED_SCENES = 40


def _snap_duration(raw_seconds: float | None, model: str = DEFAULT_MODEL) -> float:
    """Snap a detected duration onto the model's allowed durations."""
    if raw_seconds is None or raw_seconds <= 0:
        return float(DEFAULT_DURATION)
    snapped, _ = clamp_duration_for_model(model, float(raw_seconds))
    return snapped


def _srt_ts_to_seconds(ts: str) -> float:
    clean = ts.replace(",", ".")
    hh, mm, ss = clean.split(":")
    return int(hh) * 3600 + int(mm) * 60 + float(ss)


def _clean_heading(text: str) -> str:
    cleaned = re.sub(r"[*_`#]+", "", text).strip(" -|:\t")
    return cleaned[:MAX_TITLE_CHARS] or "Escena importada"


def _parse_srt(content: str, model: str) -> dict[str, Any]:
    matches = list(_SRT_BLOCK_RE.finditer(content.replace("\r\n", "\n")))
    if not matches:
        return _parse_structured_text(content, model)

    scenes: list[dict[str, Any]] = []
    bucket_lines: list[str] = []
    bucket_start: float | None = None
    bucket_end: float = 0.0

    def flush_bucket() -> None:
        nonlocal bucket_lines, bucket_start, bucket_end
        if not bucket_lines or bucket_start is None:
            return
        span = max(4.0, bucket_end - bucket_start)
        duration = _snap_duration(span, model)
        idx = len(scenes) + 1
        start_m, start_s = divmod(int(bucket_start), 60)
        end_m, end_s = divmod(int(bucket_end), 60)
        title = f"SRT {idx:02d} ({start_m:02d}:{start_s:02d}–{end_m:02d}:{end_s:02d})"
        prompt = " ".join(bucket_lines).strip()[:MAX_PROMPT_CHARS]
        scenes.append({
            "title": title[:MAX_TITLE_CHARS],
            "prompt": prompt,
            "duration": duration,
            "model": model,
        })
        bucket_lines = []
        bucket_start = None
        bucket_end = 0.0

    for match in matches:
        start = _srt_ts_to_seconds(match.group(1))
        end = _srt_ts_to_seconds(match.group(2))
        text = re.sub(r"<[^>]+>", "", match.group(3))
        text = " ".join(line.strip() for line in text.splitlines() if line.strip())
        if not text:
            continue
        if bucket_start is None:
            bucket_start = start
        if (end - bucket_start) > 10.5 and bucket_lines:
            flush_bucket()
            bucket_start = start
        bucket_lines.append(text)
        bucket_end = end

    flush_bucket()
    return {"format": "srt", "scenes": scenes[:MAX_IMPORTED_SCENES], "bible_excerpt": ""}


def _parse_structured_text(content: str, model: str) -> dict[str, Any]:
    normalized = content.replace("\r\n", "\n").strip()
    lines = normalized.splitlines()

    preamble_lines: list[str] = []
    sections: list[tuple[str, float | None, list[str]]] = []
    current_title: str | None = None
    current_duration: float | None = None
    current_body: list[str] = []

    for line in lines:
        stripped = line.strip()
        match = _HEADING_RE.match(stripped)
        if match:
            if current_title is not None:
                sections.append((current_title, current_duration, current_body))
            heading_raw = next(value for value in match.groupdict().values() if value is not None)
            time_match = _TIME_RANGE_RE.search(heading_raw)
            detected_seconds: float | None = None
            if time_match:
                m1, s1, m2, s2 = (int(x) for x in time_match.groups())
                diff = (m2 * 60 + s2) - (m1 * 60 + s1)
                if diff > 0:
                    detected_seconds = _snap_duration(float(diff), model)
            current_title = _clean_heading(heading_raw)
            current_duration = detected_seconds
            current_body = []
        else:
            if current_title is None:
                preamble_lines.append(line)
            else:
                current_body.append(line)

    if current_title is not None:
        sections.append((current_title, current_duration, current_body))

    scenes: list[dict[str, Any]] = []
    if sections:
        for title, duration, body_lines in sections:
            body = "\n".join(body_lines).strip()
            if not body and not title:
                continue
            scenes.append({
                "title": title[:MAX_TITLE_CHARS],
                "prompt": body[:MAX_PROMPT_CHARS],
                "duration": _snap_duration(duration, model),
                "model": model,
            })
    else:
        paragraphs = [block.strip() for block in re.split(r"\n\s*\n+", normalized) if block.strip()]
        for idx, paragraph in enumerate(paragraphs[:MAX_IMPORTED_SCENES], start=1):
            first_line = paragraph.splitlines()[0].strip()
            short_title = first_line[:48].rstrip(".,;:")
            title = f"Escena {idx:02d} · {short_title}" if short_title else f"Escena {idx:02d}"
            scenes.append({
                "title": title[:MAX_TITLE_CHARS],
                "prompt": paragraph[:MAX_PROMPT_CHARS],
                "duration": _snap_duration(None, model),
                "model": model,
            })

    bible_excerpt = "\n".join(preamble_lines).strip()[:MAX_BIBLE_CHARS]
    return {"format": "script", "scenes": scenes[:MAX_IMPORTED_SCENES], "bible_excerpt": bible_excerpt}


def parse_script_document(filename: str, content: str, model: str = DEFAULT_MODEL) -> dict[str, Any]:
    """Parse a screenplay, markdown breakdown, Fountain file, or SRT subtitle into studio scenes."""
    if not isinstance(content, str) or not content.strip():
        raise DomainValidationError("El archivo de guion está vacío.")
    if len(content) > MAX_SCRIPT_CHARS:
        raise DomainValidationError(f"El archivo excede el límite de {MAX_SCRIPT_CHARS:,} caracteres.")
    if model not in MODEL_DURATIONS:
        raise DomainValidationError(f"Modelo no soportado: {model}")

    suffix = Path(filename or "guion.txt").suffix.lower()
    if suffix == ".srt":
        parsed = _parse_srt(content, model)
    else:
        parsed = _parse_structured_text(content, model)
        if suffix in {".fountain", ".md", ".txt"}:
            parsed["format"] = suffix.lstrip(".")

    if not parsed["scenes"]:
        raise DomainValidationError("No se pudieron detectar escenas en el archivo proporcionado.")

    parsed["filename"] = Path(filename or "guion.txt").name
    parsed["scene_count"] = len(parsed["scenes"])
    parsed["model"] = model
    return parsed
