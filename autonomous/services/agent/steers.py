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
    "Change the order of steps or the gesture on the same surface "
    "(menus, keyboard chords, one pointer action). On the desktop: stay on "
    "the open app and verify with one look — do not hop to another packaged "
    "app of the same kind yet. In one sentence, tell the user what failed "
    "and what you try next. Do not ask permission to switch."
)

_APPROACH_LAST_STEER = (
    "APPROACH — {what} has now failed {n} times in a row.\n"
    "Make ONE inventive attempt that still obeys every rule: no host shell, no "
    "leaked secret, no invented URL, no tooling installed to get around a "
    "website, no reload loop (installing ordinary software in your own VM is "
    "fine). If that fails too, stop and report exactly what you tried and "
    "what you saw."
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

_APPROACH_SPIN_LAST_STEER = (
    "APPROACH — screen reading ({what}) has now run {n} times.\n"
    "Do NOT call vm_look or vm_ground again this turn. "
    "Stay on the current app: one menu/keyboard chord or pointer action, then "
    "verify with ONE look when a stroke lands. Hop once to another packaged "
    "desktop app of the same kind only if a verifying look already showed this "
    "window is truly unusable — then take ONE screenshot and continue (do not "
    "stop early; do not hop again). In one sentence say what you change."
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
    "vm_look. Do not hop apps."
)

# Shell spin reuses the look thresholds. Pointer-synthesis always counts;
# after the desk GUI is active, ordinary shells (grep/source dives) count too.
_APPROACH_SHELL_SPIN_STEER = (
    "APPROACH — shell use ({what}) ran {n} times without "
    "vm_type or a real vm_drag.\n"
    "Stop diving the shell (source greps, which/apt search, package dives, "
    "xdotool). Do not discover GUI apps via the shell — use the desktop menu "
    "or an already-open window. Focus if needed (wmctrl -a), then vm_drag or "
    "vm_type on the task surface. In one sentence, tell the user what you "
    "change. Do not ask permission."
)

_APPROACH_SHELL_SPIN_LAST_STEER = (
    "APPROACH — shell use ({what}) has now run {n} times.\n"
    "Do NOT call vm_terminal_exec again this turn except wmctrl -a to focus. "
    "Use vm_type or one real vm_drag on the task surface, then ONE vm_look. "
    "In one sentence say what you change."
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
    "vm_drag or vm_type once. Verify with ONE vm_look. Do not hop apps."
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
_SHELL_SPIN_WHAT_DESK = "vm_terminal_exec on the desktop task"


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
            # Focusing a window (`wmctrl -a`) is not pointer synthesis.
            return not _wmctrl_activates_only(tokens[index + 1 :])
        return base in _POINTER_BINS
    return False


# Short options that only change how `wmctrl -a` names the window.
_WMCTRL_ACTIVATE_MODIFIERS = frozenset({"i", "x", "F", "v"})


def _wmctrl_activates_only(args: list[str]) -> bool:
    """True when this wmctrl argv only activates a window (`-a`)."""
    saw_activate = False
    index = 0
    n = len(args)
    while index < n:
        token = args[index]
        if token == "--":
            return saw_activate
        if token.startswith("--"):
            return False
        if token.startswith("-") and len(token) > 1:
            flags = token[1:]
            for flag in flags:
                if flag == "a":
                    saw_activate = True
                elif flag not in _WMCTRL_ACTIVATE_MODIFIERS:
                    return False
            index += 1
            if "a" in flags and index < n and not args[index].startswith("-"):
                index += 1
            continue
        index += 1
    return saw_activate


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

    ``wmctrl -a`` (focus a window) does not count. ``echo`` / ``apt-get``
    arguments and ``command -v`` checks do not count. ``bash -c``, ``sudo``,
    ``env``, ``timeout``, and ``$(…)`` do when the inner command does.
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
# Pure window focus must stay available under the desk-shell soft-gate.
_WMCTRL_FOCUS_RE = re.compile(
    r"^\s*(?:DISPLAY=\S+\s+)?wmctrl\s+-a\b[^\n;&|]*\s*$",
    re.IGNORECASE,
)
# Window list (not focus) is fine; discovery hunts are not.
_WMCTRL_LIST_RE = re.compile(
    r"^\s*(?:DISPLAY=\S+\s+)?wmctrl\s+-[lpxG]+\b[^\n;&|]*\s*$",
    re.IGNORECASE,
)

# Once the desk GUI is active, refuse shell hunts for another GUI binary
# (which / apt search / find / greps of app paths). Launch already happened.
_GUI_APP_DISCOVERY_RE = re.compile(
    r"(?:"
    r"\b(?:which|whereis)\b|"
    r"\bcommand\s+-v\b|"
    r"\btype\s+(?:-a\s+)?[A-Za-z0-9_./+-]+|"
    r"\bapt(?:-cache|itude)?\s+search\b|"
    r"\b(?:dpkg|rpm)\s+-(?:L|S|ql)\b|"
    r"\bpacman\s+-Ql\b|"
    r"\bfind\b[^\n;|&]{0,160}?(?:/usr|/opt|/bin|/sbin|\.desktop\b)|"
    r"\b(?:grep|rg|ag|ack)\b[^\n;|&]{0,200}?"
    r"(?:/usr/(?:bin|share/applications|lib|local)|"
    r"\.desktop\b|bin/[A-Za-z0-9_.+-]+)"
    r")",
    re.IGNORECASE,
)

_GUI_APP_DISCOVERY_REFUSAL = (
    "HOST — do not discover GUI apps via the shell during a pointer/desktop "
    "session (which, command -v, apt search, find, binary/path greps). "
    "Use the desktop application menu or an already-open window "
    "(wmctrl -a / wmctrl -l). Finish with vm_ground → vm_click / vm_drag / "
    "vm_type / vm_key on the open app."
)

# Too many tools before the first real canvas/document stroke on a desk task.
_PRE_STROKE_STEER_AT = 12
_APPROACH_PRE_STROKE_STEER = (
    "APPROACH — {n} tools ran on this desktop task before a real stroke "
    "or typed text.\n"
    "Stop exploring. Stay on the open app: pick the needed control "
    "(for drawing/editing prefer the shape tool — ellipse/oval/… — and colour), "
    "ONE vm_drag on the canvas/document, then ONE vm_look to verify. "
    "Do not hop apps or discover apps via the shell."
)


def command_has_setsid_launch(command: str) -> bool:
    """True when the shell string starts a desktop app via ``setsid``."""
    return bool(_SETSID_LAUNCH_RE.search(str(command or "")))


def command_is_window_focus_only(command: str) -> bool:
    """True when the shell only focuses a window (``wmctrl -a``)."""
    text = str(command or "").strip()
    if not text:
        return False
    # Single focus, or a short chain of focus-only calls.
    parts = re.split(r"\s*(?:&&|;)\s*", text)
    return bool(parts) and all(_WMCTRL_FOCUS_RE.match(p or "") for p in parts)


def command_is_window_list_only(command: str) -> bool:
    """True when the shell only lists windows (``wmctrl -l`` / ``-lp``…)."""
    text = str(command or "").strip()
    if not text:
        return False
    parts = re.split(r"\s*(?:&&|;)\s*", text)
    return bool(parts) and all(
        _WMCTRL_FOCUS_RE.match(p or "") or _WMCTRL_LIST_RE.match(p or "")
        for p in parts
    )


def command_is_gui_app_discovery(command: str) -> bool:
    """True when the shell hunts for GUI binaries/packages (not focus/list)."""
    text = str(command or "").strip()
    if not text:
        return False
    if command_is_window_focus_only(text) or command_is_window_list_only(text):
        return False
    return bool(_GUI_APP_DISCOVERY_RE.search(text))


def gui_app_discovery_refusal(
    command: str, *, desk_gui_active: bool
) -> str | None:
    """Refuse GUI-app discovery shells once a desktop pointer session is live."""
    if not desk_gui_active:
        return None
    if not command_is_gui_app_discovery(command):
        return None
    return _GUI_APP_DISCOVERY_REFUSAL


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


def _clear_key_spin(state: dict[str, Any], sent: dict[str, int]) -> None:
    state["spin_key_count"] = 0
    sent.pop("spin:key", None)
    state["spin_key_gated"] = False


def _clear_click_spin(state: dict[str, Any], sent: dict[str, int]) -> None:
    state["spin_click_count"] = 0
    sent.pop("spin:click", None)
    state["spin_click_gated"] = False


def _note_key_spin(state: dict[str, Any], sent: dict[str, int]) -> str | None:
    """Advance the keyboard flood streak; soft-gate further keys at LAST."""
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
    """Advance the toolbar-click flood streak; soft-gate further clicks at LAST."""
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


def _note_pre_stroke_tool(
    state: dict[str, Any], sent: dict[str, int], tool_name: str
) -> str | None:
    """Steer once when many tools run before the first real desk stroke."""
    if not state.get("desk_gui_active"):
        return None
    if state.get("spin_had_stroke"):
        return None
    if tool_name in ("vm_desk_status", "vm_request_desk", "react"):
        return None
    n = int(state.get("spin_pre_stroke_tools") or 0) + 1
    state["spin_pre_stroke_tools"] = n
    if n < _PRE_STROKE_STEER_AT:
        return None
    if int(sent.get("spin:pre_stroke", 0) or 0) >= 1:
        return None
    if state.get("approach_steered_turn"):
        return None
    sent["spin:pre_stroke"] = 1
    state["approach_steered_turn"] = True
    return _APPROACH_PRE_STROKE_STEER.format(n=n)


def _mark_had_stroke(state: dict[str, Any]) -> None:
    state["spin_had_stroke"] = True
    state["spin_pre_stroke_tools"] = 0


def _note_pointer_shell(state: dict[str, Any], args: dict[str, Any] | None) -> bool:
    """Count pointer-synth shells always; any shell once the desk GUI is active.

    Focus-only ``wmctrl -a`` never counts — it is the allowed way to refocus
    under the soft-gate. Pure echo batches with no desk GUI stay uncounted
    (tool-echo-250).
    """
    command = str((args or {}).get("command") or "")
    if command_is_window_focus_only(command):
        return False
    is_pointer = _command_invokes_pointer_synth(command)
    desk = bool(state.get("desk_gui_active"))
    if not is_pointer and not desk:
        return False
    # Soft-gate streak covers desk greps + pointer synth. Abort total stays
    # pointer-synth only so look+echo interlacing cannot trip the ceiling.
    state["spin_shell_count"] = int(state.get("spin_shell_count") or 0) + 1
    if is_pointer:
        state["spin_shell_total"] = int(state.get("spin_shell_total") or 0) + 1
    return True


def _shell_spin_what(state: dict[str, Any]) -> str:
    if state.get("desk_gui_active"):
        return _SHELL_SPIN_WHAT_DESK
    return _SHELL_SPIN_WHAT_POINTER


def _shell_spin_steer(state: dict[str, Any], sent: dict[str, int]) -> str | None:
    if state.get("approach_steered_turn"):
        return None
    streak = int(state.get("spin_shell_count") or 0)
    last_sent = int(sent.get("spin:shell", 0) or 0)
    what = _shell_spin_what(state)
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
                return _APPROACH_SPIN_LAST_STEER.format(
                    what="vm_look/vm_ground", n=spin_n
                )
            if spin_n >= _SPIN_SWITCH_AT and last_sent < 1:
                sent["spin:look"] = 1
                state["approach_steered_turn"] = True
                return _APPROACH_SPIN_STEER.format(
                    what="vm_look/vm_ground", n=spin_n
                )
            return _note_pre_stroke_tool(state, sent, tool_name)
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
            else:
                state["spin_vision_gated"] = False
                state["spin_vision_verify_pending"] = False
            # A real stroke/type means the current app is workable — reset hop.
            _clear_hop_budget(state, sent)
            _mark_had_stroke(state)
            # Stroke / type clears keyboard and toolbar-click floods; looks do not.
            _clear_key_spin(state, sent)
            _clear_click_spin(state, sent)
            # Real progress also ends a shell soft-gate.
            _clear_shell_spin_streak(state, sent)
        # Without a prior desk GUI, click/key still clear a pointer-shell
        # streak. Once the desk was already active, only type / real drag
        # reopen shells (toolbar clicks must not wash a grep soft-gate).
        elif tool_name in _SHELL_SPIN_PROGRESS_CLICK_KEY and not desk_was_active:
            _clear_shell_spin_streak(state, sent)
        if tool_name == "vm_key":
            key_steer = _note_key_spin(state, sent)
            if key_steer:
                return key_steer
            return _note_pre_stroke_tool(state, sent, tool_name)
        if tool_name == "vm_click":
            click_steer = _note_click_spin(state, sent)
            if click_steer:
                return click_steer
            return _note_pre_stroke_tool(state, sent, tool_name)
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
            return _note_pre_stroke_tool(state, sent, tool_name)
        if tool_name in _SPIN_TOOLS or tool_name in _DESK_GUI_TOOLS:
            return _note_pre_stroke_tool(state, sent, tool_name)
        return None
    # Failures of look/ground still advance the spin streak (failed reads
    # are the same loop). Other tool failures keep the look count.
    # A shell between looks must not clear either total.
    if tool_name in _SPIN_TOOLS:
        spin_n = int(state.get("spin_look_count") or 0) + 1
        state["spin_look_count"] = spin_n
        state["spin_look_total"] = int(state.get("spin_look_total") or 0) + 1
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
