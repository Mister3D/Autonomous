from __future__ import annotations

import logging
import math
import re
import shlex
from pathlib import Path
from typing import Any

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services import settings as settings_svc
from autonomous.services.agent.slot import run_in_progress
from autonomous.services.pi_rpc import MANAGER

log = logging.getLogger("autonomous.agent")

# Approach switch — a steer, not a system-prompt paragraph: it is sent only
# when the host sees one method fail again. The frozen system prompt keeps a
# single line of principle (``pi_rpc._CORE_SYSTEM_HINT``).
_APPROACH_SWITCH_STEER = (
    "APPROACH — {what} failed {n} times in a row. Stop repeating it.\n"
    "Switch to a less conventional but still legitimate method: another tool, "
    "another entry point, another order of steps. In one sentence, tell the "
    "user what failed and what you try next. Do not ask permission to switch. "
    "If this dead-end may recur, notebook_remember a short note so you do not "
    "repeat the same loop later."
)

_APPROACH_LAST_STEER = (
    "APPROACH — {what} has now failed {n} times in a row.\n"
    "Make ONE inventive attempt that still obeys every rule: no host shell, no "
    "leaked secret, no invented URL, no tooling installed to get around a "
    "website, no reload loop (installing ordinary software in your own VM is "
    "fine). If that fails too, stop and report exactly what you tried and "
    "what you saw. notebook_remember the failed approach when it would save "
    "you from looping the same way again."
)

_APPROACH_SWITCH_AT = 2

_APPROACH_LAST_AT = 4

# Vision/read loops that "succeed" forever without progressing the task.
_SPIN_TOOLS = frozenset({"vm_look", "vm_ground"})
# Typing / paste always count as GUI progress (clear look / key / hop gates).
# ``vm_drag`` is conditional — see ``_gui_pointer_progress`` (min travel +
# new fingerprint). Shell / click / screenshot / bare ``vm_key`` must NOT
# reset look/key: models interleave Escape or toolbar clicks and never trip
# the spin, or wash a soft-gate with a 1–2 px drag then re-spin.
_SPIN_PROGRESS_ALWAYS = frozenset(
    {
        "vm_type",
        "vm_hotkey",
        "vm_clipboard_paste",
    }
)
# Historical alias: callers/tests that mean "type or a real drag".
_SPIN_PROGRESS_TOOLS = _SPIN_PROGRESS_ALWAYS | {"vm_drag"}
# A click or named key clears a shell-pointer streak only (not look/key gates).
# Real drag progress also clears it; micro/duplicate drags do not.
_SHELL_SPIN_PROGRESS_CLICK_KEY = frozenset({"vm_click", "vm_key"})
# Steer early: GUI palette hunts burn the MCT tool budget before a late
# app switch. Soft-gate further looks at LAST. Abort stays at 40.
_SPIN_SWITCH_AT = 4
_SPIN_LAST_AT = 6
# Shared ceiling for this run (typing does not clear it): vm_look/vm_ground
# plus pointer-synthesis shells. Alternating the two cannot stay under a
# separate cap forever. Ordinary vm_terminal_exec batches are not included,
# so a long echo sequence never aborts.
_SPIN_ABORT_AT = 40
# Desk is 1920×1200; a real stroke/slider travels tens of pixels. Sub-threshold
# and near-duplicate drags used to clear soft-gates without advancing the task.
_DRAG_PROGRESS_MIN_PX = 48.0
_DRAG_PROGRESS_EPS_PX = 24.0

_APPROACH_SPIN_STEER = (
    "APPROACH — screen reading ({what}) ran {n} times without finishing the task.\n"
    "Stop another vm_look or vm_ground. "
    "Prefer this app's menus or keyboard chords (vm_key Ctrl+… / Alt+…, or "
    "vm_type), or one vm_drag / vm_click on a control you already located. "
    "Do not launch another desktop app yet — finish or verify on the current one. "
    "Then take ONE screenshot and continue the task (do not stop early). "
    "In one sentence, tell the user what you change. Do not ask permission."
)

# Look LAST: hop clause only when gui_launch_count < 2 (align with hard refuse).
# Shared LAST nudge: write a short avoid:… note then change method (generic).
_NOTEBOOK_AVOID_NUDGE = (
    "If this loop may recur, notebook_remember a short note titled avoid:… "
    "(body ≤240) then change method."
)

_APPROACH_SPIN_LAST_STEER = (
    "APPROACH — screen reading ({what}) has now run {n} times.\n"
    "Do NOT call vm_look or vm_ground again this turn. "
    "One menu/keyboard chord or pointer action on the current app{hop}. "
    "Then take ONE screenshot and continue (do not stop early). "
    "In one sentence say what you change. "
    + _NOTEBOOK_AVOID_NUDGE
)
_APPROACH_SPIN_LAST_HOP_OK = (
    ". Only if a vm_look already showed that UI cannot finish the task, kill "
    "it and switch once to another packaged desktop app of the same kind "
    "(do not hop again)"
)
_APPROACH_SPIN_LAST_HOP_BLOCKED = (
    ". Do not launch or setsid another desktop app — stay on one open window "
    "with menus and keyboard chords only"
)

_APPROACH_KEY_SWITCH_STEER = (
    "APPROACH — {what} failed {n} times in a row. Stop repeating that exact key.\n"
    "Use a different chord (Ctrl+N, Alt+F, …), click the menu with vm_ground → "
    "vm_click, or type with vm_type — stay on the current desktop app. "
    "Do not launch another app of the same kind yet. In one sentence, tell the "
    "user what failed and what you try next."
)

_APPROACH_APP_HOP_STEER = (
    "APPROACH — you already launched more than one desktop app for this task.\n"
    "Stop hopping. Kill overlapping windows of the same kind, focus one app "
    "(wmctrl -a), finish the task there with menus/keyboard chords / vm_drag, "
    "then ONE vm_look to verify before any further launch. Do not install/launch "
    "another app of the same kind this turn. A third setsid launch is refused."
)

# Keyboard flood without a stroke/type/click — same 4 / 6 family as look spin.
# Bare chords (Alt+F loops, Escape thrash) burn the tool budget; soft-gate at LAST.
_APPROACH_KEY_SPIN_STEER = (
    "APPROACH — keyboard chords ({what}) ran {n} times without a pointer stroke "
    "or typed text.\n"
    "Stop flooding vm_key. Focus the window (wmctrl -a), then one vm_drag or "
    "vm_type on the task surface — toolbar clicks alone do not count as progress. "
    "If a stroke already ran but nothing appeared, focus then drag again on the "
    "document/canvas (not chrome). Then take ONE vm_look. Do not launch another app."
)

_APPROACH_KEY_SPIN_LAST_STEER = (
    "APPROACH — keyboard chords ({what}) have now run {n} times without progress.\n"
    "Do NOT call vm_key again this turn. Focus (wmctrl -a) if needed, then "
    "vm_drag or vm_type once (not another toolbar click). Verify with ONE "
    "vm_look. Do not hop apps. "
    + _NOTEBOOK_AVOID_NUDGE
)

# Shell spin reuses the look thresholds. Only pointer-synthesis shells count
# (xdotool / xte / wmctrl except focus). Ordinary apt/which/grep stay free.
_APPROACH_SHELL_SPIN_STEER = (
    "APPROACH — shell use ({what}) ran {n} times without "
    "vm_type or a real vm_drag.\n"
    "Stop driving the GUI from the shell (xdotool / xte / wmctrl gestures). "
    "Focus the window if needed (wmctrl -a), then vm_drag or vm_type on the "
    "task surface. Install/search (apt, which, command -v) stays allowed. "
    "In one sentence, tell the user what you change. Do not ask permission."
)

_APPROACH_SHELL_SPIN_LAST_STEER = (
    "APPROACH — shell use ({what}) has now run {n} times.\n"
    "Do NOT call pointer-injection shells this turn (xdotool / xte / wmctrl "
    "gestures). wmctrl -a focus, apt/which/command -v, and other ordinary "
    "shells stay allowed. Use vm_type or one real vm_drag on the task "
    "surface, then ONE vm_look. In one sentence say what you change. "
    + _NOTEBOOK_AVOID_NUDGE
)

# Tools that mean the agent is driving the desktop GUI (not a pure shell task).
_DESK_GUI_TOOLS = frozenset(
    {
        "vm_look",
        "vm_ground",
        "vm_click",
        "vm_drag",
        "vm_key",
        "vm_type",
        "vm_hotkey",
        "vm_clipboard_paste",
        "vm_screenshot",
    }
)

# Toolbar / chrome click floods without a stroke or typed text — same 4 / 6.
_APPROACH_CLICK_SPIN_STEER = (
    "APPROACH — pointer clicks ({what}) ran {n} times without a stroke or "
    "typed text.\n"
    "Stop clicking chrome/toolbars in a loop. Focus the window (wmctrl -a), "
    "then one vm_drag on the task surface or vm_type — another toolbar click "
    "does not count as progress. Then ONE vm_look. Do not hop apps."
)

_APPROACH_CLICK_SPIN_LAST_STEER = (
    "APPROACH — pointer clicks ({what}) have now run {n} times without "
    "progress.\n"
    "Do NOT call vm_click again this turn. Focus (wmctrl -a) if needed, then "
    "vm_drag or vm_type once. Verify with ONE vm_look. Do not hop apps. "
    + _NOTEBOOK_AVOID_NUDGE
)

# After ground→click on a mode/tool control: confirm UI changed before drag.
_CLICK_VERIFY_STEER = (
    "HOST — you just clicked a grounded control. Before vm_drag, take ONE "
    "vm_look and confirm the UI mode/tool actually changed. If chrome still "
    "shows the wrong tool, use this app's menus or vm_key chords — do not "
    "re-ground the same icon strip."
)

_CLICK_VERIFY_MISS_STEER = (
    "HOST — that verifying look does not show the control you just clicked "
    "took effect.\n"
    "Do not vm_drag yet. Do not re-ground the same icon strip. Use this app's "
    "menus or vm_key chords to set the right tool/attributes, then ONE "
    "vm_look, then stroke."
)

_CLICK_VERIFY_MISS_LAST_STEER = (
    "HOST — two verifying looks still do not show the selected mode.\n"
    "Stop grounding that icon strip. Use menus or vm_key chords only "
    "(Ctrl+… / Alt+…), then ONE vm_look, then ONE vm_drag on the document "
    "surface. Do not hop apps."
)

