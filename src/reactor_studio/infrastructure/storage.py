"""Atomic local JSON persistence for Reactor Studio projects."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from reactor_studio.config import STATE_PATH
from reactor_studio.domain.models import new_state, normalize_state


def load_state(path: Path | str = STATE_PATH) -> dict[str, Any]:
    """Load and normalize the project state from disk, or return a fresh state if absent."""
    target = Path(path)
    if not target.exists():
        return new_state()

    with target.open("r", encoding="utf-8") as state_file:
        raw = json.load(state_file)
    return normalize_state(raw)


def save_state(state: dict[str, Any], path: Path | str = STATE_PATH) -> None:
    """Persist project state atomically via same-directory temp file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=".project-",
            suffix=".tmp",
            delete=False,
        ) as state_file:
            temporary_path = Path(state_file.name)
            json.dump(state, state_file, ensure_ascii=False, indent=2)
            state_file.write("\n")
        os.replace(temporary_path, target)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


class ProjectRepository:
    """Thread-safe repository wrapping atomic JSON persistence."""

    def __init__(self, path: Path | str = STATE_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            return load_state(self.path)

    def save(self, state: dict[str, Any]) -> None:
        with self._lock:
            save_state(state, self.path)
