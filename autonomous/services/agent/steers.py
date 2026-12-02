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

_THROUGHPUT_BATCH_STEER = (
    "THROUGHPUT — you have been issuing many independent short shell tool "
    "calls one model turn at a time. That is too slow.\n"
    "For every remaining command whose arguments you already know, emit them "
    "NOW in one response: each command is still its own vm_terminal_exec "
    "call (never invent a bash/shell tool), and include batch_sequential "
    "once so they run one after another without a model turn between each. "
    "A large pack (tens of calls when safe) is expected — not two or three. "
    "\"One command per tool call\" still means many tool calls in this same "
    "response. Fill up to the next GUARD review (or the end of the task). "
    "Do not narrate between them."
)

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
        streaks.pop(key, None)
        sent.pop(key, None)
        return None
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