_GROUND_STRIP_REJECT_STEER = (
    "APPROACH — grounding the same control family failed {n} times "
    "(reject/missing).\n"
    "Do NOT call vm_ground on that icon strip again. Use this app's menus or "
    "vm_key chords (Ctrl+… / Alt+…) to set the tool, then ONE vm_look. "
    "Stay on the current app."
)

# Dialog dismiss / focus fields are not mode selectors — no post-click verify.
_DIALOG_DISMISS_RE = re.compile(
    r"(?i)^(the\s+)?(ok|cancel|yes|no|close|dismiss|apply|don'?t\s+save|"
    r"save|open)(\s+button)?[.!]?\s*$"
)
_FOCUS_FIELD_RE = re.compile(
    r"(?i)\b("
    r"name\s*box|address\s*bar|search\s*box|text\s*field|input\s*box|"
    r"formula\s*bar|url\s*bar|password|username|entry\s*field"
    r")\b"
)
# Tokens that mark a strip / tool-family for reject streak (generic chrome).
_GROUND_STRIP_FAMILY_RE = re.compile(
    r"(?i)\b("
    r"toolbar|palette|tool|icon|swatch|brush|pencil|eraser|shape|"
    r"ellipse|circle|rectangle|polygon|fill|colour|color|ribbon|"
    r"foreground|background"
    r")\b"
)
_CLICK_VERIFY_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "to",
        "on",
        "in",
        "of",
        "for",
        "and",
        "or",
        "with",
        "from",
        "that",
        "this",
        "left",
        "right",
        "top",
        "bottom",
        "button",
        "click",
        "find",
        "locate",
        "select",
        "use",
        "please",
        "icon",
        "tool",
        "toolbar",
        "palette",
        "menu",
        "item",
        "control",
        "window",
        "app",
        "desktop",
    }
)

# A "failure" of these is a human decision or a marker, not a method to change.
_APPROACH_EXEMPT_TOOLS = frozenset(
    {
        "batch_sequential",
        "react",
        "report_user_secret",
        "vm_request_desk",
        "ask_approval",
        "ask_clarify",
        "request_vault_access",
        "request_credentials",
        "request_login",
        "request_secret",
        "bot_delete",
        "memory_propose",
    }
)

# First-chat setup: weak models invent prefs and re-call memory_propose forever
# because the auto-save reply said "continue". Count consecutive proposes with
# no ask_clarify between them; steer, then abort the run.
_ONBOARDING_MEM_STEER_AT = 2
_ONBOARDING_MEM_LAST_AT = 4
_ONBOARDING_MEM_ABORT_AT = 8

_ONBOARDING_MEM_STEER = (
    "ONBOARDING — memory_propose ran {n} times without ask_clarify.\n"
    "Do NOT invent preference values. Do NOT call memory_propose again until "
    "the user has answered an ask_clarify card.\n"
    "Next: if the TOUR is not in the chat yet, write the full translated TOUR "
    "as assistant text (no tools). Otherwise call ask_clarify once for the "
    "next unanswered question (name → autonomy → notifications → done)."
)

_ONBOARDING_MEM_LAST_STEER = (
    "ONBOARDING — stop the memory_propose loop now ({n} calls).\n"
    "Forbidden: another memory_propose this turn. Required: ask_clarify for "
    "the next unanswered preference question, or write the TOUR as text if missing."
)


def _first_chat_onboarding_active() -> bool:
    try:
        return bool(
            settings_svc.get("first_chat_onboarding", default=False)
        )
    except Exception:
        return False


def _onboarding_memory_steer(
    state: dict[str, Any],
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    is_error: bool,
) -> str | None:
    """Break invent-and-resave loops during first-chat onboarding."""
    if tool_name == "ask_clarify":
        state["onboarding_mem_streak"] = 0
        state.pop("onboarding_mem_keys", None)
        sent = state.setdefault("approach_sent", {})
        sent.pop("onboarding:mem", None)
        return None
    if tool_name != "memory_propose" or is_error:
        return None
    if not _first_chat_onboarding_active():
        return None
    key = str((args or {}).get("key") or "").strip().lower()
    keys: list[str] = state.setdefault("onboarding_mem_keys", [])
    if key:
        keys.append(key)
        if len(keys) > 24:
            del keys[:-24]
    streak = int(state.get("onboarding_mem_streak") or 0) + 1
    state["onboarding_mem_streak"] = streak
    if state.get("approach_steered_turn"):
        return None
    sent = state.setdefault("approach_sent", {})
    last_sent = int(sent.get("onboarding:mem", 0) or 0)
    if streak >= _ONBOARDING_MEM_LAST_AT and last_sent < 2:
        sent["onboarding:mem"] = 2
        state["approach_steered_turn"] = True
        return _ONBOARDING_MEM_LAST_STEER.format(n=streak)
    if streak >= _ONBOARDING_MEM_STEER_AT and last_sent < 1:
        sent["onboarding:mem"] = 1
        state["approach_steered_turn"] = True
        return _ONBOARDING_MEM_STEER.format(n=streak)
    return None


def onboarding_memory_should_abort(state: dict[str, Any]) -> bool:
    """True when setup memory_propose invent-loop exceeds the hard ceiling."""
    return (
        int(state.get("onboarding_mem_streak") or 0) >= _ONBOARDING_MEM_ABORT_AT
    )


# Invocations only — ``echo xdotool`` and ``apt-get install xdotool`` do not count.
_POINTER_BINS = frozenset({"xdotool", "wmctrl", "xte"})
_POINTER_NAME_RE = re.compile(r"\b(?:xdotool|wmctrl|xte)\b", re.IGNORECASE)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhd]?$", re.IGNORECASE)
_SHELL_WRAPPERS = frozenset({"sudo", "env", "nice", "nohup", "time"})
_SHELLS = frozenset({"sh", "bash", "dash", "zsh"})
_TIMEOUT_VALUE_FLAGS = frozenset({"-k", "-s", "--signal", "--kill-after"})
_SUBST_RE = re.compile(r"\$\((.*?)\)|`([^`]*)`", re.DOTALL)
_FALLBACK_POINTER_RE = re.compile(
    r"(?:^|[;&|(`\n]|&&|\|\|)\s*"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    r"(?:(?:sudo|env|nice|nohup|time|timeout|command|eval)\s+)*"
    r"(?:[\w./+\-]*[/])?"
    r"(xdotool|wmctrl|xte)\b",
    re.IGNORECASE,
)
_SHELL_SPIN_WHAT_POINTER = "xdotool/wmctrl/xte"


def _bin_name(token: str) -> str:
    return token.rsplit("/", 1)[-1].lower()


def _single_quote_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "'":
            i += 1
            continue
        j = text.find("'", i + 1)
        if j < 0:
            spans.append((i, n))
            break
        spans.append((i, j + 1))
        i = j + 1
    return spans


def _index_in_spans(index: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= index < end for start, end in spans)


def _strip_unquoted_comment(segment: str) -> str:
    quote: str | None = None
    out: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        char = segment[i]
        if quote:
            out.append(char)
            if char == quote and not (
                quote == '"' and i > 0 and segment[i - 1] == "\\"
            ):
                quote = None
            i += 1
            continue
        if char in {"'", '"'}:
            quote = char
            out.append(char)
            i += 1
            continue
        if char == "#":
            break
        out.append(char)
        i += 1
    return "".join(out).strip()


