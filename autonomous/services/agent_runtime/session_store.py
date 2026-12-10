"""Durable per-bot transcript (JSONL), equivalent role to Pi session files."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from autonomous.paths import bot_pi_dir


class SessionStore:
    """Append-only JSONL under ``bots/<bot>/pi/sessions/<id>.jsonl``."""

    def __init__(self, bot: str, session_id: str, *, home: Path | None = None) -> None:
        self.bot = bot
        self.session_id = session_id
        self.home = home
        root = bot_pi_dir(bot, home) / "sessions"
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / f"{session_id}.jsonl"
        self._lock = threading.Lock()
        self.system = ""
        self.messages: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("type") == "meta":
                self.system = str(obj.get("system") or self.system)
                continue
            if obj.get("role"):
                self.messages.append(obj)

    def set_system(self, text: str) -> None:
        with self._lock:
            if self.system == text and self.path.is_file():
                return
            self.system = text
            self._rewrite()

    def append(self, message: dict[str, Any]) -> None:
        with self._lock:
            self.messages.append(message)
            line = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def replace_messages(self, messages: list[dict[str, Any]]) -> None:
        with self._lock:
            self.messages = list(messages)
            self._rewrite()

    def _rewrite(self) -> None:
        lines = [
            json.dumps(
                {"type": "meta", "system": self.system, "session_id": self.session_id},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        ]
        for msg in self.messages:
            lines.append(json.dumps(msg, ensure_ascii=False, separators=(",", ":")))
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        tmp.replace(self.path)
