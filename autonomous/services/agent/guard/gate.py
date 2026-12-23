from __future__ import annotations

import logging
import re
import threading
from pathlib import Path
from typing import Any

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services import settings as settings_svc
from autonomous.services.agent.guard.phase import GuardPhase, apply_guard_phase
from autonomous.services.agent.guard.persist import (
    clear_guard_phase,
    save_guard_phase,
)
from autonomous.services.agent.slot import mark_silent_abort
from autonomous.services.pi_rpc import MANAGER

log = logging.getLogger("autonomous.agent")

def _resolve_action_limit(bot_row: dict[str, Any], *, home: Path | None) -> int:
    """Hard stop: tools since last user/webhook/cron. bot.guard → settings → 1000."""
    guard = bot_row.get("guard") if isinstance(bot_row.get("guard"), dict) else {}
    raw = guard.get("max_actions")
    if raw is None:
        raw = settings_svc.get("guard.max_actions", home=home, default=1000)
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        limit = 1000
    return max(1, min(100_000, limit))

def _resolve_review_every(bot_row: dict[str, Any], *, home: Path | None) -> int:
    """Ask the LLM to self-check every N tools (0 = disabled). Default 250.

    100 was too chatty on long legitimate tool batches (shell packs, GUI
    work): each review aborts queued tools and forces a GUARD:CONTINUE turn.
    """
    guard = bot_row.get("guard") if isinstance(bot_row.get("guard"), dict) else {}
    raw = guard.get("review_every")
    if raw is None:
        raw = settings_svc.get("guard.review_every", home=home, default=250)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 250
    return max(0, min(100_000, n))

def _wants_guard_stop(text: str) -> bool:
    if not text:
        return False
    return bool(re.search(r"\bGUARD\s*:\s*STOP\b", text, flags=re.IGNORECASE))

def _wants_guard_continue(text: str) -> bool:
    if not text:
        return False
    return bool(re.search(r"\bGUARD\s*:\s*CONTINUE\b", text, flags=re.IGNORECASE))

def _wants_guard_token(text: str) -> bool:
    return _wants_guard_continue(text) or _wants_guard_stop(text)

# bot → {count, limit, review_every} while a blocking review follow-up is due.
_pending_guard_gate: dict[str, dict[str, int]] = {}

# bot → info for the next start_run that must open in gate-only mode (block all tools).
_guard_gate_run_mode: dict[str, dict[str, int]] = {}

_pending_guard_gate_lock = threading.Lock()

def _queue_pending_guard_gate(
    bot: str, *, count: int, limit: int, review_every: int
) -> None:
    with _pending_guard_gate_lock:
        _pending_guard_gate[bot] = {
            "count": int(count),
            "limit": int(limit),
            "review_every": int(review_every),
        }

def _clear_pending_guard_gate(bot: str) -> None:
    with _pending_guard_gate_lock:
        _pending_guard_gate.pop(bot, None)
        _guard_gate_run_mode.pop(bot, None)

def _pop_pending_guard_gate(bot: str) -> dict[str, int] | None:
    with _pending_guard_gate_lock:
        return _pending_guard_gate.pop(bot, None)

def _take_guard_gate_run_mode(bot: str) -> dict[str, int] | None:
    with _pending_guard_gate_lock:
        return _guard_gate_run_mode.pop(bot, None)

def _arm_guard_gate_run_mode(bot: str, info: dict[str, int]) -> None:
    with _pending_guard_gate_lock:
        _guard_gate_run_mode[bot] = dict(info)
    save_guard_phase(
        bot,
        GuardPhase.GATE_ONLY,
        home=None,
        count=int(info.get("count") or 0),
        limit=int(info.get("limit") or 1000),
        review_every=int(info.get("review_every") or 0),
    )

