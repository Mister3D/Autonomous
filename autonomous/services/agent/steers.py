from __future__ import annotations

import logging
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
    "user what failed and what you try next. Do not ask permission to switch."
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
# Only these successes count as real GUI progress (clear the look streak).
# Shell / click / screenshot between looks must NOT reset — models often
# interleave `vm_terminal_exec` (xdotool, wmctrl…) and never trip the spin.
_SPIN_PROGRESS_TOOLS = frozenset(
    {
        "vm_type",
        "vm_key",
        "vm_hotkey",
        "vm_clipboard_paste",
        "vm_drag",
    }
)
_SPIN_SWITCH_AT = 8
_SPIN_LAST_AT = 16
# Absolute look/ground count for this run (typing does not clear it). Past
# this, the host aborts so a look loop cannot keep the bot busy forever.
_SPIN_ABORT_AT = 40

_APPROACH_SPIN_STEER = (
    "APPROACH — screen reading ({what}) ran {n} times without finishing the task.\n"
    "Stop another look/ground cycle. Prefer keyboard, menus, typing values, or a "
    "different tool. In one sentence, tell the user what you change. "
    "Do not ask permission."
)

_APPROACH_SPIN_LAST_STEER = (
    "APPROACH — screen reading ({what}) has now run {n} times with no typing progress.\n"
    "Do NOT call vm_look or vm_ground again this turn. Prefer keyboard shortcuts or "
    "menus to act, type what you need, then take ONE screenshot and answer the "
    "user. In one sentence say what you change."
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
        # …but a long vision/read streak without typing progress is a spin loop.
        if tool_name in _SPIN_TOOLS:
            spin_n = int(state.get("spin_look_count") or 0) + 1
            state["spin_look_count"] = spin_n
            state["spin_look_total"] = int(state.get("spin_look_total") or 0) + 1
            if state.get("approach_steered_turn"):
                return None
            last_sent = int(sent.get("spin:look", 0) or 0)
            if spin_n >= _SPIN_LAST_AT and last_sent < 2:
                sent["spin:look"] = 2
                state["approach_steered_turn"] = True
                return _APPROACH_SPIN_LAST_STEER.format(
                    what="vm_look/vm_ground", n=spin_n
                )
            if spin_n >= _SPIN_SWITCH_AT and last_sent < 1:
                sent["spin:look"] = 1
                state["approach_steered_turn"] = True
                return _APPROACH_SPIN_STEER.format(
                    what="vm_look/vm_ground", n=spin_n
                )
            return None
        if tool_name in _SPIN_PROGRESS_TOOLS:
            state["spin_look_count"] = 0
            sent.pop("spin:look", None)
        return None
    # Failures of look/ground still advance the spin streak (failed reads
    # are the same loop). Other tool failures keep the look count.
    if tool_name in _SPIN_TOOLS:
        spin_n = int(state.get("spin_look_count") or 0) + 1
        state["spin_look_count"] = spin_n
        state["spin_look_total"] = int(state.get("spin_look_total") or 0) + 1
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
        return None
    sent[key] = level + 1
    state["approach_steered_turn"] = True
    template = _APPROACH_SWITCH_STEER if level == 0 else _APPROACH_LAST_STEER
    return template.format(what=what, n=count)


def spin_should_abort(state: dict[str, Any]) -> bool:
    """True when look/ground total for this run exceeds the hard ceiling."""
    return int(state.get("spin_look_total") or 0) >= _SPIN_ABORT_AT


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
