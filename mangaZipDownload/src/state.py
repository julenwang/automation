"""Persistent download state and per-host cooldown tracking."""

from __future__ import annotations

import json
import time
from pathlib import Path


class DownloadState:
    """Manages completed URLs and per-host cooldown timestamps in a JSON file."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.data: dict = {"completed": {}, "last_download_at": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
            self.data.setdefault("completed", {})
            self.data.setdefault("last_download_at", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def is_done(self, url: str) -> bool:
        return url in self.data["completed"]

    def mark_done(self, url: str, file_path: str) -> None:
        self.data["completed"][url] = file_path
        self.save()

    def record_download_time(self, host: str, ts: float | None = None) -> None:
        self.data["last_download_at"][host] = time.time() if ts is None else ts
        self.save()

    def remaining_cooldown(
        self, host: str, cooldown_sec: int, now: float | None = None
    ) -> float:
        last_ts = self.data["last_download_at"].get(host)
        if last_ts is None:
            return 0.0
        current = time.time() if now is None else now
        return max(0.0, cooldown_sec - (current - float(last_ts)))
