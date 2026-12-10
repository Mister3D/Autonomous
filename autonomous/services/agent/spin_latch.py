"""Spin totals that outlive one ``start_run``.

``RunContext`` is rebuilt for every prompt, including host follow-ups
(finish-after-abort, guard resume, secret reformulation, desk resume).
Those used to zero ``spin_look_total``, so a task could pass the ceiling
once per slice. The latch lasts until the next real user, webhook, or
cron message.
"""

from __future__ import annotations

import threading
from typing import Any

_SPIN_KEYS = (
    "spin_look_count",
    "spin_look_total",
    "spin_shell_count",
    "spin_shell_total",
    "spin_aborted",
    "spin_vision_gated",
)

_VISION_TOOLS = frozenset({"vm_look", "vm_ground"})
# After the ceiling, a follow-up may still call look. A few refusals are
# enough for the model to answer; more than that aborts without another
# finish-after-abort run.
_BLOCK_ABORT_AT = 3
# After the last look-spin steer, further looks are refused until a real
# progress tool runs — otherwise Escape/look loops burn the tool budget.
_GATE_REFUSAL = (
    "HOST — vm_look and vm_ground are paused: too many screen reads without "
    "finishing the task. Use this app's menus or keyboard (vm_key / vm_type), "
    "or vm_drag / vm_click once — or switch packaged app of the same kind. "
    "Do not call vm_look or vm_ground until after that action."
)

_HOST_KEEP_PREFIXES = (
    "HOST —",
    "GUARD:CONTINUE",
    "GUARD RAIL",
    "SECRET BLOCKED:",
    "Continue from where you left off.",
)

_latches: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def host_followup_keeps_spin(message: str) -> bool:
    """True for host prompts that continue the same user task."""
    text = str(message or "").lstrip()
    return text.startswith(_HOST_KEEP_PREFIXES)


def clear_spin_latch(bot: str) -> None:
    with _lock:
        _latches.pop(bot, None)


def remember_spin_latch(bot: str, state: dict[str, Any]) -> None:
    """Copy spin counters off the live run so the next follow-up can restore them."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        for key in _SPIN_KEYS:
            if key in state:
                slot[key] = state.get(key)


def restore_spin_latch(bot: str, state: dict[str, Any]) -> None:
    with _lock:
        slot = _latches.get(bot)
        if not slot:
            return
        for key in _SPIN_KEYS:
            if key in slot:
                state[key] = slot[key]


def apply_spin_latch_for_prompt(
    bot: str, message: str, state: dict[str, Any]
) -> None:
    """Keep the ceiling on host follow-ups; clear it for a new user task."""
    if host_followup_keeps_spin(message):
        restore_spin_latch(bot, state)
    else:
        clear_spin_latch(bot)


def spin_finish_already_kicked(bot: str) -> bool:
    with _lock:
        return bool((_latches.get(bot) or {}).get("finish_kicked"))


def note_spin_finish_kicked(bot: str) -> None:
    with _lock:
        _latches.setdefault(bot, {})["finish_kicked"] = True


def refuse_latched_vision(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Block ``vm_look`` / ``vm_ground`` after the ceiling or the soft gate.

    Returns ``(error_text, abort_run)``. ``abort_run`` is set only after
    repeated blocked calls so the model can still answer once it sees the error.
    Soft gate (``spin_vision_gated``) refuses looks without aborting the run.
    """
    if tool_name not in _VISION_TOOLS:
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot:
            return None, False
        if slot.get("spin_aborted"):
            count = int(slot.get("blocked_vision") or 0) + 1
            slot["blocked_vision"] = count
            text = (
                "HOST — vm_look and vm_ground are blocked for the rest of this task: "
                "the screen-reading ceiling was already reached. Answer the user now. "
                "You may use vm_type, vm_key, vm_click, vm_drag, or one vm_screenshot. "
                "Do not call vm_look or vm_ground again."
            )
            return text, count >= _BLOCK_ABORT_AT
        if slot.get("spin_vision_gated"):
            return _GATE_REFUSAL, False
    return None, False


def note_vision_gate(bot: str, gated: bool) -> None:
    """Pause or reopen look/ground after the last spin steer / real progress."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_vision_gated"] = True
        else:
            slot.pop("spin_vision_gated", None)
