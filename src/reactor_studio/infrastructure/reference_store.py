"""Local binary vault for visual references, keyframes, and audio references.

`fast-h3-omni` acepta hasta 9 imágenes de referencia (JPEG/PNG/WebP) y hasta 3
clips de audio de 2 a 15 s (WAV, MP3, AAC/M4A, OGG/Opus, FLAC o WebM), además de
keyframes de primer y último frame. Todo se guarda aquí, nunca en project.json.
"""

from __future__ import annotations

import base64
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reactor_studio.config import MAX_REFERENCE_BYTES, REFERENCES_DIR
from reactor_studio.domain.models import DomainValidationError

MAX_AUDIO_BYTES = 15 * 1024 * 1024

_IMAGE_URI_RE = re.compile(
    r"^data:(image/(?:jpeg|jpg|png|webp));base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE
)
_AUDIO_URI_RE = re.compile(
    r"^data:(audio/(?:wav|x-wav|wave|mpeg|mp3|mp4|aac|x-m4a|m4a|ogg|opus|flac|webm))"
    r";base64,([A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)

_MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/flac": ".flac",
    "audio/webm": ".weba",
}

_EXT_TO_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".weba": "audio/webm",
}

IMAGE_KINDS = frozenset({"image", "video_keyframe", "keyframe"})
AUDIO_KINDS = frozenset({"audio", "audio_reference"})


class ReferenceStore:
    """Stores reference media strictly inside data/references/ without bloating project.json."""

    def __init__(self, directory: Path | str = REFERENCES_DIR) -> None:
        self.directory = Path(directory)

    def save_data_uri(
        self,
        data_uri: str,
        *,
        label: str = "",
        kind: str = "image",
        source_name: str = "",
        timestamp_sec: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> dict[str, Any]:
        """Decode, validate, and persist an image or audio Data URI; return a metadata record."""
        if not isinstance(data_uri, str):
            raise DomainValidationError("La referencia debe enviarse como Data URI.")

        cleaned = data_uri.strip()
        image_match = _IMAGE_URI_RE.match(cleaned)
        audio_match = None if image_match else _AUDIO_URI_RE.match(cleaned)
        if not image_match and not audio_match:
            raise DomainValidationError(
                "Formato no admitido. Usa JPG, PNG o WEBP para imagen; WAV, MP3, AAC/M4A, "
                "OGG/Opus, FLAC o WebM para audio."
            )

        match = image_match or audio_match
        assert match is not None
        media = "image" if image_match else "audio"
        mime = match.group(1).lower()
        if mime == "image/jpg":
            mime = "image/jpeg"
        ext = _MIME_TO_EXT[mime]

        try:
            raw_bytes = base64.b64decode(match.group(2), validate=True)
        except Exception as exc:  # noqa: BLE001 - base64 raises several binascii errors
            raise DomainValidationError("Los datos base64 de la referencia están dañados.") from exc

        limit = MAX_AUDIO_BYTES if media == "audio" else MAX_REFERENCE_BYTES
        if not raw_bytes or len(raw_bytes) > limit:
            raise DomainValidationError(
                f"El archivo debe pesar entre 1 byte y {limit // (1024 * 1024)} MB."
            )

        ref_id = str(uuid.uuid4())
        filename = f"ref_{ref_id}{ext}"
        self.directory.mkdir(parents=True, exist_ok=True)
        target = (self.directory / filename).resolve()
        self._assert_contained(target)
        target.write_bytes(raw_bytes)

        clean_label = (label or source_name or ("Audio de referencia" if media == "audio" else "Referencia visual"))
        clean_kind = self._normalize_kind(kind, media)

        return {
            "id": ref_id,
            "filename": filename,
            "mime": mime,
            "media": media,
            "size_bytes": len(raw_bytes),
            "label": clean_label.strip()[:120],
            "kind": clean_kind,
            "source_name": (source_name or "")[:140],
            "timestamp_sec": round(float(timestamp_sec), 2) if isinstance(timestamp_sec, (int, float)) else None,
            "width": int(width) if isinstance(width, int) and width > 0 else None,
            "height": int(height) if isinstance(height, int) and height > 0 else None,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    @staticmethod
    def _normalize_kind(kind: str, media: str) -> str:
        if media == "audio":
            return kind if kind in AUDIO_KINDS else "audio"
        return kind if kind in IMAGE_KINDS else "image"

    def resolve_path(self, filename: str) -> Path | None:
        """Safely resolve a stored reference filename strictly inside references_dir."""
        if not isinstance(filename, str) or not filename or "/" in filename or "\\" in filename:
            return None
        candidate = (self.directory / filename).resolve()
        if not self._is_contained(candidate) or not candidate.is_file():
            return None
        if candidate.suffix.lower() not in _EXT_TO_MIME:
            return None
        return candidate

    def load_bytes(self, ref_record: dict[str, Any]) -> bytes:
        """Read raw stored bytes, the cheapest way to hand a file to reactor_sdk.upload_file."""
        path = self.resolve_path(str(ref_record.get("filename") or ""))
        if path is None:
            raise DomainValidationError("No se encontró el archivo local de la referencia.")
        return path.read_bytes()

    def load_path(self, ref_record: dict[str, Any]) -> Path:
        path = self.resolve_path(str(ref_record.get("filename") or ""))
        if path is None:
            raise DomainValidationError("No se encontró el archivo local de la referencia.")
        return path

    def load_data_uri(self, ref_record: dict[str, Any]) -> str:
        """Read a stored image reference and return a spec-compliant base64 Data URI."""
        if str(ref_record.get("media") or "image") != "image":
            raise DomainValidationError("Solo las imágenes pueden enviarse como Data URI a Meta.")
        mime = str(
            ref_record.get("mime")
            or _EXT_TO_MIME.get(
                Path(str(ref_record.get("filename") or "")).suffix.lower(), "image/jpeg"
            )
        )
        encoded = base64.b64encode(self.load_bytes(ref_record)).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def delete_file(self, filename: str) -> None:
        path = self.resolve_path(filename)
        if path is not None and path.exists():
            path.unlink()

    def _is_contained(self, candidate: Path) -> bool:
        root = self.directory.resolve()
        try:
            return os.path.commonpath((str(root), str(candidate))) == str(root)
        except ValueError:
            return False

    def _assert_contained(self, candidate: Path) -> None:
        if not self._is_contained(candidate):
            raise DomainValidationError("Ruta de referencia fuera del directorio permitido.")