def _release_guard_gate(
    bot: str,
    *,
    state: dict[str, Any],
    from_continue: bool = False,
    home: Path | None = None,
) -> None:
    """Allow tools again after GUARD:CONTINUE / STOP (STOP still aborts separately)."""
    # CONTINUE always arms a task resume. If more tools run in this same turn,
    # tool_execution_start clears the flag. If the turn settles with no further
    # tools (common after a mid-batch gate abort), settle kicks the resume run.
    if from_continue:
        state["guard_resume_task"] = True
        # Same-turn CONTINUE never sees the separate resume prompt — remind once
        # that gate-aborted tools did not run.
        if not state.get("guard_continue_steered"):
            state["guard_continue_steered"] = True
            # Off the Pi event thread — sync steer deadlocks the stdout reader.
            import threading

            def _steer() -> None:
                try:
                    MANAGER.steer(bot, _GUARD_CONTINUE_STEER)
                except Exception:
                    log.exception("guard continue steer failed for %s", bot)

            threading.Thread(
                target=_steer, name=f"guard-steer-{bot}", daemon=True
            ).start()
    state["guard_gate"] = None
    state["guard_gate_count"] = None
    state["guard_tools_blocked"] = False
    state["guard_gate_violation"] = False
    if from_continue:
        apply_guard_phase(state, GuardPhase.RESUME_TASK)
        save_guard_phase(
            bot,
            GuardPhase.RESUME_TASK,
            home=home,
            count=int(state.get("action_count") or 0),
            limit=int(state.get("action_limit") or 1000),
            review_every=int(state.get("review_every") or 0),
        )
    else:
        apply_guard_phase(state, GuardPhase.OFF)
        clear_guard_phase(bot, home=home)
    _clear_pending_guard_gate(bot)

def _queue_guard_gate_followup(bot: str, *, state: dict[str, Any]) -> None:
    """Arm the CONTINUE/STOP follow-up so a settle race cannot drop it."""
    try:
        _queue_pending_guard_gate(
            bot,
            count=int(
                state.get("guard_gate_count") or state.get("action_count") or 0
            ),
            limit=int(state.get("action_limit") or 1000),
            review_every=int(state.get("review_every") or 0),
        )
    except Exception:
        log.exception("queue pending guard gate failed for %s", bot)

def _open_deferred_review(
    bot: str,
    *,
    state: dict[str, Any],
    home: Path | None,
) -> None:
    """Fire the review after the current tool pack has finished (or settled).

    Crossing ``review_every`` mid-lot only sets ``review_due_count``; the card and
    blocking gate open here so parallel siblings are not cut off, and so no tool
    cards appear between the review card and ``GUARD:CONTINUE``.
    """
    due = state.pop("review_due_count", None)
    if due is None:
        return
    if state.get("guard_gate") == "awaiting":
        return
    count = int(state.get("action_count") or due)
    limit = int(state.get("action_limit") or 1000)
    review_every = int(state.get("review_every") or 0)
    if _review_milestone_already_posted(bot, count=count, home=home):
        return
    _steer_progress_review(
        bot,
        count=count,
        limit=limit,
        review_every=review_every,
        home=home,
    )
    state["guard_gate"] = "awaiting"
    state["guard_gate_count"] = count
    state["guard_gate_violation"] = False
    state["guard_continue_steered"] = False
    apply_guard_phase(state, GuardPhase.AWAITING_TOKEN)
    save_guard_phase(
        bot,
        GuardPhase.AWAITING_TOKEN,
        home=home,
        count=count,
        limit=limit,
        review_every=review_every,
    )
    _queue_guard_gate_followup(bot, state=state)

def _block_tools_for_guard_gate(
    bot: str,
    *,
    state: dict[str, Any],
    home: Path | None,
) -> None:
    """Abort the run when the model calls tools while the review gate is closed.

    No chat card — the review card already signals the gate; a follow-up run asks
    for GUARD:CONTINUE / STOP quietly.
    """
    # Undo the increment — the tool did not actually run.
    try:
        state["action_count"] = max(0, int(state.get("action_count") or 1) - 1)
    except Exception:
        pass
    state["guard_gate_violation"] = True
    state["aborted"] = True
    _queue_guard_gate_followup(bot, state=state)
    mark_silent_abort(bot)
    try:
        MANAGER.abort(bot)
    except Exception:
        pass
    state["settled"].set()
    del home  # reserved (cards intentionally omitted)

