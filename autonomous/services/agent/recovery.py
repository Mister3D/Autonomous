"""Single recovery entry point for stale / silent / Relancer paths."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Literal

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services import settings as settings_svc
from autonomous.services.agent.slot import (
    _LAST_PROGRESS,
    _LAST_SILENT_RETRY,
    _PROGRESS_LOCK,
    _SILENT_BUSY_COOLDOWN_SEC,
    clear_active_run,
    run_in_progress,
)
from autonomous.services.agent.waits import (
    abort_streaming_assistants,
    has_pending_human_wait,
)
from autonomous.services.errors import Conflict
from autonomous.services.pi_rpc import MANAGER

log = logging.getLogger("autonomous.agent.recovery")

_RESTART_TOOL_ERROR = "Agent session interrupted (server restart)."
_RESUME_PROMPT = (
    "Continue from where you left off. User approvals already granted "
    "(vault / desk) remain valid — do not ask again unnecessarily."
)

# Action names keep historical spellings (drained / resumed) for API + tests.
ReconcileAction = Literal["live", "drained", "resumed", "noop", "waiting"]


def soft_cleanup_bot(
    bot: str,
    *,
    home: Path | None = None,
    tool_error: str = "Outil interrompu (relance).",
    hint_resume: bool = False,
    stop_pi: bool = True,
) -> None:
    """Abort/stop Pi (optional), close tools, seal streams, clear the run slot."""
    clear_active_run(bot)
    if stop_pi:
        try:
            MANAGER.abort(bot)
        except Exception:
            pass
        try:
            MANAGER.stop(bot)
        except Exception:
            pass
    try:
        chat_svc.close_running_tools(
            bot, error=tool_error, home=home, hint_resume=hint_resume
        )
    except Exception:
        log.exception("cleanup: close_running_tools failed for %s", bot)
    try:
        from autonomous.services import llm_turns as llm_turns_svc

        llm_turns_svc.close_running_turns(bot, home=home, error=tool_error)
    except Exception:
        log.exception("cleanup: close_running llm_turns failed for %s", bot)
    try:
        abort_streaming_assistants(bot, home=home)
    except Exception:
        log.exception("cleanup: abort streaming failed for %s", bot)


def resume_run(bot: str, home: Path | None = None) -> dict[str, Any]:
    """Restart the agent after an interrupted wait (no new user bubble)."""
    # Resolve get_agent via the package façade so tests can monkeypatch
    # ``autonomous.services.agent.get_agent``.
    from autonomous.services import agent as agent_svc

    row = bots_svc.get_bot(bot, home=home)
    status = row.get("status") or "idle"
    if status in ("busy", "waiting"):
        raise Conflict("Agent déjà en cours ou en attente")

    chat_svc._mark_resume_cards(bot, state="resumed", home=home)

    last_user = ""
    last_user_id = ""
    for msg in reversed(chat_svc.list_messages(bot, limit=80, home=home)):
        if msg.get("role") == "user":
            last_user = (msg.get("content") or "").strip()
            last_user_id = msg.get("id") or ""
            break
    from autonomous.services import reactions as reactions_svc

    reactions_svc.set_turn_message(bot, last_user_id or None)

    prompt = _RESUME_PROMPT
    if last_user:
        prompt = f"{_RESUME_PROMPT}\n\nOriginal task:\n{last_user}"

    backend = str(settings_svc.get("agent_backend", home=home, default="pi") or "pi")
    agent_svc.get_agent(backend, home=home).start_run(bot, prompt, home=home)
    return {"ok": True, "action": "resumed"}


def retry_unprocessed(bot: str, *, home: Path | None = None) -> dict[str, Any]:
    """Relaunch unfinished work without wiping chat or rotating the Pi session."""
    return reconcile_bot(bot, home=home, reason="retry", force_cleanup=True)


def reconcile_bot(
    bot: str,
    *,
    home: Path | None = None,
    reason: str = "reconcile",
    force_cleanup: bool = False,
) -> dict[str, Any]:
    """One entry point: live | waiting | drain | resume | noop.

    ``force_cleanup`` (Relancer / stale restart) soft-clears a dead worker first.
    A live Pi is never aborted here — only the UI Stop path does that.
    """
    row = bots_svc.get_bot(bot, home=home)
    status = str(row.get("status") or "idle").strip()

    if status == "waiting" and has_pending_human_wait(bot, home=home):
        if force_cleanup:
            raise Conflict(
                "L’agent attend encore votre réponse (coffre / approbation / bureau).",
                code="waiting_for_user",
            )
        return {"ok": True, "action": "waiting"}

    if run_in_progress(bot):
        if status != "idle":
            return {"ok": True, "action": "live"}
        clear_active_run(bot)

    if force_cleanup or status in ("busy", "waiting"):
        soft_cleanup_bot(
            bot,
            home=home,
            tool_error=(
                _RESTART_TOOL_ERROR
                if reason.startswith("stale")
                else "Outil interrompu (relance)."
            ),
            hint_resume=reason.startswith("stale"),
            stop_pi=True,
        )
        if status in ("busy", "waiting"):
            try:
                bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
            except Exception:
                log.exception("reconcile: idle patch failed for %s", bot)

    queued = chat_svc.list_queued_user_messages(bot, home=home)
    if queued:
        started = chat_svc.drain_queued_user_messages(bot, home=home)
        return {
            "ok": True,
            "action": "drained",
            "queued": len(queued),
            "started": bool(started),
        }

    if chat_svc.pending_resume_card(bot, home=home) or chat_svc.unfinished_user_turn(
        bot, home=home
    ):
        out = resume_run(bot, home=home)
        return {**out, "action": "resumed"}

    return {"ok": True, "action": "noop"}


def recover_stale_runs(*, home: Path | None = None) -> list[str]:
    """Clean bots left ``busy`` (or orphan ``waiting``) after process restart."""
    recovered: list[str] = []
    for bot in bots_svc.list_bots(home=home):
        name = str(bot.get("name") or "")
        if not name:
            continue
        status = str(bot.get("status") or "idle").strip()
        if status == "waiting":
            clear_active_run(name)
            if has_pending_human_wait(name, home=home):
                continue
        elif status != "busy":
            continue
        else:
            clear_active_run(name)

        try:
            soft_cleanup_bot(
                name,
                home=home,
                tool_error=_RESTART_TOOL_ERROR,
                hint_resume=True,
                stop_pi=True,
            )
            try:
                bots_svc.patch_bot(name, {"status": "idle"}, home=home)
            except Exception:
                log.exception("recover: idle patch failed for %s", name)
            from autonomous.services import agent as agent_svc

            out = agent_svc.retry_unprocessed(name, home=home)
            log.info(
                "recover: auto-retry bot=%s action=%s",
                name,
                (out or {}).get("action"),
            )
        except Exception:
            log.exception("recover: auto-retry failed for %s", name)
            continue
        recovered.append(name)
        log.info("recovered stale run for bot %s (was %s)", name, status)
    return recovered


def recover_silent_busy_runs(
    *,
    home: Path | None = None,
    grace_sec: float | None = None,
) -> list[str]:
    """Server watchdog. Never abort/stops a live Pi process."""
    del grace_sec
    recovered: list[str] = []
    now = time.monotonic()
    for bot in bots_svc.list_bots(home=home):
        name = str(bot.get("name") or "")
        if not name:
            continue
        if has_pending_human_wait(name, home=home):
            continue

        status = str(bot.get("status") or "idle").strip()
        pending_card = False
        try:
            pending_card = bool(chat_svc.pending_resume_card(name, home=home))
        except Exception:
            pending_card = False

        live = run_in_progress(name)
        with _PROGRESS_LOCK:
            last_retry = _LAST_SILENT_RETRY.get(name, 0.0)

        should = False
        if status == "busy":
            if live:
                continue
            should = True
        elif status == "idle" and not live:
            if pending_card:
                should = True
            else:
                try:
                    should = bool(
                        chat_svc.retryable_failed_turn(name, home=home)
                    ) or bool(chat_svc.turn_ended_on_tool(name, home=home))
                except Exception:
                    should = False

        if not should:
            continue
        if (now - last_retry) < _SILENT_BUSY_COOLDOWN_SEC:
            continue

        try:
            # Call the package façade so tests can monkeypatch retry_unprocessed.
            from autonomous.services import agent as agent_svc

            out = agent_svc.retry_unprocessed(name, home=home)
        except Exception:
            log.exception("silent-busy retry failed for %s", name)
            continue
        with _PROGRESS_LOCK:
            _LAST_SILENT_RETRY[name] = time.monotonic()
            _LAST_PROGRESS.pop(name, None)
        recovered.append(name)
        log.warning(
            "silent-busy recovered bot=%s action=%s live_worker=%s pending_card=%s",
            name,
            (out or {}).get("action"),
            live,
            pending_card,
        )
    return recovered


def _kick_retryable_failure_run(bot: str, home: Path | None) -> None:
    """Auto-retry after RPC/provider failure without waiting for the scheduler."""
    time.sleep(2.0)
    try:
        if has_pending_human_wait(bot, home=home):
            return
        if run_in_progress(bot):
            return
        if not chat_svc.retryable_failed_turn(bot, home=home):
            return
        now = time.monotonic()
        with _PROGRESS_LOCK:
            last_retry = _LAST_SILENT_RETRY.get(bot, 0.0)
            if (now - last_retry) < _SILENT_BUSY_COOLDOWN_SEC:
                return
            _LAST_SILENT_RETRY[bot] = now
        from autonomous.services import agent as agent_svc

        out = agent_svc.retry_unprocessed(bot, home=home)
        log.warning(
            "auto-retry after failure bot=%s action=%s",
            bot,
            (out or {}).get("action"),
        )
    except Exception:
        log.exception("auto-retry after failure failed for %s", bot)