def _split_shell_segments(command: str) -> list[str]:
    """Split on unquoted ``&&``, ``||``, ``;``, ``|``, ``&``, and newlines."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(command)
    while i < n:
        char = command[i]
        if quote:
            buf.append(char)
            if char == quote and not (
                quote == '"' and i > 0 and command[i - 1] == "\\"
            ):
                quote = None
            i += 1
            continue
        if char in {"'", '"'}:
            quote = char
            buf.append(char)
            i += 1
            continue
        if char in {"\n", ";"}:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        if char == "|" and i + 1 < n and command[i + 1] == "|":
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        if char == "&" and i + 1 < n and command[i + 1] == "&":
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        if char == "&" and i > 0 and command[i - 1] == ">":
            buf.append(char)
            i += 1
            continue
        if char in {"|", "&"}:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(char)
        i += 1
    parts.append("".join(buf))
    return [part.strip() for part in parts if part.strip()]


def _consume_timeout(tokens: list[str], index: int) -> int:
    n = len(tokens)
    while index < n and tokens[index].startswith("-"):
        flag = tokens[index]
        index += 1
        if flag in _TIMEOUT_VALUE_FLAGS and index < n:
            index += 1
    if index < n and _DURATION_RE.match(tokens[index]):
        index += 1
    return index


def _shell_args_invoke(args: list[str], depth: int) -> bool:
    index = 0
    n = len(args)
    while index < n:
        arg = args[index]
        if arg == "--":
            index += 1
            continue
        if arg == "-c":
            script = args[index + 1] if index + 1 < n else ""
            return _command_invokes_pointer_synth(script, depth + 1)
        if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
            script = args[index + 1] if index + 1 < n else ""
            return _command_invokes_pointer_synth(script, depth + 1)
        if arg.startswith("-"):
            index += 1
            continue
        return _bin_name(arg) in _POINTER_BINS
    return False


def _substitutions_invoke(segment: str, depth: int) -> bool:
    spans = _single_quote_spans(segment)
    for match in _SUBST_RE.finditer(segment):
        if _index_in_spans(match.start(), spans):
            continue
        inner = match.group(1) if match.group(1) is not None else match.group(2) or ""
        if _command_invokes_pointer_synth(inner, depth + 1):
            return True
    return False


def _tokens_invoke_pointer(tokens: list[str], depth: int) -> bool:
    index = 0
    n = len(tokens)
    while index < n:
        token = tokens[index]
        if _ENV_ASSIGN_RE.match(token):
            index += 1
            continue
        base = _bin_name(token)
        if base == "command":
            index += 1
            query = False
            while index < n and tokens[index].startswith("-"):
                if tokens[index] in ("-v", "-V"):
                    query = True
                index += 1
            if query:
                return False
            continue
        if base == "eval":
            index += 1
            if index < n and _command_invokes_pointer_synth(tokens[index], depth + 1):
                return True
            continue
        if base == "timeout":
            index = _consume_timeout(tokens, index + 1)
            continue
        if base in _SHELL_WRAPPERS:
            index += 1
            while index < n and (
                tokens[index].startswith("-") or _ENV_ASSIGN_RE.match(tokens[index])
            ):
                flag = tokens[index]
                index += 1
                if (
                    flag in ("-u", "-g", "-p")
                    and index < n
                    and not tokens[index].startswith("-")
                ):
                    index += 1
                elif base == "nice" and flag == "-n" and index < n:
                    index += 1
            continue
        if base in _SHELLS:
            return _shell_args_invoke(tokens[index + 1 :], depth)
        if base == "wmctrl":
            # Focus / maximize (legacy fullscreen) are window chrome, not pointer synth.
            return not _wmctrl_is_benign_window_op(tokens[index + 1 :])
        return base in _POINTER_BINS
    return False


# Short options that only change how `wmctrl -a` names the window.
_WMCTRL_ACTIVATE_MODIFIERS = frozenset({"i", "x", "F", "v"})
# EWMH states used to fill the desk after launch (tool-text GUI procedure).
_WMCTRL_FILL_STATES = frozenset({"fullscreen", "maximized_vert", "maximized_horz"})
_WMCTRL_STATE_ACTIONS = frozenset({"add", "remove", "toggle"})


def _wmctrl_fill_states_only(props: str) -> bool:
    """True when ``-b`` props are only maximize (or legacy fullscreen) states."""
    parts = [p.strip().lower() for p in str(props or "").split(",") if p.strip()]
    if len(parts) < 2:
        return False
    action, *states = parts
    if action not in _WMCTRL_STATE_ACTIONS or not states:
        return False
    return all(state in _WMCTRL_FILL_STATES for state in states)


def _wmctrl_is_benign_window_op(args: list[str]) -> bool:
    """True when wmctrl only focuses or maximizes the window.

    Catalogue says maximize (``maximized_vert,maximized_horz``), not F11.
    Legacy ``fullscreen`` ``-b`` stays benign. Pointer-like geometry (``-e``),
    close, list, and other ``-b`` states still count as synthesis.
    """
    saw_op = False
    index = 0
    n = len(args)
    while index < n:
        token = args[index]
        if token == "--":
            return saw_op
        if token.startswith("--"):
            return False
        if not (token.startswith("-") and len(token) > 1):
            # Bare operands belong to -a / -r (consumed below).
            return False
        flags = token[1:]
        # Maximize (or legacy fullscreen): wmctrl [-i] -r <name> -b add|…,maximized_*
        if flags == "r" or flags == "ir" or flags == "ri":
            index += 1
            if index >= n or args[index].startswith("-"):
                return False
            index += 1
            if index >= n or args[index] != "-b":
                return False
            index += 1
            if index >= n or not _wmctrl_fill_states_only(args[index]):
                return False
            saw_op = True
            index += 1
            continue
        # Activate: wmctrl [-i|-x|-F|-v…] -a <name>  (flags may be combined)
        if "a" in flags:
            for flag in flags:
                if flag == "a":
                    continue
                if flag not in _WMCTRL_ACTIVATE_MODIFIERS:
                    return False
            saw_op = True
            index += 1
            if index < n and not args[index].startswith("-"):
                index += 1
            continue
        # Standalone modifiers before a later -a / -r (e.g. -i then -a).
        if all(flag in _WMCTRL_ACTIVATE_MODIFIERS for flag in flags):
            index += 1
            continue
        return False
    return saw_op


def _segment_invokes_pointer(segment: str, depth: int) -> bool:
    segment = _strip_unquoted_comment(segment)
    if not segment or not _POINTER_NAME_RE.search(segment):
        return False
    if _substitutions_invoke(segment, depth):
        return True
    try:
        tokens = shlex.split(segment, posix=True)
    except ValueError:
        return _FALLBACK_POINTER_RE.search(segment) is not None
    return _tokens_invoke_pointer(tokens, depth)


def _command_invokes_pointer_synth(command: str, depth: int = 0) -> bool:
    """True when a shell string runs xdotool, xte, or wmctrl as a pointer.

    ``wmctrl -a`` (focus) and maximize (``-b add,maximized_*``; legacy
    fullscreen still benign) do not count. ``echo`` / ``apt-get`` arguments
    and ``command -v`` checks do not count. ``bash -c``, ``sudo``, ``env``,
    ``timeout``, and ``$(…)`` do when the inner command does.
    """
    if depth > 4:
        return False
    text = str(command or "").strip()
    if not text or not _POINTER_NAME_RE.search(text):
        return False
    try:
        return any(
            _segment_invokes_pointer(segment, depth)
            for segment in _split_shell_segments(text)
        )
    except Exception:
        log.debug("pointer-synth parse failed: %r", text[:200], exc_info=True)
        return _FALLBACK_POINTER_RE.search(text) is not None


def _clear_shell_spin_streak(state: dict[str, Any], sent: dict[str, int]) -> None:
    """Reset the steer streak and soft-gate. The abort total stays."""
    state["spin_shell_count"] = 0
    sent.pop("spin:shell", None)
    state["spin_shell_gated"] = False


# Desktop launches via ``setsid`` (tool text's standard GUI start). Counting
# them is generic — any desk app — and caps thrashy app-hop without naming
# paint/calc/… packages. Steer at the 2nd launch; hard-refuse the 3rd.
_SETSID_LAUNCH_RE = re.compile(r"\bsetsid\b", re.IGNORECASE)
_GUI_LAUNCH_HOP_AT = 2
_GUI_LAUNCH_HARD_AT = 3
# Pure window focus / maximize must stay available under the desk-shell
# soft-gate (catalogue: maximize after launch; legacy fullscreen still OK).
_WMCTRL_FOCUS_RE = re.compile(
    r"^\s*(?:DISPLAY=\S+\s+)?wmctrl\s+-a\b[^\n;&|]*\s*$",
    re.IGNORECASE,
)
_WMCTRL_FILL_RE = re.compile(
    r"^\s*(?:DISPLAY=\S+\s+)?"
    r"wmctrl\s+(?:-i\s+)?"
    r"-r\s+\S+\s+-b\s+"
    r"(?:add|remove|toggle),"
    r"(?:fullscreen|maximized_vert,maximized_horz|maximized_horz,maximized_vert)"
    r"\s*$",
    re.IGNORECASE,
)


def command_has_setsid_launch(command: str) -> bool:
    """True when the shell string starts a desktop app via ``setsid``."""
    return bool(_SETSID_LAUNCH_RE.search(str(command or "")))


def command_is_window_focus_only(command: str) -> bool:
    """True when the shell only focuses or maximizes a window.

    Name kept for call sites; covers the catalogue post-launch maximize step
    (legacy fullscreen ``-b`` still matches).
    """
    text = str(command or "").strip()
    if not text:
        return False
    # Single focus/fill, or a short chain of those calls.
    parts = re.split(r"\s*(?:&&|;)\s*", text)
    return bool(parts) and all(
        _WMCTRL_FOCUS_RE.match(p or "") or _WMCTRL_FILL_RE.match(p or "")
        for p in parts
    )


def _mark_desk_gui_active(state: dict[str, Any]) -> None:
    """Remember that this task is driving the desktop GUI."""
    state["desk_gui_active"] = True


def _note_gui_app_launch(
    state: dict[str, Any],
    args: dict[str, Any] | None,
    *,
    details: dict[str, Any] | None,
) -> bool:
    """Count successful ``setsid`` desktop launches; True when hop steer is due.

    Sets ``spin_hop_gated`` from the 2nd launch so a 3rd ``setsid`` is refused
    (including after GUARD resume — the latch keeps the count).
    """
    command = str((args or {}).get("command") or "")
    if not command_has_setsid_launch(command):
        return False
    try:
        exit_code = int((details or {}).get("exit_code") or 0)
    except (TypeError, ValueError):
        exit_code = 0
    if exit_code != 0:
        return False
    _mark_desk_gui_active(state)
    n = int(state.get("gui_launch_count") or 0) + 1
    state["gui_launch_count"] = n
    if n >= _GUI_LAUNCH_HOP_AT:
        state["spin_hop_gated"] = True
    return n >= _GUI_LAUNCH_HOP_AT


def _as_coord(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _drag_endpoints(
    args: dict[str, Any] | None,
) -> tuple[float, float, float, float] | None:
    raw = args or {}
    x = _as_coord(raw.get("x"))
    y = _as_coord(raw.get("y"))
    x2 = _as_coord(raw.get("x2"))
    y2 = _as_coord(raw.get("y2"))
    if None in (x, y, x2, y2):
        return None
    return x, y, x2, y2  # type: ignore[return-value]


def _drag_travel_px(args: dict[str, Any] | None) -> float | None:
    ends = _drag_endpoints(args)
    if ends is None:
        return None
    x, y, x2, y2 = ends
    return math.hypot(x2 - x, y2 - y)


def _drag_fingerprint(
    args: dict[str, Any] | None,
) -> tuple[int, int, int, int] | None:
    ends = _drag_endpoints(args)
    if ends is None:
        return None
    x, y, x2, y2 = ends
    return (int(round(x)), int(round(y)), int(round(x2)), int(round(y2)))


def _fingerprints_near(
    a: tuple[int, int, int, int] | None,
    b: tuple[int, int, int, int] | None,
    *,
    eps: float = _DRAG_PROGRESS_EPS_PX,
) -> bool:
    if a is None or b is None:
        return False
    return all(abs(a[i] - b[i]) <= eps for i in range(4))


def _is_new_drag_progress(
    state: dict[str, Any], args: dict[str, Any] | None
) -> bool:
    """True when a drag travels far enough and is not a near-duplicate wipe."""
    travel = _drag_travel_px(args)
    if travel is None or travel < _DRAG_PROGRESS_MIN_PX:
        return False
    fingerprint = _drag_fingerprint(args)
    last = state.get("spin_progress_drag")
    if isinstance(last, (list, tuple)) and len(last) == 4:
        last_t = (int(last[0]), int(last[1]), int(last[2]), int(last[3]))
        if _fingerprints_near(fingerprint, last_t):
            return False
    return True


def _gui_pointer_progress(
    state: dict[str, Any],
    tool_name: str,
    args: dict[str, Any] | None,
) -> bool:
    """Real GUI progress that may clear look / key / hop / click soft-gates.

    Generic pointer rule (not app-specific): typed text always counts; a drag
    counts only with enough travel and a new fingerprint vs the last clearer.
    Toolbar clicks never count.
    """
    if tool_name in _SPIN_PROGRESS_ALWAYS:
        return True
    if tool_name == "vm_drag":
        return _is_new_drag_progress(state, args)
    return False


def _remember_drag_progress(
    state: dict[str, Any], args: dict[str, Any] | None
) -> None:
    fingerprint = _drag_fingerprint(args)
    if fingerprint is not None:
        state["spin_progress_drag"] = fingerprint
        # Chat screenshot waits for a verifying look after this stroke.
        state["spin_shot_needs_look"] = True


def _clear_key_spin(state: dict[str, Any], sent: dict[str, int]) -> None:
    state["spin_key_count"] = 0
    sent.pop("spin:key", None)
    state["spin_key_gated"] = False


def _clear_click_spin(state: dict[str, Any], sent: dict[str, int]) -> None:
    state["spin_click_count"] = 0
    sent.pop("spin:click", None)
    state["spin_click_gated"] = False


def _clear_click_verify(state: dict[str, Any], sent: dict[str, int] | None = None) -> None:
    state.pop("spin_click_verify_pending", None)
    state.pop("click_verify_expect", None)
    state.pop("click_verify_misses", None)
    state.pop("pending_control_click", None)
    if sent is not None:
        sent.pop("spin:click_verify", None)


def _is_control_select_ground(instruction: str, action: str) -> bool:
    """True when a click-ground likely selects a mode/tool (not dialog/focus)."""
    act = str(action or "click").strip().lower()
    if act not in ("click", "left_double", "right_single", ""):
        return False
    instr = str(instruction or "").strip()
    if not instr:
        return False
    if _DIALOG_DISMISS_RE.match(instr):
        return False
    if _FOCUS_FIELD_RE.search(instr):
        return False
    return True


def _ground_strip_family(instruction: str) -> str | None:
    words = _GROUND_STRIP_FAMILY_RE.findall(str(instruction or ""))
    if not words:
        return None
    return " ".join(sorted({w.lower() for w in words}))


def _click_verify_expect_tokens(instruction: str) -> set[str]:
    words = re.findall(r"[a-zàâäéèêëïîôùûüç0-9]+", str(instruction or "").lower())
    return {
        w
        for w in words
        if len(w) > 2 and w not in _CLICK_VERIFY_STOPWORDS
    }


def click_verify_confirmed(expect: str, look_blob: str) -> bool:
    """True when a verifying look shows the grounded control took effect."""
    blob = str(look_blob or "").lower()
    if not blob.strip():
        return False
    tokens = _click_verify_expect_tokens(expect)
    if not tokens:
        # No content tokens → one non-empty look is enough.
        return True
    # Require an expect token in the look. "selected/active" alone is not
    # enough (chrome often says another tool is selected).
    return any(re.search(rf"\b{re.escape(tok)}\b", blob) for tok in tokens)


def _note_ground_select_pending(
    state: dict[str, Any],
    args: dict[str, Any] | None,
    details: dict[str, Any] | None,
) -> None:
    """Remember a successful control-select ground until the matching click."""
    instruction = str((args or {}).get("instruction") or "")
    action = str((details or {}).get("action") or "click")
    if _is_control_select_ground(instruction, action):
        state["pending_control_click"] = instruction
        # Fresh ground family success clears reject streak for that strip.
        fam = _ground_strip_family(instruction)
        if fam and state.get("ground_reject_family") == fam:
            state["ground_reject_count"] = 0
    else:
        state.pop("pending_control_click", None)


def _note_ground_strip_reject(
    state: dict[str, Any],
    args: dict[str, Any] | None,
    sent: dict[str, int],
) -> str | None:
    """After two reject/missing on the same strip family → menus/vm_key."""
    instruction = str((args or {}).get("instruction") or "")
    fam = _ground_strip_family(instruction)
    if not fam:
        state.pop("ground_reject_family", None)
        state["ground_reject_count"] = 0
        return None
    if state.get("ground_reject_family") == fam:
        count = int(state.get("ground_reject_count") or 0) + 1
    else:
        count = 1
    state["ground_reject_family"] = fam
    state["ground_reject_count"] = count
    state.pop("pending_control_click", None)
    if count < 2:
        return None
    if state.get("approach_steered_turn"):
        return None
    if int(sent.get("spin:ground_strip", 0) or 0) >= 1:
        return None
    sent["spin:ground_strip"] = 1
    state["approach_steered_turn"] = True
    return _GROUND_STRIP_REJECT_STEER.format(n=count)


def _arm_click_verify_after_click(
    state: dict[str, Any],
    args: dict[str, Any] | None,
    sent: dict[str, int],
) -> str | None:
    """After ground→click, soft-gate drag until a verifying look (or menus)."""
    pending = str(state.pop("pending_control_click", None) or "").strip()
    if not pending:
        return None
    button = str((args or {}).get("button") or "left").lower()
    if button == "move":
        return None
    state["spin_click_verify_pending"] = True
    state["click_verify_expect"] = pending
    state["click_verify_misses"] = 0
    if state.get("approach_steered_turn"):
        return None
    if int(sent.get("spin:click_verify", 0) or 0) >= 1:
        return None
    sent["spin:click_verify"] = 1
    state["approach_steered_turn"] = True
    return _CLICK_VERIFY_STEER


def _note_key_spin(state: dict[str, Any], sent: dict[str, int]) -> str | None:
    """Advance the keyboard flood streak; soft-gate further keys at LAST.

    While ``desk_setup_open`` (splash / no document / modal New-or-OK dialog),
    keys are the way forward — do not count or soft-gate them.
    """
    if state.get("desk_setup_open"):
        return None
    spin_n = int(state.get("spin_key_count") or 0) + 1
    state["spin_key_count"] = spin_n
    if state.get("approach_steered_turn"):
        return None
    last_sent = int(sent.get("spin:key", 0) or 0)
    if spin_n >= _SPIN_LAST_AT and last_sent < 2:
        sent["spin:key"] = 2
        state["approach_steered_turn"] = True
        state["spin_key_gated"] = True
        return _APPROACH_KEY_SPIN_LAST_STEER.format(what="vm_key", n=spin_n)
    if spin_n >= _SPIN_SWITCH_AT and last_sent < 1:
        sent["spin:key"] = 1
        state["approach_steered_turn"] = True
        return _APPROACH_KEY_SPIN_STEER.format(what="vm_key", n=spin_n)
    return None


def _note_click_spin(state: dict[str, Any], sent: dict[str, int]) -> str | None:
    """Advance the toolbar-click flood streak; soft-gate further clicks at LAST.

    While ``desk_setup_open``, OK/Cancel clicks must stay reachable.
    """
    if state.get("desk_setup_open"):
        return None
    spin_n = int(state.get("spin_click_count") or 0) + 1
    state["spin_click_count"] = spin_n
    if state.get("approach_steered_turn"):
        return None
    last_sent = int(sent.get("spin:click", 0) or 0)
    if spin_n >= _SPIN_LAST_AT and last_sent < 2:
        sent["spin:click"] = 2
        state["approach_steered_turn"] = True
        state["spin_click_gated"] = True
        return _APPROACH_CLICK_SPIN_LAST_STEER.format(what="vm_click", n=spin_n)
    if spin_n >= _SPIN_SWITCH_AT and last_sent < 1:
        sent["spin:click"] = 1
        state["approach_steered_turn"] = True
        return _APPROACH_CLICK_SPIN_STEER.format(what="vm_click", n=spin_n)
    return None


def _clear_hop_budget(state: dict[str, Any], sent: dict[str, int]) -> None:
    state["gui_launch_count"] = 0
    state["spin_hop_gated"] = False
    sent.pop("spin:hop", None)


def _note_pointer_shell(state: dict[str, Any], args: dict[str, Any] | None) -> bool:
    """Count pointer-synthesis shells only (xdotool / xte / non-benign wmctrl).

    Focus and maximize ``wmctrl`` never count (legacy fullscreen ``-b``
    still benign). Ordinary shells (apt, which, command -v, grep, echo)
    never count — even after the desk GUI is active — so search/install
    stays usable during a pointer task.
    """
    command = str((args or {}).get("command") or "")
    if command_is_window_focus_only(command):
        return False
    if not _command_invokes_pointer_synth(command):
        return False
    state["spin_shell_count"] = int(state.get("spin_shell_count") or 0) + 1
    state["spin_shell_total"] = int(state.get("spin_shell_total") or 0) + 1
    return True


def _shell_spin_steer(state: dict[str, Any], sent: dict[str, int]) -> str | None:
    if state.get("approach_steered_turn"):
        return None
    streak = int(state.get("spin_shell_count") or 0)
    last_sent = int(sent.get("spin:shell", 0) or 0)
    what = _SHELL_SPIN_WHAT_POINTER
    text: str | None = None
    if streak >= _SPIN_LAST_AT and last_sent < 2:
        sent["spin:shell"] = 2
        state["spin_shell_gated"] = True
        text = _APPROACH_SHELL_SPIN_LAST_STEER.format(what=what, n=streak)
    elif streak >= _SPIN_SWITCH_AT and last_sent < 1:
        sent["spin:shell"] = 1
        text = _APPROACH_SHELL_SPIN_STEER.format(what=what, n=streak)
    if text:
        state["approach_steered_turn"] = True
    return text


def _approach_steer_for(
    state: dict[str, Any],
    tool_name: str,
    args: dict[str, Any] | None,
    *,
    is_error: bool,
    details: dict[str, Any] | None,
    timed_out: bool = False,
) -> str | None:
    """Count consecutive failures of one method; return the steer to send, if any.

    One steer from ``_APPROACH_SWITCH_AT`` failures (change method), one from
    ``_APPROACH_LAST_AT`` (one inventive attempt, then report). A success of
    that method resets its count. Nothing is sent beyond that — a third
    message would only be noise. At most one steer per assistant turn: the
    caller clears ``state["approach_steered_turn"]`` when the model speaks.

    A method is a tool. The shell is the exception: a non-zero exit is often
    an answer (``command -v``, ``grep``), so only the *same command* failing
    again counts as repeating a method.

    Pointer-synthesis shells (xdotool, wmctrl, xte — success, non-zero exit,
    or tool error) are a spin even when each command string differs. They
    steer at the look thresholds. Together with vm_look / vm_ground they
    share ``_SPIN_ABORT_AT``. Ordinary commands (echo, apt, …) do not count
    and do not clear the look streak.
    """
    onboard = _onboarding_memory_steer(
        state, tool_name, args, is_error=is_error
    )
    if onboard is not None:
        return onboard
    if tool_name in _APPROACH_EXEMPT_TOOLS:
        return None
    details = details or {}
    streaks: dict[str, int] = state.setdefault("fail_streaks", {})
    failed = bool(
        is_error
        or timed_out
        or details.get("error")
        or details.get("ok") is False
    )
    key = tool_name
    what = tool_name
    if tool_name == "vm_terminal_exec" and not failed:
        try:
            exit_code = int(details.get("exit_code") or 0)
        except (TypeError, ValueError):
            exit_code = 0
        command = str((args or {}).get("command") or "").strip()
        key = f"vm_terminal_exec:{command}"
        what = "that same vm_terminal_exec command"
        failed = exit_code != 0
        if not failed:
            # A command that ran clears the tool-level streak too.
            streaks.pop(tool_name, None)
    sent: dict[str, int] = state.setdefault("approach_sent", {})
    if not failed:
        # Success resets fail counts for this method…
        streaks.pop(key, None)
        sent.pop(key, None)
        # Snapshot before this tool marks the desk: a first click/key may still
        # clear a pointer-shell streak; once the desk was already active,
        # only type / real drag reopen shells.
        desk_was_active = bool(state.get("desk_gui_active"))
        if tool_name in _DESK_GUI_TOOLS:
            _mark_desk_gui_active(state)
        # …but a long vision/read streak without typing progress is a spin loop.
        if tool_name in _SPIN_TOOLS:
            if tool_name == "vm_ground":
                _note_ground_select_pending(state, args, details)
                # Success on a strip clears its reject family streak.
                fam = _ground_strip_family(
                    str((args or {}).get("instruction") or "")
                )
                if fam and state.get("ground_reject_family") == fam:
                    state["ground_reject_count"] = 0
            # A verify look after a real stroke reopens the soft-gate without
            # counting as another spin iteration.
            if state.get("spin_vision_verify_pending") and state.get(
                "spin_vision_gated"
            ):
                state["spin_vision_verify_pending"] = False
                state["spin_vision_gated"] = False
                state["spin_look_count"] = 0
                sent.pop("spin:look", None)
                return None
            spin_n = int(state.get("spin_look_count") or 0) + 1
            state["spin_look_count"] = spin_n
            state["spin_look_total"] = int(state.get("spin_look_total") or 0) + 1
            if state.get("approach_steered_turn"):
                return None
            last_sent = int(sent.get("spin:look", 0) or 0)
            if spin_n >= _SPIN_LAST_AT and last_sent < 2:
                sent["spin:look"] = 2
                state["approach_steered_turn"] = True
                # Pause further looks until type/drag — Escape/look loops
                # otherwise burn the tool budget past the soft gate.
                state["spin_vision_gated"] = True
                state["spin_vision_verify_pending"] = False
                launches = int(state.get("gui_launch_count") or 0)
                hop = (
                    _APPROACH_SPIN_LAST_HOP_OK
                    if launches < 2
                    else _APPROACH_SPIN_LAST_HOP_BLOCKED
                )
                return _APPROACH_SPIN_LAST_STEER.format(
                    what="vm_look/vm_ground", n=spin_n, hop=hop
                )
            if spin_n >= _SPIN_SWITCH_AT and last_sent < 1:
                sent["spin:look"] = 1
                state["approach_steered_turn"] = True
                return _APPROACH_SPIN_STEER.format(
                    what="vm_look/vm_ground", n=spin_n
                )
            return None
        progressed = _gui_pointer_progress(state, tool_name, args)
        if progressed:
            state["spin_look_count"] = 0
            sent.pop("spin:look", None)
            # Type / paste always reopen looks. A real drag clears the streak
            # but keeps the soft-gate until ONE verifying vm_look (anti wash
            # by a chain of unique strokes without checking the canvas).
            if tool_name == "vm_drag":
                _remember_drag_progress(state, args)
                if state.get("spin_vision_gated"):
                    state["spin_vision_verify_pending"] = True
                else:
                    state["spin_vision_verify_pending"] = False
                # A stroke that somehow ran clears post-click verify.
                _clear_click_verify(state, sent)
            else:
                state["spin_vision_gated"] = False
                state["spin_vision_verify_pending"] = False
                # Typed text / paste means menus or fields — clear click verify.
                _clear_click_verify(state, sent)
            # A real stroke/type means the current app is workable — reset hop.
            _clear_hop_budget(state, sent)
            # Stroke / type clears keyboard and toolbar-click floods; looks do not.
            _clear_key_spin(state, sent)
            _clear_click_spin(state, sent)
            # Real progress also ends a shell soft-gate.
            _clear_shell_spin_streak(state, sent)
            # Do NOT clear chat_shot_verify_needed here — a corrective stroke
            # still needs a verifying look (and may unlock one replacement shot
            # via spin_stroke_gated / incomplete path only).
        # Keyboard / type chords reopen strokes after a goal-mismatch gate.
        if tool_name in ("vm_key", "vm_hotkey", "vm_type") and not is_error:
            state.pop("spin_stroke_gated", None)
            # After a chord, allow one replacement chat screenshot.
            if state.get("desk_surface_incomplete"):
                state.pop("chat_shot_verify_needed", None)
            # Menus / chords are the escape hatch from a failed toolbar click.
            if tool_name in ("vm_key", "vm_hotkey", "vm_type"):
                _clear_click_verify(state, sent)
        # Without a prior desk GUI, click/key still clear a pointer-shell
        # streak. Once the desk was already active, only type / real drag
        # reopen shells (toolbar clicks must not wash a grep soft-gate).
        elif tool_name in _SHELL_SPIN_PROGRESS_CLICK_KEY and not desk_was_active:
            _clear_shell_spin_streak(state, sent)
        if tool_name == "vm_key":
            return _note_key_spin(state, sent)
        if tool_name == "vm_click":
            verify_steer = _arm_click_verify_after_click(state, args, sent)
            click_steer = _note_click_spin(state, sent)
            return verify_steer or click_steer
        if tool_name == "vm_terminal_exec":
            if _note_pointer_shell(state, args):
                shell_steer = _shell_spin_steer(state, sent)
                if shell_steer:
                    return shell_steer
            if (
                _note_gui_app_launch(state, args, details=details)
                and int(sent.get("spin:hop", 0) or 0) < 1
                and not state.get("approach_steered_turn")
            ):
                sent["spin:hop"] = 1
                state["approach_steered_turn"] = True
                return _APPROACH_APP_HOP_STEER
        return None
    # Failures of look/ground still advance the spin streak (failed reads
    # are the same loop). Other tool failures keep the look count.
    # A shell between looks must not clear either total.
    if tool_name in _SPIN_TOOLS:
        spin_n = int(state.get("spin_look_count") or 0) + 1
        state["spin_look_count"] = spin_n
        state["spin_look_total"] = int(state.get("spin_look_total") or 0) + 1
        if tool_name == "vm_ground":
            strip_steer = _note_ground_strip_reject(state, args, sent)
            if strip_steer:
                return strip_steer
    # Failed chords / clicks still count toward their flood soft-gates.
    if tool_name == "vm_key":
        key_steer = _note_key_spin(state, sent)
        if key_steer:
            return key_steer
    if tool_name == "vm_click":
        click_steer = _note_click_spin(state, sent)
        if click_steer:
            return click_steer
    noted_shell = tool_name == "vm_terminal_exec" and _note_pointer_shell(
        state, args
    )
    count = streaks.get(key, 0) + 1
    streaks[key] = count
    if count >= _APPROACH_LAST_AT:
        due = 2
    elif count >= _APPROACH_SWITCH_AT:
        due = 1
    else:
        due = 0
    level = sent.get(key, 0)
    # One steer per wave of tools (a parallel batch that fails five times is
    # one attempt, not five), and one level at a time.
    if due <= level or state.get("approach_steered_turn"):
        if noted_shell:
            return _shell_spin_steer(state, sent)
        return None
    sent[key] = level + 1
    state["approach_steered_turn"] = True
    template = _APPROACH_SWITCH_STEER if level == 0 else _APPROACH_LAST_STEER
    return template.format(what=what, n=count)


def spin_should_abort(state: dict[str, Any]) -> bool:
    """True when look/ground plus pointer-shell calls reach the hard ceiling.

    Ordinary shells are not included. Typing does not clear either total.
    """
    look = int(state.get("spin_look_total") or 0)
    shell = int(state.get("spin_shell_total") or 0)
    return (look + shell) >= _SPIN_ABORT_AT


_MID_RUN_STEER_PREFIX = (
    "MID-TASK MESSAGE — someone wrote while you were working.\n"
    "Answer them briefly in the chat now, then continue your current task unless "
    "they clearly ask you to stop or change direction.\n\n"
    "Their message:\n"
)

def steer_mid_run(
    bot: str,
    prompt: str,
    *,
    home: Path | None = None,
) -> bool:
    """Inject a human/peer message into the live Pi turn. Returns True if steered."""
    del home  # reserved for future session routing
    text = str(prompt or "").strip()
    if not text:
        return False
    if not run_in_progress(bot):
        return False
    try:
        result = MANAGER.steer(bot, f"{_MID_RUN_STEER_PREFIX}{text}")
    except Exception:
        log.exception("mid-run steer failed for %s", bot)
        return False
    return result is not None

_SECRET_REFORMULATE_STEER = (
    "SECRET BLOCKED: a vault secret appeared in your previous reply and was "
    "removed. The user saw a short notice. Continue answering their last request "
    "normally, in their language, WITHOUT quoting, spelling, or hinting at any "
    "password/token/secret. Do not lecture, do not apologize at length, do not "
    "talk about the block. Just finish the useful answer they asked for, omitting "
    "the secret."
)

# After the host aborts a vision/tool thrash: one short reply, no more looking.
_FINISH_AFTER_ABORT_STEER = (
    "HOST — the previous run was stopped after too much screen work without a "
    "clear final answer in chat. Reply to the user NOW with the result of their "
    "request. If you already captured a screenshot, paste its image markdown in "
    "the reply. Do NOT call vm_look or vm_ground. Prefer one screenshot and a "
    "short confirmation."
)

# After a show_in_chat screenshot: paste before more GUI thrash / stacked captures.
_CHAT_SHOT_DELIVER_STEER = (
    "HOST — you just captured a desktop screenshot for the user. Paste that "
    "image markdown into your assistant reply now so they see the picture. "
    "One vm_look to verify is enough; do not stack another chat screenshot or "
    "keep clicking/dragging until the capture is in your reply. If the result "
    "is wrong, paste what you have (or fix once, then ONE replacement shot)."
)

# Look after desk strokes still shows an empty/incomplete task surface.
_EMPTY_SURFACE_RE = re.compile(
    r"(?i)\b("
    r"blank|empty|nothing\s+drawn|no\s+(?:shapes?|content)|completely\s+white|"
    r"no\s+(?:circle|ellipse|drawing|stroke)|"
    r"canvas\s+is\s+(?:empty|blank|a\s+blank)|"
    r"white\s+drawing\s+area\s+with\s+no"
    r")\b"
)

# App shell open but no working document yet (splash / empty main window).
# Generic — not tied to a product name; soft-gates must not demand a drag.
_NO_DOCUMENT_RE = re.compile(
    r"(?i)\b("
    r"splash(?:\s+screen)?|welcome\s+screen|start(?:up)?\s+screen|"
    r"no\s+(?:image|document|canvas|drawing)\s+(?:is\s+)?(?:open|loaded|visible|present)|"
    r"no\s+open\s+(?:image|document|canvas)|"
    r"without\s+(?:an?\s+)?(?:image|document|canvas)|"
    r"empty\s+(?:main\s+)?(?:application\s+)?window|"
    r"main\s+window\s+with\s+no\s+(?:image|canvas|document)|"
    r"only\s+the\s+(?:toolbox|tool\s+palette|menu\s+bar)\s+(?:is\s+)?visible"
    r")\b"
)

# Document-setup dialogs only (New / size). Colour / error modals are separate —
# they must not latch desk_setup_open (that skipped empty-surface stroke gates).
_MODAL_SETUP_DIALOG_RE = re.compile(
    r"(?i)\b("
    r"create\s+a\s+new\s+(?:image|document|file)|"
    r"new\s+(?:image|document|file)\s+dialog|"
    r"confirm(?:\s+image)?\s+size|image\s+size\s+dialog"
    r")\b"
)

# FG/BG colour chooser — intentional; Escape cancels the colour change.
_COLOUR_PICKER_DIALOG_RE = re.compile(
    r"(?i)\b("
    r"change\s+(?:foreground|background)\s+colou?r|"
    r"(?:foreground|background)\s+colou?r\s+(?:dialog|picker|chooser|selection)|"
    r"colou?r\s+(?:picker|chooser|selection)\s+dialog|"
    r"colou?r\s+selection\s+dialog"
    r")\b"
)

# Adjustment / filter dialogs — wrong path for setting drawing FG/BG.
_COLOUR_FILTER_DIALOG_RE = re.compile(
    r"(?i)\b("
    r"colou?r\s+balance|"
    r"hue[- ]?saturation|"
    r"shadows?[- ]?highlights?|"
    r"(?:curves?|levels)\s+dialog|"
    r"colou?r\s+temperature|"
    r"invert\s+(?:colou?rs?|dialog)|"
    r"colou?rs?\s*→\s*invert|"
    r"brightness[- ]?contrast"
    r")\b"
)

# In-app batch consoles — shell Script-Fu is already refused; the GUI console
# is the same bypass (type PDB instead of pointer draw) and burns the budget.
_SCRIPT_CONSOLE_RE = re.compile(
    r"(?i)\b("
    r"script[- ]?fu\s+console|"
    r"python[- ]?fu\s+(?:console|dialog)|"
    r"script[- ]?fu\s+(?:dialog|window)|"
    r"filters?\s*(?:→|->|/)\s*script[- ]?fu|"
    r"plug[- ]?in\s+browser|"
    r"procedure\s+browser"
    r")\b"
)

# Other blocking dialogs (clipboard warning, save, …) — not colour triage.
_ANY_DIALOG_OPEN_RE = re.compile(
    r"(?i)\b("
    r"modal\s+dialog|(?:a|the)\s+dialog\s+(?:titled|named|is\s+open|appears|is\s+blocking)|"
    r"dialog\s+(?:box\s+)?(?:is\s+)?(?:open|visible|showing|blocking)"
    r")\b"
)

_DESK_SETUP_STEER = (
    "HOST — the desktop app is open but not ready to draw yet "
    "(splash, empty shell, or a New/OK dialog).\n"
    "Do not drag on chrome and do not flood Escape. Open or confirm a "
    "document with this app's usual chord (Ctrl+N / File→New) or finish the "
    "open dialog (Return / click OK). Then ONE vm_look. Keyboard and clicks "
    "stay available until that setup step is done."
)

_DESK_DIALOG_DISMISS_STEER = (
    "HOST — a dialog is blocking the document surface.\n"
    "Dismiss or finish it now (Return / Escape / click OK or Cancel). "
    "Do not drag on the canvas through the dialog. Then ONE vm_look."
)

_DESK_COLOUR_PICKER_STEER = (
    "HOST — a foreground/background colour dialog is open.\n"
    "Set the colour the user asked for (type RGB/hex or pick the swatch), "
    "then confirm with OK/Return — do not Escape. After OK, ONE vm_look to "
    "confirm the FG/BG swatch changed, then fill or stroke on the document. "
    "Do not open Colors→Balance / Invert / Curves to change drawing colours."
)

_DESK_COLOUR_FILTER_STEER = (
    "HOST — a colour-adjustment filter dialog is open (Balance / Hue / "
    "Curves / Invert / Shadows).\n"
    "Cancel it (Escape). Drawing colours come from the FG/BG swatches: "
    "double-click the swatch, set the colour, OK, then Edit→Fill or stroke "
    "the selection/path. Do not thrash filter dialogs."
)

_DESK_SCRIPT_CONSOLE_STEER = (
    "HOST — a Script-Fu / Python-Fu console or plug-in browser is open.\n"
    "Close it (Escape). Do not type batch/PDB into that console to fake the "
    "canvas. Draw with pointer tools: Free Select / Paths / shape tools, "
    "FG/BG swatches, Edit→Fill or stroke selection. Then ONE vm_look."
)

# Active selection / path work-in-progress — not a finished empty canvas.
# Free Select / Paths often leave a white canvas + marching ants; treating that
# as "blank" gated further canvas strokes and burned the tool budget.
_SELECTION_PRESENT_RE = re.compile(
    r"(?i)\b("
    r"marching\s+ants|selection\s+outline|active\s+selection|"
    r"selected\s+(?:area|region|path|shape)|"
    r"(?:triangular|rectangle|elliptical|circular|polygon)\s+selection|"
    r"selection\s+(?:is\s+)?(?:visible|present|active)|"
    r"path\s+(?:outline|is\s+visible)|lasso\s+selection|"
    r"free\s+select(?:ion)?\s+(?:tool\s+)?(?:active|selected)"
    r")\b"
)

# Open / unfinished vector path — not protective WIP; needs close+fill/stroke.
_PATH_INCOMPLETE_RE = re.compile(
    r"(?i)\b("
    r"path\s+is\s+open|open\s+(?:path|vector)|not\s+closed|"
    r"unclosed\s+path|incomplete\s+path|"
    r"partial(?:ly)?\s+(?:drawn\s+)?path|"
    r"no\s+closed\s+\w+|"
    r"single\s+(?:anchor|path\s+anchor)\s+point|"
    r"only\s+(?:a\s+)?(?:single\s+)?(?:anchor|line\s+segment)|"
    r"two\s+connected\s+line\s+segments|"
    r"path\s+consisting\s+of\s+(?:two|a\s+few|several)\s+"
    r"(?:anchor|line|segment)"
    r")\b"
)

_PATH_ACTIONS_VISIBLE_RE = re.compile(
    r"(?i)\b("
    r"selection\s+from\s+path|fill\s+path|stroke\s+path|"
    r"paths?\s+(?:tool|panel|dialog|dockable|dock)"
    r")\b"
)

# Closed path / polygon ready to commit via Fill Path / Stroke Path.
_PATH_CLOSED_READY_RE = re.compile(
    r"(?i)\b("
    r"closed\s+(?:\w+\s+){0,3}(?:path|triangle|polygon|shape)|"
    r"path\s+is\s+closed|"
    r"(?:triangle|polygon)\s+path\s+with\s+three\s+"
    r"(?:nodes|anchors|points|segments)|"
    r"three\s+(?:nodes|anchors|points).{0,60}closed|"
    r"closed\s+into\s+a\s+(?:triangle|polygon)"
    r")\b"
)

# Visual goal tokens from the user's last request (generic desk tasks).
_GOAL_COLORS = frozenset(
    {
        "blue",
        "red",
        "green",
        "yellow",
        "orange",
        "purple",
        "pink",
        "black",
        "white",
        "brown",
        "grey",
        "gray",
        "cyan",
        "magenta",
        "bleu",
        "rouge",
        "vert",
        "jaune",
        "noir",
        "blanc",
    }
)
# Canonical shape → acceptable look synonyms (and peers that count as "other").
_GOAL_SHAPE_GROUPS: dict[str, frozenset[str]] = {
    "circle": frozenset({"circle", "ellipse", "oval", "cercle"}),
    "ellipse": frozenset({"circle", "ellipse", "oval", "cercle"}),
    "oval": frozenset({"circle", "ellipse", "oval", "cercle"}),
    "square": frozenset({"square", "carré", "carre"}),
    "rectangle": frozenset(
        {"rectangle", "rectangular", "rect", "box", "quadrilateral"}
    ),
    "triangle": frozenset({"triangle"}),
    "line": frozenset({"line", "ligne", "stroke", "diagonal"}),
    "arrow": frozenset({"arrow", "flèche", "fleche"}),
    "polygon": frozenset({"polygon", "polygonal"}),
    "star": frozenset({"star", "étoile", "etoile"}),
}
_ALL_SHAPE_TOKENS = frozenset(
    tok for group in _GOAL_SHAPE_GROUPS.values() for tok in group
) | frozenset(_GOAL_SHAPE_GROUPS)

_DESK_INCOMPLETE_STEER = (
    "HOST — your last screen check shows the task surface is still empty or "
    "incomplete after pointer work.\n"
    "Do not stop. Use this app's menus or keyboard chords to set the right tool "
    "and attributes, then ONE real vm_drag on the document/canvas (not chrome), "
    "ONE verifying vm_look, then ONE chat screenshot. Do not hop apps."
)

_DESK_MISMATCH_STEER = (
    "HOST — your last screen check does not match the user's requested "
    "result (wrong shape, colour, or on-screen content).\n"
    "vm_drag is paused until you change tool/attributes with menus or "
    "keyboard (vm_key / vm_type). Undo if needed. For wrong colours: set "
    "FG/BG via the swatch dialog (not Colors→Balance/Invert), then "
    "fill/stroke. Then ONE real stroke on the document surface, ONE "
    "verifying vm_look, then ONE replacement chat screenshot via "
    "vm_screenshot (not scrot). Do not hop apps."
)

_DESK_PATH_INCOMPLETE_STEER = (
    "HOST — a path/vector tool left an open or incomplete path, not the "
    "finished shape.\n"
    "Stop dragging new segments. Close the path (click the first anchor or "
    "the app's close-path control), set FG/BG via the swatches, then use "
    "Selection from Path / Fill Path / Stroke Path (or Edit→Fill / stroke "
    "selection). ONE vm_look to verify shape and colours, then ONE "
    "vm_screenshot in the reply. Do not hop apps."
)

_DESK_PATH_READY_STEER = (
    "HOST — the path/shape is closed on the canvas, but fill/stroke colours "
    "are not committed yet.\n"
    "Do NOT drag more segments. Set FG (and BG if needed) via the swatches, "
    "then click Fill Path and/or Stroke Path in the tool options (or "
    "Selection from Path → Edit→Fill / stroke). ONE vm_look to confirm the "
    "requested colours, then ONE vm_screenshot in the reply. Do not hop apps."
)

# Freehand paint tools are a poor fit for filled polygons the user asked for.
_WRONG_FILL_TOOL_RE = re.compile(
    r"(?i)\b("
    r"(?:paintbrush|pencil|airbrush|ink|calligraphy|paint)\s+tool\s+"
    r"(?:is\s+)?(?:active|selected)|"
    r"(?:active|selected)\s+tool[:\s]+(?:paintbrush|pencil|airbrush|ink)|"
    r"tool\s+options(?:\s+panel)?(?:\s+heading)?[:\s]+(?:paintbrush|pencil|brush)|"
    r"paintbrush\s+(?:is\s+)?(?:active|selected)"
    r")\b"
)

_DESK_WRONG_FILL_TOOL_STEER = (
    "HOST — a freehand paint tool is active, but the user asked for a filled "
    "shape with a coloured border.\n"
    "Switch to Free Select / lasso (or Paths), close the shape, set FG/BG via "
    "the swatches, then Edit→Fill / stroke selection (or Fill Path / Stroke "
    "Path). Do not outline with the paintbrush and do not stop to ask the "
    "user whether to continue. ONE vm_look, then ONE vm_screenshot in the "
    "reply when the colours match."
)

# Settled with a delivered chat shot but no confirming look yet.
_CHAT_SHOT_VERIFY_STEER = (
    "HOST — you delivered a chat screenshot but did not verify it matches "
    "the user's request with vm_look.\n"
    "Do not stop. ONE vm_look now. If shape/colour/content is wrong, fix with "
    "menus or keyboard, ONE real stroke, ONE look, ONE replacement chat "
    "screenshot. Do not hop apps."
)


def _look_blob(result_text: str, details: dict[str, Any] | None) -> str:
    parts = [str(result_text or "")]
    if isinstance(details, dict):
        for key in ("text", "answer", "description"):
            if details.get(key):
                parts.append(str(details.get(key)))
    return "\n".join(parts)


def _tokenize_goal(text: str) -> tuple[set[str], set[str]]:
    """Return (colors, shape_canonicals) mentioned in the user request."""
    low = re.findall(r"[a-zàâäéèêëïîôùûüç]+", str(text or "").lower())
    colors = {w for w in low if w in _GOAL_COLORS}
    shapes: set[str] = set()
    for w in low:
        if w in _GOAL_SHAPE_GROUPS:
            shapes.add(w)
        else:
            for canon, syns in _GOAL_SHAPE_GROUPS.items():
                if w in syns:
                    shapes.add(canon)
                    break
    return colors, shapes


def _look_mentions_shape(blob_low: str, tokens: frozenset[str]) -> bool:
    return any(re.search(rf"\b{re.escape(tok)}\b", blob_low) for tok in tokens)


def goal_look_mismatch(
    user_goal: str, look_blob: str
) -> tuple[bool, str]:
    """True when the look contradicts colour/shape asked in the user goal.

    Generic attribute check — not tied to a scenario id.
    """
    colors, shapes = _tokenize_goal(user_goal)
    if not colors and not shapes:
        return False, ""
    blob = str(look_blob or "").lower()
    if not blob.strip():
        return False, ""
    path_incomplete = bool(_PATH_INCOMPLETE_RE.search(blob))
    # Closed selection/path outline is WIP; an open/unfinished path is not.
    selection_wip = bool(_SELECTION_PRESENT_RE.search(blob)) and not path_incomplete
    # Empty surface already handled elsewhere; still a mismatch vs a shape goal.
    # Skip when a selection/path outline is present (work in progress).
    if shapes and _EMPTY_SURFACE_RE.search(blob) and not selection_wip:
        return True, "empty"
    for canon in shapes:
        syns = _GOAL_SHAPE_GROUPS.get(canon, frozenset({canon}))
        wanted = _look_mentions_shape(blob, syns)
        others = _ALL_SHAPE_TOKENS - syns
        other_hit = _look_mentions_shape(blob, frozenset(others))
        # Explicit negation — allow a few words between ("no closed triangle").
        if any(
            re.search(
                rf"\b(?:no|not\s+a|isn't\s+a|is\s+not\s+a)"
                rf"(?:\s+\w+){{0,3}}\s+{re.escape(tok)}\b",
                blob,
            )
            for tok in syns
        ):
            return True, "shape"
        if other_hit and not wanted:
            return True, "shape"
    # Open/incomplete path while the goal asked for a closed filled shape.
    if shapes and path_incomplete:
        return True, "shape"
    # Colour mismatch while a selection is still open is usually FG/BG / canvas
    # chrome ("white … selection outline"), not a finished wrong stroke.
    if selection_wip:
        return False, ""
    for color in colors:
        # Drawn content named another colour while the requested one is absent.
        if re.search(rf"\b{re.escape(color)}\b", blob):
            continue
        other_colors = _GOAL_COLORS - {color}
        # Prefer strong "X line/stroke/outline/shape" mentions.
        for oc in other_colors:
            if re.search(
                rf"\b{re.escape(oc)}\b.{{0,40}}\b("
                r"line|stroke|outline|rectangle|circle|ellipse|oval|"
                r"square|polygon|shape|fill|drawing)\b",
                blob,
            ) or re.search(
                rf"\b("
                r"line|stroke|outline|rectangle|circle|ellipse|fill|drawing"
                r")\b.{{0,40}}\b{re.escape(oc)}\b",
                blob,
            ):
                return True, "colour"
    return False, ""


def note_click_verify_after_look(
    state: dict[str, Any],
    tool_name: str,
    result_text: str,
    *,
    details: dict[str, Any] | None = None,
) -> str | None:
    """After a control click, clear or escalate the drag-until-verify latch.

    Generic mode check: look must mention expect tokens from the ground
    instruction (or selected/active language). Two misses → menus/vm_key,
    no re-ground of the strip.
    """
    if tool_name != "vm_look":
        return None
    if not state.get("spin_click_verify_pending"):
        return None
    expect = str(state.get("click_verify_expect") or "")
    blob = _look_blob(result_text, details)
    if click_verify_confirmed(expect, blob):
        _clear_click_verify(state, state.setdefault("approach_sent", {}))
        return None
    misses = int(state.get("click_verify_misses") or 0) + 1
    state["click_verify_misses"] = misses
    if state.get("approach_steered_turn"):
        return None
    state["approach_steered_turn"] = True
    if misses >= 2:
        return _CLICK_VERIFY_MISS_LAST_STEER
    return _CLICK_VERIFY_MISS_STEER


def note_desk_setup_after_look(
    state: dict[str, Any],
    tool_name: str,
    result_text: str,
    *,
    details: dict[str, Any] | None = None,
) -> str | None:
    """Yield key/click soft-gates while splash / no-document / modal setup.

    Generic desk hygiene: soft-gates that demand a canvas drag dead-lock when
    the app still shows a splash or a New/OK dialog. Clear those gates and
    steer once toward Ctrl+N / dialog confirm — not app- or MCT-specific.

    Colour picker dialogs steer to set+OK (not Escape). Colour-filter
    dialogs (Balance / Invert / …) steer to Cancel then FG/BG swatches.
    Script-Fu / Python-Fu consoles steer to Escape then pointer draw.
    Other blocking dialogs only clear key/click and ask for dismiss — they
    do not latch ``desk_setup_open``.
    """
    if tool_name != "vm_look":
        return None
    if not state.get("desk_gui_active"):
        return None
    blob = _look_blob(result_text, details)
    setup_modal = bool(_MODAL_SETUP_DIALOG_RE.search(blob))
    no_doc = bool(_NO_DOCUMENT_RE.search(blob))
    script_console = bool(_SCRIPT_CONSOLE_RE.search(blob))
    colour_picker = bool(_COLOUR_PICKER_DIALOG_RE.search(blob))
    colour_filter = bool(_COLOUR_FILTER_DIALOG_RE.search(blob))
    any_dialog = bool(_ANY_DIALOG_OPEN_RE.search(blob))
    sent = state.setdefault("approach_sent", {})
    if setup_modal or no_doc:
        state["desk_setup_open"] = True
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
        # Do not demand a canvas stroke while there is nothing to draw on.
        state.pop("spin_stroke_gated", None)
        if state.get("approach_steered_turn"):
            return None
        if int(sent.get("spin:desk_setup", 0) or 0) >= 1:
            return None
        sent["spin:desk_setup"] = 1
        state["approach_steered_turn"] = True
        return _DESK_SETUP_STEER
    if state.pop("desk_setup_open", None):
        # Setup finished — resume normal key/click flood accounting.
        pass
    if script_console:
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
        # Typing into the console is not canvas progress — keep stroke gated
        # until a real Free Select / Paths stroke after Escape.
        if not state.get("chat_shot_pending"):
            state["spin_stroke_gated"] = True
            state["desk_surface_incomplete"] = True
        if state.get("approach_steered_turn"):
            return None
        if int(sent.get("spin:desk_script_console", 0) or 0) >= 1:
            return None
        sent["spin:desk_script_console"] = 1
        state["approach_steered_turn"] = True
        return _DESK_SCRIPT_CONSOLE_STEER
    if colour_picker:
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
        if state.get("approach_steered_turn"):
            return None
        if int(sent.get("spin:desk_colour_picker", 0) or 0) >= 1:
            return None
        sent["spin:desk_colour_picker"] = 1
        state["approach_steered_turn"] = True
        return _DESK_COLOUR_PICKER_STEER
    if colour_filter:
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
        if state.get("approach_steered_turn"):
            return None
        if int(sent.get("spin:desk_colour_filter", 0) or 0) >= 1:
            return None
        sent["spin:desk_colour_filter"] = 1
        state["approach_steered_turn"] = True
        return _DESK_COLOUR_FILTER_STEER
    if any_dialog:
        # Keep Escape/Return/OK reachable without treating this as New-doc setup.
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
        if state.get("approach_steered_turn"):
            return None
        if int(sent.get("spin:desk_dialog", 0) or 0) >= 1:
            return None
        sent["spin:desk_dialog"] = 1
        state["approach_steered_turn"] = True
        return _DESK_DIALOG_DISMISS_STEER
    return None


def note_empty_surface_after_stroke(
    state: dict[str, Any],
    tool_name: str,
    result_text: str,
    *,
    details: dict[str, Any] | None = None,
    user_goal: str = "",
) -> str | None:
    """Flag incomplete desk work after a verifying look (empty or goal mismatch).

    Generic — empty-surface keywords and colour/shape tokens from the user
    request, not a scenario-specific recipe.
    """
    if tool_name != "vm_look":
        return None
    # Any desk look clears the post-stroke "look before chat shot" latch.
    state.pop("spin_shot_needs_look", None)
    if not state.get("desk_gui_active"):
        return None
    # Need prior pointer progress, or a chat shot that still needs verify.
    if not (
        state.get("spin_progress_drag") or state.get("chat_shot_verify_needed")
    ):
        return None
    blob = _look_blob(result_text, details)
    path_incomplete = bool(_PATH_INCOMPLETE_RE.search(blob))
    path_ready = bool(_PATH_CLOSED_READY_RE.search(blob))
    # Selection outline on a still-white canvas is progress, not "blank".
    # An open/unfinished path is not protective WIP.
    selection_wip = bool(_SELECTION_PRESENT_RE.search(blob)) and not path_incomplete
    empty = bool(_EMPTY_SURFACE_RE.search(blob)) and not selection_wip
    mismatch, why = goal_look_mismatch(user_goal, blob)
    goal_ok = _look_confirms_goal(user_goal, blob)
    if goal_ok:
        state.pop("chat_shot_verify_needed", None)
        state.pop("desk_surface_incomplete", None)
        return None
    # Closed path without committed fill/stroke colours still needs a fix.
    needs_fix = bool(empty or mismatch or path_incomplete or path_ready)
    if not needs_fix:
        return None
    state["desk_surface_incomplete"] = True
    state["chat_shot_verify_needed"] = True
    # Block another stroke until a keyboard/menu chord — but not while a
    # show_in_chat capture is still undelivered (paste owns that window).
    if not state.get("chat_shot_pending"):
        state["spin_stroke_gated"] = True
        # Escape hatch must stay open: clear key/click floods so menus work.
        sent = state.setdefault("approach_sent", {})
        _clear_key_spin(state, sent)
        _clear_click_spin(state, sent)
    if state.get("approach_steered_turn"):
        return None
    state["approach_steered_turn"] = True
    if path_ready:
        return _DESK_PATH_READY_STEER
    # Prefer the path-close/fill/stroke recipe when the look shows an open
    # path (and usually Fill Path / Stroke Path chrome).
    if path_incomplete or (
        why == "shape" and _PATH_ACTIONS_VISIBLE_RE.search(blob)
    ):
        return _DESK_PATH_INCOMPLETE_STEER
    colors, shapes = _tokenize_goal(user_goal)
    if shapes and _WRONG_FILL_TOOL_RE.search(blob):
        return _DESK_WRONG_FILL_TOOL_STEER
    if mismatch and not empty:
        return _DESK_MISMATCH_STEER
    return _DESK_INCOMPLETE_STEER


def _look_confirms_goal(user_goal: str, look_blob: str) -> bool:
    """True when look affirms requested colour/shape tokens (or none asked)."""
    colors, shapes = _tokenize_goal(user_goal)
    if not colors and not shapes:
        return True
    blob = str(look_blob or "").lower()
    if not blob.strip():
        return False
    for canon in shapes:
        syns = _GOAL_SHAPE_GROUPS.get(canon, frozenset({canon}))
        if not _look_mentions_shape(blob, syns):
            return False
    for color in colors:
        if not re.search(rf"\b{re.escape(color)}\b", blob):
            return False
    return True

_SECRET_REFORMULATE_MAX = 2

# Per-bot counters / follow-up flags (survive across close_assistant → settle → new run).
_secret_reformulate_counts: dict[str, int] = {}

_pending_secret_reformulate: dict[str, bool] = {}

def _maybe_reformulate_secret_leak(
    bot: str,
    msg_id: str,
    content: str,
    *,
    state: dict[str, Any],
    home: Path | None,
    meta: dict[str, Any],
) -> bool:
    """If content has a vault secret: notice + hide leak + queue reformulation run."""
    try:
        from autonomous.services import vault as vault_svc

        if not vault_svc.text_contains_vault_secret(content, home=home):
            # Clean reply — reset leak counter for this bot.
            _secret_reformulate_counts.pop(bot, None)
            return False
    except Exception:
        log.exception("secret leak check failed for %s", bot)
        return False

    count = int(_secret_reformulate_counts.get(bot, 0))
    if count >= _SECRET_REFORMULATE_MAX:
        safe, _ = vault_svc.scrub_secrets(content, home=home, placeholder="")
        fallback = (
            safe.strip()
            or (
                "Je ne peux pas afficher de secret. "
                "Dis seulement si l’auth a échoué ou réussi, sans citer le secret, "
                "et propose de mettre à jour le coffre si besoin."
            )
        )
        chat_svc.finalize_assistant(bot, msg_id, fallback, home=home, meta=meta)
        _secret_reformulate_counts.pop(bot, None)
        _pending_secret_reformulate.pop(bot, None)
        state["msg_id"] = None
        state["content"] = ""
        return True

    _secret_reformulate_counts[bot] = count + 1
    # Hide the leaky assistant text from the thread.
    chat_svc.finalize_assistant(
        bot,
        msg_id,
        "",
        home=home,
        meta={
            **meta,
            "hidden_prompt": True,
            "secret_leak": True,
            "streaming": False,
        },
    )
    # Visible notice in the conversation (short — then a clean reply follows).
    try:
        chat_svc.create_message(
            bot,
            "Attention : un secret a été transmis à votre fournisseur LLM. "
            "Changez-le si besoin. Sur Autonomous, la réponse a été bloquée "
            "et n’est pas conservée telle quelle dans l’historique.",
            role="system",
            meta={"kind": "secret_provider_alert"},
            home=home,
        )
    except Exception:
        log.exception("secret leak notice failed for %s", bot)

    state["msg_id"] = None
    state["content"] = ""
    # Kick a dedicated reformulation run after this Pi turn settles.
    _pending_secret_reformulate[bot] = True
    state["pending_secret_reformulate"] = True
    return True

def _kick_secret_reformulate_run(bot: str, home: Path | None) -> None:
    """Start a follow-up Pi run that only asks for a clean reformulation."""
    import time

    time.sleep(0.35)
    try:
        if not _pending_secret_reformulate.pop(bot, None):
            return
        # Still busy / waiting → try again shortly once.
        row = bots_svc.get_bot(bot, home=home)
        if (row.get("status") or "") in ("busy", "waiting"):
            _pending_secret_reformulate[bot] = True
            time.sleep(1.0)
            if (bots_svc.get_bot(bot, home=home).get("status") or "") in (
                "busy",
                "waiting",
            ):
                log.warning(
                    "secret reformulate deferred — bot %s still busy", bot
                )
                return
            if not _pending_secret_reformulate.pop(bot, None):
                return
        from autonomous.services.agent.lifecycle import get_agent
        get_agent(
            str(settings_svc.get("agent_backend", home=home, default="pi") or "pi"),
            home=home,
        ).start_run(bot, _SECRET_REFORMULATE_STEER, home=home)
    except Exception:
        log.exception("secret reformulate run failed for %s", bot)


def _kick_finish_after_abort_run(bot: str, home: Path | None) -> None:
    """After a spin / screenshot-no-reply abort: one short answer, no look loop."""
    import time

    time.sleep(0.45)
    try:
        row = bots_svc.get_bot(bot, home=home)
        if (row.get("status") or "") in ("busy", "waiting"):
            time.sleep(1.2)
            if (bots_svc.get_bot(bot, home=home).get("status") or "") in (
                "busy",
                "waiting",
            ):
                log.warning("finish-after-abort deferred — bot %s still busy", bot)
                return
        from autonomous.services.agent.lifecycle import get_agent

        get_agent(
            str(settings_svc.get("agent_backend", home=home, default="pi") or "pi"),
            home=home,
        ).start_run(bot, _FINISH_AFTER_ABORT_STEER, home=home)
    except Exception:
        log.exception("finish-after-abort run failed for %s", bot)


def _kick_chat_shot_deliver_run(bot: str, home: Path | None) -> None:
    """After settle with an undelivered show_in_chat shot: one paste-only follow-up."""
    import time

    time.sleep(0.45)
    try:
        row = bots_svc.get_bot(bot, home=home)
        if (row.get("status") or "") in ("busy", "waiting"):
            time.sleep(1.2)
            if (bots_svc.get_bot(bot, home=home).get("status") or "") in (
                "busy",
                "waiting",
            ):
                log.warning("chat-shot-deliver deferred — bot %s still busy", bot)
                return
        from autonomous.services.agent.lifecycle import get_agent

        get_agent(
            str(settings_svc.get("agent_backend", home=home, default="pi") or "pi"),
            home=home,
        ).start_run(bot, _CHAT_SHOT_DELIVER_STEER, home=home)
    except Exception:
        log.exception("chat-shot-deliver run failed for %s", bot)