# After CONTINUE the token becomes a centred card; the rest is the only
# user-facing line until the next mid-run bubble. Ask for that line.
_GUARD_CONTINUE_STATUS = (
    "After GUARD:CONTINUE, write one or two short sentences for the user, in "
    "the user's language, saying what you are doing right now. Do not mention "
    "the guard token in that text. Then resume tools."
)

_GUARD_GATE_RETRY_STEER = (
    "GUARD RAIL still open. Do NOT call tools. "
    "Reply with GUARD:CONTINUE (then a short user-facing status, then resume) "
    "or GUARD:STOP (and stop). Nothing else before that token. "
    + _GUARD_CONTINUE_STATUS
)

_GUARD_GATE_RUN_PROMPT = (
    "GUARD RAIL checkpoint — mandatory. You reached a review milestone and tried "
    "to keep calling tools without answering.\n"
    "You have used about {count} tool calls since the last user / webhook / cron "
    "(hard limit {limit}; reviews every {review_every}).\n"
    "Do NOT call any tools yet.\n"
    "Reply with exactly one of:\n"
    "GUARD:CONTINUE — you are progressing and will resume the task right after\n"
    "GUARD:STOP — you should stop now\n"
    "Nothing else before that token.\n"
    "If you choose CONTINUE, put the token first. "
    + _GUARD_CONTINUE_STATUS
    + " Large sequential batches with batch_sequential are fine when arguments "
    "are already known. Queued tools aborted by this gate DID NOT RUN — resume "
    "from the first missing successful result; do not skip ahead; do not STOP "
    "until the user task is truly done."
)

def _steer_progress_review(
    bot: str,
    *,
    count: int,
    limit: int,
    review_every: int,
    home: Path | None,
) -> None:
    """Steer Pi: blocking review — no more tools until GUARD:CONTINUE|STOP."""
    remaining = max(0, limit - count)
    steer_msg = (
        f"GUARD RAIL checkpoint (BLOCKING): you have used {count} tool calls since "
        f"the last user message / webhook / cron (hard limit {limit}, "
        f"~{remaining} left). Reviews fire every {review_every} tools.\n"
        "Do NOT call any more tools until you answer.\n"
        "Any further tools still queued in this turn will be aborted and will "
        "NOT run — after CONTINUE, resume from the first step without a "
        "successful result (do not skip).\n"
        "Reply with exactly one of:\n"
        "GUARD:CONTINUE — still progressing; then take the next useful step\n"
        "GUARD:STOP — stop now, no more tools\n"
        "Nothing else before that token. "
        + _GUARD_CONTINUE_STATUS
        + " Resume tools in the same turn when you can (sequential batches OK "
        "if args are known; size packs to the next review boundary)."
    )
    try:
        chat_svc.create_message(
            bot,
            (
                f"🧭 Garde-fou : revue à {count} actions "
                f"(limite {limit}, depuis le dernier message user / webhook / cron)."
            ),
            role="system",
            meta={
                "kind": "guard",
                "review": True,
                "action_count": count,
                "max_actions": limit,
                "review_every": review_every,
            },
            home=home,
        )
    except Exception:
        log.exception("guard review chat card failed for %s", bot)
    try:
        MANAGER.steer(bot, steer_msg)
    except Exception:
        log.exception("guard review steer failed for %s", bot)

_GUARD_RESUME_PROMPT = (
    "GUARD:CONTINUE accepted. Tools aborted by the gate DID NOT RUN. Resume "
    "from the first step without a successful result; do not invent completed "
    "work. Prefer large batch_sequential packs sized to the next review. "
    "If the CONTINUE reply had no user-facing status, write one or two short "
    "sentences in the user's language about the current step before the next "
    "tools."
)

