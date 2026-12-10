"""Typed run / guard phases for the Pi agent runtime."""

from __future__ import annotations

from enum import Enum


class RunPhase(str, Enum):
    """Host-side lifecycle of one Pi prompt turn."""

    STARTING = "starting"
    STREAMING = "streaming"
    TOOLS = "tools"
    WAITING_HUMAN = "waiting_human"
    SETTLING = "settling"
    DONE = "done"


class GuardPhase(str, Enum):
    """Review-gate state machine (Actions guard-rail)."""

    OFF = "off"
    REVIEW_DUE = "review_due"
    AWAITING_TOKEN = "awaiting_token"
    GATE_ONLY = "gate_only"
    RESUME_TASK = "resume_task"


def guard_phase_from_legacy(state: dict) -> GuardPhase:
    """Map the historical free-form flags onto ``GuardPhase``."""
    if state.get("guard_tools_blocked"):
        return GuardPhase.GATE_ONLY
    if state.get("guard_gate") == "awaiting":
        return GuardPhase.AWAITING_TOKEN
    if state.get("review_due_count") is not None:
        return GuardPhase.REVIEW_DUE
    if state.get("guard_resume_task"):
        return GuardPhase.RESUME_TASK
    return GuardPhase.OFF


def apply_guard_phase(state: dict, phase: GuardPhase) -> None:
    """Write legacy flags from a typed phase (compat for handlers still on dict)."""
    state["guard_phase"] = phase.value
    if phase is GuardPhase.OFF:
        state["guard_gate"] = None
        state["guard_tools_blocked"] = False
        state["guard_resume_task"] = False
        state.pop("review_due_count", None)
    elif phase is GuardPhase.REVIEW_DUE:
        state["guard_gate"] = None
        state["guard_tools_blocked"] = False
    elif phase is GuardPhase.AWAITING_TOKEN:
        state["guard_gate"] = "awaiting"
        state["guard_tools_blocked"] = False
    elif phase is GuardPhase.GATE_ONLY:
        state["guard_gate"] = "awaiting"
        state["guard_tools_blocked"] = True
    elif phase is GuardPhase.RESUME_TASK:
        state["guard_resume_task"] = True
        state["guard_gate"] = None
        state["guard_tools_blocked"] = False
