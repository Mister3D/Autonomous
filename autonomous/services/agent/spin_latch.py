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
    "spin_vision_verify_pending",
    "spin_key_count",
    "spin_key_gated",
    "spin_click_count",
    "spin_click_gated",
    "spin_shell_gated",
    "spin_progress_drag",
    "gui_launch_count",
    "spin_hop_gated",
    "desk_gui_active",
    "spin_pre_stroke_tools",
    "spin_had_stroke",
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
    "finishing the task. Stay on the open app: use its menus or keyboard "
    "(vm_key / vm_type), or one real vm_drag on the task surface (a tiny or "
    "repeated drag does not count). Do not hop apps yet. Do not call "
    "vm_look or vm_ground until after that action (one verifying look is "
    "allowed right after a real stroke)."
)

_KEY_GATE_REFUSAL = (
    "HOST — vm_key is paused: too many keyboard chords without a stroke or "
    "typed text. Focus the window (wmctrl -a), then one real vm_drag or "
    "vm_type on the task surface (a toolbar click or micro-drag alone does "
    "not reopen keys). If a stroke already ran but nothing appeared, focus "
    "then drag a new path on the document/canvas (not chrome). Do not call "
    "vm_key until after that action."
)

_CLICK_GATE_REFUSAL = (
    "HOST — vm_click is paused: too many clicks without a stroke or typed "
    "text. Focus the window (wmctrl -a), then one real vm_drag or vm_type on "
    "the task surface. Do not call vm_click until after that action."
)

_SHELL_GATE_REFUSAL = (
    "HOST — vm_terminal_exec is paused on this desktop task: too many shells "
    "without typed text or a real stroke. Focus with wmctrl -a if needed, "
    "then vm_type or one real vm_drag. Do not grep sources, drive the GUI "
    "from the shell, or dive packages until after that action."
)

_HOP_GATE_REFUSAL = (
    "HOST — desktop app launch (setsid) is blocked: you already hopped apps "
    "for this task. Focus one open window (wmctrl -a), finish with menus / "
    "vm_key / vm_drag / vm_click, then ONE vm_look. Do not install or "
    "setsid-launch another desktop app of the same kind."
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
            # After a real stroke, one verifying look is allowed through.
            if slot.get("spin_vision_verify_pending"):
                return None, False
            return _GATE_REFUSAL, False
    return None, False


def refuse_latched_key(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Soft-gate further ``vm_key`` after a keyboard flood without progress."""
    if tool_name != "vm_key":
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("spin_key_gated"):
            return None, False
        return _KEY_GATE_REFUSAL, False


def refuse_latched_click(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Soft-gate further ``vm_click`` after a click flood without progress."""
    if tool_name != "vm_click":
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("spin_click_gated"):
            return None, False
        return _CLICK_GATE_REFUSAL, False


def refuse_latched_shell(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Soft-gate shells after the last shell-spin steer.

    Pointer-synthesis is always refused under the gate. Once the desk GUI is
    active, ordinary shells (greps, package dives) are refused too. Pure
    ``wmctrl -a`` focus stays allowed. GUI-app discovery (which / apt search /
    find / path greps) is refused as soon as the desk GUI is active — not
    only after the soft-gate streak.
    """
    if tool_name != "vm_terminal_exec":
        return None, False
    from autonomous.services.agent.steers import (
        _command_invokes_pointer_synth,
        command_is_window_focus_only,
        command_is_window_list_only,
        gui_app_discovery_refusal,
    )

    command = str((args or {}).get("command") or "")
    if command_is_window_focus_only(command) or command_is_window_list_only(
        command
    ):
        return None, False
    with _lock:
        slot = _latches.get(bot) or {}
        desk = bool(slot.get("desk_gui_active"))
        discovery = gui_app_discovery_refusal(command, desk_gui_active=desk)
        if discovery:
            return discovery, False
        if not slot.get("spin_shell_gated"):
            return None, False
        if desk or _command_invokes_pointer_synth(command):
            return _SHELL_GATE_REFUSAL, False
    return None, False


def refuse_latched_hop(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Hard-refuse a 3rd ``setsid`` desktop launch after the anti-hop steer."""
    if tool_name != "vm_terminal_exec":
        return None, False
    from autonomous.services.agent.steers import command_has_setsid_launch

    command = str((args or {}).get("command") or "")
    if not command_has_setsid_launch(command):
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot:
            return None, False
        # Gate after the 2nd launch (steer). Count alone covers a restored latch
        # where the flag was set before this code existed.
        gated = bool(slot.get("spin_hop_gated"))
        launches = int(slot.get("gui_launch_count") or 0)
        if not gated and launches < 2:
            return None, False
        return _HOP_GATE_REFUSAL, False


def refuse_latched_tool(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Refuse vision / key / click / shell / hop tools when gated."""
    refusal, stop = refuse_latched_vision(bot, tool_name)
    if refusal:
        return refusal, stop
    refusal, stop = refuse_latched_key(bot, tool_name)
    if refusal:
        return refusal, stop
    refusal, stop = refuse_latched_click(bot, tool_name)
    if refusal:
        return refusal, stop
    refusal, stop = refuse_latched_shell(bot, tool_name, args)
    if refusal:
        return refusal, stop
    return refuse_latched_hop(bot, tool_name, args)


def note_vision_gate(
    bot: str,
    gated: bool,
    *,
    verify_pending: bool | None = None,
) -> None:
    """Pause or reopen look/ground after the last spin steer / real progress."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_vision_gated"] = True
        else:
            slot.pop("spin_vision_gated", None)
        if verify_pending is not None:
            if verify_pending:
                slot["spin_vision_verify_pending"] = True
            else:
                slot.pop("spin_vision_verify_pending", None)


def note_key_gate(bot: str, gated: bool) -> None:
    """Pause or reopen vm_key after the last key-spin steer / real progress."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_key_gated"] = True
        else:
            slot.pop("spin_key_gated", None)


def note_click_gate(bot: str, gated: bool) -> None:
    """Pause or reopen vm_click after the last click-spin steer / real progress."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_click_gated"] = True
        else:
            slot.pop("spin_click_gated", None)


def note_shell_gate(
    bot: str,
    gated: bool,
    *,
    desk_gui_active: bool | None = None,
) -> None:
    """Pause or reopen shells after the last shell-spin steer."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_shell_gated"] = True
        else:
            slot.pop("spin_shell_gated", None)
        if desk_gui_active is not None:
            if desk_gui_active:
                slot["desk_gui_active"] = True
            else:
                slot.pop("desk_gui_active", None)


def note_hop_gate(bot: str, gated: bool, *, launches: int | None = None) -> None:
    """Latch anti-hop so a GUARD resume cannot setsid-launch a third app."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if launches is not None:
            slot["gui_launch_count"] = int(launches)
        if gated:
            slot["spin_hop_gated"] = True
        else:
            slot.pop("spin_hop_gated", None)
            if launches is None:
                slot.pop("gui_launch_count", None)
