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
    # Chat screenshot awaiting paste into an assistant bubble (show_in_chat).
    "chat_shot_pending",
    "chat_shot_verify_used",
    "chat_shot_post_tools",
    "chat_shot_verify_needed",
    "desk_surface_incomplete",
    "spin_stroke_gated",
    # After a real stroke: look before the next show_in_chat screenshot.
    "spin_shot_needs_look",
    # After ground→click on a mode/tool control: drag waits for verifying look.
    "spin_click_verify_pending",
    "click_verify_expect",
    "click_verify_misses",
    "pending_control_click",
    "ground_reject_family",
    "ground_reject_count",
    # Splash / no-document / modal New-or-OK dialog: keys+clicks stay free.
    "desk_setup_open",
)

_VISION_TOOLS = frozenset({"vm_look", "vm_ground"})
# After the ceiling, a follow-up may still call look. A few refusals are
# enough for the model to answer; more than that aborts without another
# finish-after-abort run.
_BLOCK_ABORT_AT = 3
def _paused_until_progress(subject: str, next_step: str) -> str:
    """One HOST shape for soft-gates: paused until real progress + next step."""
    return f"HOST — {subject}: paused until real progress. {next_step}"


# After the last look-spin steer, further looks are refused until a real
# progress tool runs — otherwise Escape/look loops burn the tool budget.
_GATE_REFUSAL_NEXT = (
    "Use this app's menus or keyboard (vm_key / vm_type), or one real "
    "vm_drag on the task surface (a tiny or repeated drag does not count). "
    "Do not call vm_look or vm_ground until after that action "
    "(one verifying look is allowed right after a real stroke)."
)
# Hop clause only when the anti-hop budget still allows a 2nd setsid.
_GATE_REFUSAL_HOP_CLAUSE = (
    " Only if a verifying look already showed this UI cannot finish, switch "
    "once to another packaged app of the same kind."
)
_GATE_REFUSAL = _paused_until_progress(
    "vm_look and vm_ground", _GATE_REFUSAL_NEXT
)

_KEY_GATE_REFUSAL = _paused_until_progress(
    "vm_key",
    "Focus the window (wmctrl -a), then one real vm_drag or vm_type on the "
    "task surface (a toolbar click or micro-drag alone does not reopen keys). "
    "If a stroke already ran but nothing appeared, focus then drag a new path "
    "on the document/canvas (not chrome).",
)

_CLICK_GATE_REFUSAL = _paused_until_progress(
    "vm_click",
    "Focus the window (wmctrl -a), then one real vm_drag or vm_type on the "
    "task surface.",
)

_STROKE_GATE_REFUSAL = _paused_until_progress(
    "vm_drag",
    "The last screen check did not match the user's request. Change "
    "tool/attributes with menus or keyboard (vm_key / vm_type) first — "
    "another stroke with the same pointer setup will not help. Then ONE "
    "real vm_drag on the document surface.",
)

_CLICK_VERIFY_GATE_REFUSAL = _paused_until_progress(
    "vm_drag",
    "A grounded control click still needs ONE vm_look confirming the "
    "selected mode/tool took effect before stroking. If chrome still shows "
    "the wrong tool, use menus or vm_key chords — do not re-ground the same "
    "icon strip.",
)

_SHELL_GATE_REFUSAL = _paused_until_progress(
    "pointer-injection shells (xdotool / xte / wmctrl gestures)",
    "Focus with wmctrl -a if needed, then vm_type or one real vm_drag. "
    "Ordinary shells (apt, which, command -v, grep, echo) stay allowed.",
)

_HOP_GATE_REFUSAL = _paused_until_progress(
    "desktop app launch (setsid)",
    "You already hopped apps for this task. Focus one open window "
    "(wmctrl -a), finish with menus / vm_key / vm_drag / vm_click, then ONE "
    "vm_look. Do not install or setsid-launch another desktop app of the "
    "same kind.",
)

