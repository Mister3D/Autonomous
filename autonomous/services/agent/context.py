"""Typed run context for one Pi prompt (wraps the historical free-form state dict)."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from autonomous.services.agent.guard.phase import (
    GuardPhase,
    RunPhase,
    apply_guard_phase,
    guard_phase_from_legacy,
)


@dataclass
class RunContext:
    """One live agent turn.

    Handlers may still use mapping-style access (``ctx["action_count"]``) so the
    mechanical split stays behaviour-compatible with the old ``state`` dict.
    Prefer the typed ``phase`` / ``guard_phase`` properties for new code.
    """

    bot: str
    home: Path | None
    model: str
    session_id: str
    settled: threading.Event
    data: dict[str, Any] = field(default_factory=dict)
    phase: RunPhase = RunPhase.STARTING

    @classmethod
    def build(
        cls,
        *,
        bot: str,
        home: Path | None,
        model: str,
        session_id: str,
        settled: threading.Event,
        action_count: int,
        action_limit: int,
        review_every: int,
        gate_mode: dict[str, int] | None = None,
        gate_phase: GuardPhase | None = None,
    ) -> RunContext:
        data: dict[str, Any] = {
            "content": "",
            "msg_id": None,
            "tool_msgs": {},
            "tool_args": {},
            "last_shot_id": None,
            "tool_base_shot": {},
            "pending_images_md": [],
            "mail_sent": [],
            "settled": settled,
            "aborted": False,
            "error": None,
            "action_count": action_count,
            "action_limit": action_limit,
            "review_every": review_every,
            "reviews_steered": set(),
            "guard_gate": None,
            "guard_gate_count": None,
            "guard_gate_violation": False,
            "guard_tools_blocked": False,
            "tools_in_flight": 0,
            "review_due_count": None,
            "compaction_msg_id": None,
            "compaction_fail_count": 0,
            "compacting": False,
            "llm_turn_ensured": False,
            "guard_resume_task": False,
            "pending_secret_reformulate": False,
            "meta_base": {
                "pi_session_id": session_id,
                "model": model,
            },
            "guard_phase": GuardPhase.OFF.value,
            "run_phase": RunPhase.STARTING.value,
        }
        ctx = cls(
            bot=bot,
            home=home,
            model=model,
            session_id=session_id,
            settled=settled,
            data=data,
            phase=RunPhase.STARTING,
        )
        if gate_mode:
            data["guard_gate"] = "awaiting"
            data["guard_gate_count"] = int(gate_mode.get("count") or 0)
            phase = gate_phase or GuardPhase.GATE_ONLY
            if phase is GuardPhase.GATE_ONLY:
                data["guard_tools_blocked"] = True
            apply_guard_phase(data, phase)
        return ctx

    # --- mapping compatibility ---
    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value
        if key in (
            "guard_gate",
            "guard_tools_blocked",
            "guard_resume_task",
            "review_due_count",
        ):
            self.data["guard_phase"] = guard_phase_from_legacy(self.data).value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def setdefault(self, key: str, default: Any = None) -> Any:
        return self.data.setdefault(key, default)

    def pop(self, key: str, default: Any = None) -> Any:
        return self.data.pop(key, default)

    def __contains__(self, key: object) -> bool:
        return key in self.data

    @property
    def guard_phase(self) -> GuardPhase:
        raw = self.data.get("guard_phase")
        try:
            return GuardPhase(str(raw))
        except ValueError:
            return guard_phase_from_legacy(self.data)

    @guard_phase.setter
    def guard_phase(self, phase: GuardPhase) -> None:
        apply_guard_phase(self.data, phase)

    def set_phase(self, phase: RunPhase) -> None:
        self.phase = phase
        self.data["run_phase"] = phase.value
