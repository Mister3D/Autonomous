"""Persist GuardPhase across process restarts (light JSON under the bot Pi dir)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from autonomous.paths import bot_pi_dir
from autonomous.services.agent.guard.phase import GuardPhase

log = logging.getLogger("autonomous.agent.guard")

_FILENAME = "guard_phase.json"
_PERSISTABLE = frozenset(
    {
        GuardPhase.AWAITING_TOKEN.value,
        GuardPhase.GATE_ONLY.value,
        GuardPhase.RESUME_TASK.value,
    }
)


def _path(bot: str, home: Path | None) -> Path:
    return bot_pi_dir(bot, home) / _FILENAME


def save_guard_phase(
    bot: str,
    phase: GuardPhase | str,
    *,
    home: Path | None = None,
    count: int = 0,
    limit: int = 1000,
    review_every: int = 0,
) -> None:
    """Write phase to disk. Non-persistable phases clear the file."""
    name = str(bot or "").strip()
    if not name:
        return
    value = phase.value if isinstance(phase, GuardPhase) else str(phase or "")
    path = _path(name, home)
    try:
        if value not in _PERSISTABLE:
            if path.is_file():
                path.unlink()
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "phase": value,
            "count": int(count),
            "limit": int(limit),
            "review_every": int(review_every),
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    except Exception:
        log.exception("save guard phase failed for %s", name)


def load_guard_phase(
    bot: str, *, home: Path | None = None
) -> dict[str, Any] | None:
    """Return persisted gate info, or None."""
    name = str(bot or "").strip()
    if not name:
        return None
    path = _path(name, home)
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        phase = str(data.get("phase") or "")
        if phase not in _PERSISTABLE:
            return None
        return {
            "phase": phase,
            "count": int(data.get("count") or 0),
            "limit": int(data.get("limit") or 1000),
            "review_every": int(data.get("review_every") or 0),
        }
    except Exception:
        log.exception("load guard phase failed for %s", name)
        return None


def clear_guard_phase(bot: str, *, home: Path | None = None) -> None:
    save_guard_phase(bot, GuardPhase.OFF, home=home)