# After show_in_chat screenshot: model must paste markdown before more GUI work.
# One verifying vm_look is allowed; stacking chat captures burns the tool budget.
_CHAT_SHOT_TOOLS = frozenset(
    {
        "vm_click",
        "vm_drag",
        "vm_key",
        "vm_hotkey",
        "vm_ground",
        "vm_screenshot",
        "vm_look",
        "vm_clipboard_paste",
    }
)
# Tools after the capture before look soft-gate (one look still free).
# Pointer (drag/key/click) stays allowed for one corrective stroke — only
# stacked chat screenshots and extra looks are refused while undelivered.
_CHAT_SHOT_POST_SOFT_AT = 4

_CHAT_SHOT_REFUSAL = (
    "HOST — a chat screenshot is waiting: paste its image markdown into your "
    "assistant reply now (same markdown the tool returned). Do not take another "
    "chat screenshot or keep reading the screen until the user sees that capture. "
    "If the canvas is wrong, paste what you have (or fix once with drag/key, then "
    "ONE replacement screenshot)."
)

# Pointer tools allowed for a corrective stroke while a chat shot is pending.
_CHAT_SHOT_POINTER_OK = frozenset(
    {"vm_drag", "vm_key", "vm_type", "vm_hotkey", "vm_click", "vm_clipboard_paste"}
)

_CHAT_SHOT_SCREENSHOT_REFUSAL = (
    "HOST — you already captured a chat screenshot that was never pasted into "
    "your assistant reply. Paste that markdown now. Do not call vm_screenshot "
    "again until the user has seen the pending capture (or use show_in_chat=false "
    "for a silent tool-chain shot)."
)