_GUARD_CONTINUE_STEER = (
    "CONTINUE accepted. Gate-aborted tools DID NOT RUN — resume from the first "
    "missing successful result; batch_sequential OK up to the next review. "
    "If you have not already told the user what you are doing, write one or "
    "two short sentences in the user's language about the current step before "
    "the next tools."
)

# bot → last successful shell command string (survives mid-batch gate abort).
_last_done_shell: dict[str, str] = {}

def _remember_done_shell(bot: str, command: str) -> None:
    cmd = str(command or "").strip()
    if cmd:
        _last_done_shell[bot] = cmd

def _guard_resume_prompt_for(bot: str, *, home: Path | None = None) -> str:
    del home  # reserved for callers; resume text is host-local for now
    parts = [_GUARD_RESUME_PROMPT]
    last = _last_done_shell.get(bot) or ""
    if last:
        parts.append(
            f"Last successful shell command was: {last!r}. Continue with the next "
            "required command after that (retry it only if it has no successful "
            "result)."
        )
    return "\n".join(parts)

def _kick_guard_resume_run(bot: str, home: Path | None) -> None:
    """Resume the task after CONTINUE landed on an already-aborted gate turn."""
    import time

    time.sleep(0.35)
    try:
        row = bots_svc.get_bot(bot, home=home)
        if (row.get("status") or "") in ("busy", "waiting"):
            time.sleep(1.0)
            if (bots_svc.get_bot(bot, home=home).get("status") or "") in (
                "busy",
                "waiting",
            ):
                log.warning("guard resume deferred — bot %s still busy", bot)
                return
        from autonomous.services.agent.lifecycle import get_agent
        get_agent(
            str(settings_svc.get("agent_backend", home=home, default="pi") or "pi"),
            home=home,
        ).start_run(bot, _guard_resume_prompt_for(bot, home=home), home=home)
    except Exception:
        log.exception("guard resume run failed for %s", bot)

def _kick_guard_gate_run(bot: str, home: Path | None) -> None:
    """Follow-up run that only accepts GUARD:CONTINUE / STOP before tools resume."""
    import time

    time.sleep(0.35)
    info = _pop_pending_guard_gate(bot)
    if not info:
        return
    try:
        row = bots_svc.get_bot(bot, home=home)
        if (row.get("status") or "") in ("busy", "waiting"):
            _queue_pending_guard_gate(
                bot,
                count=info["count"],
                limit=info["limit"],
                review_every=info["review_every"],
            )
            time.sleep(1.0)
            if (bots_svc.get_bot(bot, home=home).get("status") or "") in (
                "busy",
                "waiting",
            ):
                log.warning("guard gate deferred — bot %s still busy", bot)
                return
            info = _pop_pending_guard_gate(bot) or info
        # Mark the next start_run as a gate-only turn (all tools blocked until CONTINUE).
        _arm_guard_gate_run_mode(bot, info)
        prompt = _GUARD_GATE_RUN_PROMPT.format(
            count=info["count"],
            limit=info["limit"],
            review_every=info["review_every"] or "?",
        )
        from autonomous.services.agent.lifecycle import get_agent
        get_agent(
            str(settings_svc.get("agent_backend", home=home, default="pi") or "pi"),
            home=home,
        ).start_run(bot, prompt, home=home)
    except Exception:
        log.exception("guard gate run failed for %s", bot)
        _clear_pending_guard_gate(bot)


def _review_milestone_already_posted(
    bot: str, *, count: int, home: Path | None
) -> bool:
    """True if a guard review card for this action_count already exists since the last user turn."""
    try:
        msgs = chat_svc.list_messages(bot, limit=120, home=home)
        last_user_at = ""
        for m in msgs:
            if m.get("role") == "user":
                last_user_at = m.get("created_at") or last_user_at
        for m in msgs:
            if last_user_at and (m.get("created_at") or "") < last_user_at:
                continue
            meta = m.get("meta") or {}
            if (
                meta.get("kind") == "guard"
                and meta.get("review")
                and int(meta.get("action_count") or -1) == int(count)
            ):
                return True
    except Exception:
        log.exception("review milestone scan failed for %s", bot)
    return False

