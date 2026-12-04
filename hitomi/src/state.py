"""Persistent download state for skipping completed hitomi.la galleries."""

from __future__ import annotations

import json
from pathlib import Path


class DownloadState:
    """Tracks completed gallery IDs in a local JSON file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._data: dict[str, dict[str, str]] = {"completed": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("completed"), dict):
                self._data["completed"] = dict(loaded["completed"])
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def is_done(self, gallery_id: str) -> bool:
        return gallery_id in self._data["completed"]

    def mark_done(self, gallery_id: str, output_dir: str) -> None:
        self._data["completed"][gallery_id] = output_dir
        self._save()