_CHAT_SHOT_LOOK_FIRST_REFUSAL = (
    "HOST — after a real stroke, call ONE vm_look to verify the document "
    "surface before a chat screenshot. Silent show_in_chat=false shots are "
    "fine for tool-chain checks."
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


# Flags that must disappear from the latch when absent on the live run
# (otherwise a cleared verify-needed would stick and block replacement shots).
_SPIN_CLEAR_WHEN_ABSENT = frozenset(
    {
        "chat_shot_pending",
        "chat_shot_verify_used",
        "chat_shot_post_tools",
        "chat_shot_verify_needed",
        "desk_surface_incomplete",
        "spin_stroke_gated",
        "spin_shot_needs_look",
        "spin_click_verify_pending",
        "click_verify_expect",
        "click_verify_misses",
        "pending_control_click",
        "ground_reject_family",
        "ground_reject_count",
    }
)


def remember_spin_latch(bot: str, state: dict[str, Any]) -> None:
    """Copy spin counters off the live run so the next follow-up can restore them."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        for key in _SPIN_KEYS:
            if key in state:
                slot[key] = state.get(key)
            elif key in _SPIN_CLEAR_WHEN_ABSENT:
                slot.pop(key, None)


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


def chat_shot_deliver_already_kicked(bot: str) -> bool:
    with _lock:
        return bool((_latches.get(bot) or {}).get("chat_shot_deliver_kicked"))


def note_chat_shot_deliver_kicked(bot: str) -> None:
    with _lock:
        _latches.setdefault(bot, {})["chat_shot_deliver_kicked"] = True


def desk_incomplete_already_kicked(bot: str) -> bool:
    """True after the per-task incomplete settle-kick budget is spent.

    Allow two kicks: the first fix attempt often undoes or switches tools and
    settles again with a blank canvas; a second kick prevents idle-with-ask.
    """
    with _lock:
        return int((_latches.get(bot) or {}).get("desk_incomplete_kicks") or 0) >= 2


def note_desk_incomplete_kicked(bot: str) -> None:
    with _lock:
        slot = _latches.setdefault(bot, {})
        slot["desk_incomplete_kicks"] = int(slot.get("desk_incomplete_kicks") or 0) + 1
        slot["desk_incomplete_kicked"] = True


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
            # Colour/shape fix and stroke-gated escapes need eyes — do not
            # force blind FG/BG thrash while the surface is still incomplete.
            if (
                slot.get("desk_surface_incomplete")
                or slot.get("chat_shot_verify_needed")
                or slot.get("spin_stroke_gated")
            ):
                return None, False
            # Offer a packaged-app hop only while the setsid budget allows it.
            launches = int(slot.get("gui_launch_count") or 0)
            if launches < 2:
                return (
                    _paused_until_progress(
                        "vm_look and vm_ground",
                        _GATE_REFUSAL_NEXT + _GATE_REFUSAL_HOP_CLAUSE,
                    ),
                    False,
                )
            return _GATE_REFUSAL, False
    return None, False


def latch_desk_gui_active(bot: str) -> bool:
    """True when this task already drove the desk GUI or launched a setsid app."""
    with _lock:
        slot = _latches.get(bot) or {}
        if slot.get("desk_gui_active"):
            return True
        return int(slot.get("gui_launch_count") or 0) > 0


def refuse_latched_key(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Soft-gate further ``vm_key`` after a keyboard flood without progress.

    While ``spin_stroke_gated``, menus/keyboard are the documented escape
    hatch — never dead-lock keys under that gate. Same for ``desk_setup_open``
    (splash / New dialog): keys must confirm the dialog, not wait for a drag.
    """
    if tool_name != "vm_key":
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("spin_key_gated"):
            return None, False
        if (
            slot.get("spin_stroke_gated")
            or slot.get("spin_click_verify_pending")
            or slot.get("desk_setup_open")
        ):
            return None, False
        return _KEY_GATE_REFUSAL, False


def refuse_latched_click(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Soft-gate further ``vm_click`` after a click flood without progress.

    While stroke/click-verify gates ask for menus, allow clicks so Alt+F /
    menu items remain reachable (otherwise key+click+drag all pause).
    ``desk_setup_open`` likewise keeps OK/Cancel clicks free.
    """
    if tool_name != "vm_click":
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("spin_click_gated"):
            return None, False
        if (
            slot.get("spin_stroke_gated")
            or slot.get("spin_click_verify_pending")
            or slot.get("desk_setup_open")
        ):
            return None, False
        return _CLICK_GATE_REFUSAL, False


def refuse_latched_shell(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Soft-gate pointer-synthesis shells after the last shell-spin steer.

    Only xdotool / xte / non-benign wmctrl are refused under the gate.
    Ordinary shells (apt, which, command -v, grep, echo) stay allowed even
    when the desk GUI is active. Focus and maximize ``wmctrl`` stay
    allowed (legacy fullscreen ``-b`` still benign; catalogue says maximize).
    """
    if tool_name != "vm_terminal_exec":
        return None, False
    from autonomous.services.agent.steers import (
        _command_invokes_pointer_synth,
        command_is_window_focus_only,
    )

    command = str((args or {}).get("command") or "")
    if command_is_window_focus_only(command):
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("spin_shell_gated"):
            return None, False
        if _command_invokes_pointer_synth(command):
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


def refuse_latched_chat_shot(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Soft-gate while a chat screenshot is undelivered or still unverified.

    - Further ``vm_screenshot`` show_in_chat is refused until paste, and again
      until a verifying look after a delivered shot (anti stack-of-wrong).
    - While undelivered: one verifying ``vm_look``; later looks soft-gate.
      Pointer tools (drag/key/click/type) stay allowed for a corrective stroke.
    """
    if tool_name not in _CHAT_SHOT_TOOLS:
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot:
            return None, False
        pending = bool(slot.get("chat_shot_pending"))
        need_verify = bool(slot.get("chat_shot_verify_needed"))
        needs_look = bool(slot.get("spin_shot_needs_look"))
        if tool_name == "vm_screenshot":
            show = True
            if isinstance(args, dict) and "show_in_chat" in args:
                show = args.get("show_in_chat") is not False
            if show and needs_look and not pending:
                # Stroke landed — verify surface before showing the user.
                return _CHAT_SHOT_LOOK_FIRST_REFUSAL, False
            if not pending and not need_verify:
                return None, False
            if show:
                return _CHAT_SHOT_SCREENSHOT_REFUSAL, False
            return None, False
        if not pending and not need_verify and not needs_look:
            return None, False
        # verify-needed / look-before-shot alone only block chat screenshots.
        if not pending:
            return None, False
        # Corrective pointer/type always allowed while paste is still owed.
        if tool_name in _CHAT_SHOT_POINTER_OK:
            return None, False
        if tool_name == "vm_look":
            if not slot.get("chat_shot_verify_used"):
                slot["chat_shot_verify_used"] = True
                return None, False
            return _CHAT_SHOT_REFUSAL, False
        post = int(slot.get("chat_shot_post_tools") or 0)
        if post < _CHAT_SHOT_POST_SOFT_AT:
            return None, False
        return _CHAT_SHOT_REFUSAL, False


def refuse_latched_tool(
    bot: str, tool_name: str, args: dict[str, Any] | None = None
) -> tuple[str | None, bool]:
    """Refuse vision / key / click / shell / hop / undelivered-shot tools when gated."""
    refusal, stop = refuse_latched_chat_shot(bot, tool_name, args)
    if refusal:
        return refusal, stop
    refusal, stop = refuse_latched_stroke(bot, tool_name)
    if refusal:
        return refusal, stop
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


def note_chat_shot_pending(bot: str, pending: bool = True) -> None:
    """Mark or clear an undelivered show_in_chat screenshot for this task."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if pending:
            slot["chat_shot_pending"] = True
            slot["chat_shot_verify_used"] = False
            slot["chat_shot_post_tools"] = 0
        else:
            slot.pop("chat_shot_pending", None)
            slot.pop("chat_shot_verify_used", None)
            slot.pop("chat_shot_post_tools", None)


def note_chat_shot_verify_needed(bot: str, needed: bool = True) -> None:
    """After a chat shot is in the bubble, require a verifying look before another."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if needed:
            slot["chat_shot_verify_needed"] = True
        else:
            slot.pop("chat_shot_verify_needed", None)


def note_stroke_gate(bot: str, gated: bool) -> None:
    """Pause vm_drag after a goal-mismatch look until a keyboard/menu chord."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_stroke_gated"] = True
        else:
            slot.pop("spin_stroke_gated", None)


def note_shot_needs_look(bot: str, needed: bool = True) -> None:
    """After a real stroke, require vm_look before the next chat screenshot."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if needed:
            slot["spin_shot_needs_look"] = True
        else:
            slot.pop("spin_shot_needs_look", None)


def note_click_verify_gate(bot: str, gated: bool) -> None:
    """Pause vm_drag after a control click until a verifying look (or menus)."""
    with _lock:
        slot = _latches.setdefault(bot, {})
        if gated:
            slot["spin_click_verify_pending"] = True
        else:
            slot.pop("spin_click_verify_pending", None)


def refuse_latched_stroke(bot: str, tool_name: str) -> tuple[str | None, bool]:
    """Soft-gate vm_drag after mismatch or pending post-click verify.

    Never arms while a chat screenshot is still undelivered — paste first.
    """
    if tool_name != "vm_drag":
        return None, False
    with _lock:
        slot = _latches.get(bot)
        if not slot:
            return None, False
        # Undelivered chat shot owns the turn; do not pile stroke-gate on top.
        if slot.get("chat_shot_pending"):
            return None, False
        if slot.get("spin_click_verify_pending"):
            return _CLICK_VERIFY_GATE_REFUSAL, False
        if not slot.get("spin_stroke_gated"):
            return None, False
        return _STROKE_GATE_REFUSAL, False


def bump_chat_shot_post_tools(bot: str, tool_name: str) -> None:
    """Count desk tools after an undelivered chat screenshot (for soft-gate)."""
    if tool_name not in _CHAT_SHOT_TOOLS or tool_name == "vm_screenshot":
        return
    with _lock:
        slot = _latches.get(bot)
        if not slot or not slot.get("chat_shot_pending"):
            return
        slot["chat_shot_post_tools"] = int(slot.get("chat_shot_post_tools") or 0) + 1


def clear_chat_shot_pending(bot: str) -> None:
    note_chat_shot_pending(bot, False)
