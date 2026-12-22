"""Pi / Null agent backends — start_run / stop_run lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Protocol

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services import settings as settings_svc
from autonomous.services.agent.context import RunContext
from autonomous.services.agent.events.session import RunSession
from autonomous.services.agent.guard.gate import (
    _kick_guard_gate_run,
    _kick_guard_resume_run,
    _arm_guard_gate_run_mode,
    _queue_pending_guard_gate,
    _resolve_action_limit,
    _resolve_review_every,
    _take_guard_gate_run_mode,
)
from autonomous.services.agent.guard.phase import GuardPhase, RunPhase
from autonomous.services.agent.guard.persist import (
    clear_guard_phase,
    load_guard_phase,
)
from autonomous.services.agent.recovery import _kick_retryable_failure_run
from autonomous.services.agent.spin_latch import (
    apply_spin_latch_for_prompt,
    chat_shot_deliver_already_kicked,
    desk_incomplete_already_kicked,
    note_chat_shot_deliver_kicked,
    note_desk_incomplete_kicked,
    note_spin_finish_kicked,
    spin_finish_already_kicked,
)
from autonomous.services.agent.slot import (
    _is_abort_placeholder,
    _owns_run,
    _register_run,
    _release_run,
    clear_active_run,
    consume_silent_abort,
    consume_user_queue_interrupt,
    mark_queue_continue,
    mark_silent_abort,
    touch_run_progress,
)
from autonomous.services.agent.steers import (
    _CHAT_SHOT_VERIFY_STEER,
    _DESK_INCOMPLETE_STEER,
    _kick_chat_shot_deliver_run,
    _kick_finish_after_abort_run,
    _kick_secret_reformulate_run,
    _pending_secret_reformulate,
)
from autonomous.services.agent.tools_ui import _not_ready_text
from autonomous.services.agent.waits import has_pending_human_wait
from autonomous.services.pi_rpc import MANAGER, PiRpcError, new_session_id
from autonomous.services.pi_status import status as pi_status

log = logging.getLogger("autonomous.agent")

# Shown when the run settles with no assistant text after an aborted LLM turn.
_EMPTY_ABORT_CLOSING = (
    "Le modèle a été interrompu sans produire de réponse. "
    "Reprise automatique…"
)
# Composer parked a new user message while this turn was live (we abort so it
# can drain next) — not a provider failure.
_USER_QUEUE_INTERRUPT_CLOSING = (
    "Traitement stoppé pour traiter une nouvelle consigne."
)


def _is_already_processing_error(err: str | None) -> bool:
    if not err:
        return False
    return "already processing" in str(err).lower()


def _ensure_empty_settle_error(
    state: dict[str, Any], *, user_queue_interrupt: bool = False
) -> bool:
    """If settle has no reply after abort/error, set ``state['error']`` for a bubble.

    Returns True when a closing error was (or already was) set for an empty settle.
    When ``user_queue_interrupt`` is set, use the composer-interrupt wording.
    """
    has_reply = bool(
        (state.get("content") or "").strip() or state.get("assistant_replied")
    )
    if has_reply:
        return False
    if state.get("error"):
        return True
    abort_n = int(state.get("llm_abort_count") or 0)
    if (
        not user_queue_interrupt
        and abort_n <= 0
        and not state.get("aborted")
        and not state.get("last_llm_abort_error")
    ):
        return False
    if user_queue_interrupt:
        # Intentional abort so a parked composer message can run next.
        if abort_n <= 0 and not state.get("aborted") and not state.get(
            "last_llm_abort_error"
        ):
            # Still accept: we may settle before llm_abort_count is stamped.
            pass
        detail = str(
            state.get("last_llm_abort_error") or "user_queue_interrupt"
        ).strip()
        state["error"] = _USER_QUEUE_INTERRUPT_CLOSING
        state["aborted"] = True
        state["empty_settle_abort_detail"] = detail
        state["user_queue_interrupt"] = True
        return True
    detail = str(
        state.get("last_llm_abort_error") or "This operation was aborted"
    ).strip()
    # Keep the provider detail in meta via state["error"]; user-facing text is
    # the French closing line (create_message / close_assistant prefix ⚠️).
    state["error"] = _EMPTY_ABORT_CLOSING
    state["aborted"] = True
    state["empty_settle_abort_detail"] = detail
    return True


class AgentBackend(Protocol):
    def start_run(
        self,
        bot: str,
        message: str,
        *,
        home: Path | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> str: ...

    def stop_run(self, bot: str, *, home: Path | None = None) -> None: ...

class NullAgent:
    """No-op agent used when settings.agent_backend == 'null'."""

    def start_run(
        self,
        bot: str,
        message: str,
        *,
        home: Path | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> str:
        return ""

    def stop_run(self, bot: str, *, home: Path | None = None) -> None:
        return None

class PiAgent:
    """Drive one Pi RPC session per bot; stream tokens via SSE."""

    def start_run(
        self,
        bot: str,
        message: str,
        *,
        home: Path | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> str:
        info = pi_status()
        if not info.get("ready"):
            chat_svc.send_message(
                bot,
                _not_ready_text(info),
                role="system",
                home=home,
                trigger_agent=False,
            )
            return ""

        row = bots_svc.get_bot(bot, home=home)
        model = (row.get("model") or "").strip()
        if not model:
            chat_svc.send_message(
                bot,
                "No model selected for this bot. Pick one in Details or Settings.",
                role="system",
                home=home,
                trigger_agent=False,
            )
            return ""

        session_id = (row.get("pi_session_id") or "").strip() or new_session_id(bot)
        if not row.get("pi_session_id"):
            bots_svc.patch_bot(bot, {"pi_session_id": session_id}, home=home)

        settled = threading.Event()
        if not _register_run(bot, settled):
            # Stale slot: DB idle (or waiting) but memory still holds a dead run
            # after stop/abort without release. Steal the slot once.
            stale_status = (row.get("status") or "idle").strip()
            if stale_status in ("idle", "waiting"):
                log.warning(
                    "start_run reclaiming stale active slot for %s (db=%s)",
                    bot,
                    stale_status,
                )
                clear_active_run(bot)
            if not _register_run(bot, settled):
                log.warning("start_run skipped for %s — run already in progress", bot)
                return "busy"

        touch_run_progress(bot)
        bots_svc.patch_bot(bot, {"status": "busy"}, home=home)
        # A chat turn does not wake the VM. A tool that needs it waits
        # (and shows a vm_wake card) only when that tool actually runs.

        action_limit = _resolve_action_limit(row, home=home)
        review_every = _resolve_review_every(row, home=home)
        # Count since last user/webhook/cron — survives desk/vault resume mid-task.
        action_count = chat_svc.count_tools_since_last_user(bot, home=home)
        gate_mode = _take_guard_gate_run_mode(bot)
        gate_phase: GuardPhase | None = (
            GuardPhase.GATE_ONLY if gate_mode else None
        )
        if not gate_mode:
            # Phase F: restore a persisted gate after serve restart.
            persisted = load_guard_phase(bot, home=home)
            if persisted and persisted.get("phase") in (
                GuardPhase.GATE_ONLY.value,
                GuardPhase.AWAITING_TOKEN.value,
            ):
                gate_mode = {
                    "count": int(persisted.get("count") or 0),
                    "limit": int(persisted.get("limit") or action_limit),
                    "review_every": int(
                        persisted.get("review_every") or review_every
                    ),
                }
                gate_phase = GuardPhase(str(persisted["phase"]))
                if gate_phase is GuardPhase.GATE_ONLY:
                    _arm_guard_gate_run_mode(bot, gate_mode)
                    gate_mode = _take_guard_gate_run_mode(bot) or gate_mode
        ctx = RunContext.build(
            bot=bot,
            home=home,
            model=model,
            session_id=session_id,
            settled=settled,
            action_count=action_count,
            action_limit=action_limit,
            review_every=review_every,
            gate_mode=gate_mode,
            gate_phase=gate_phase,
        )
        state = ctx  # mapping-compatible RunContext
        ctx.set_phase(RunPhase.STARTING)
        # Host follow-ups (finish-after-abort, guard, desk resume) keep the
        # spin ceiling. A real user / webhook / cron prompt clears it.
        apply_spin_latch_for_prompt(bot, message, ctx)

        try:
            from autonomous.services import run_budgets as budget_svc

            resume_budget = str(message or "").startswith(
                "HOST — run budget extended"
            )
            budget_svc.on_task_start(bot, home=home, resume=resume_budget)
        except Exception:
            log.exception("run budget start for %s", bot)

        run = RunSession(ctx)
        on_event = run.on_event
        # Keep local aliases used by worker / settle cleanup below.
        close_assistant = run.close_assistant

        def worker() -> None:
            try:
                session = MANAGER.ensure(
                    bot,
                    session_id=session_id,
                    model=model,
                    home=home,
                    on_event=on_event,
                )
                from autonomous.services import chat_attachments as attach_svc

                prompt_text = message
                try:
                    from autonomous.services import notebook as notebook_svc

                    prompt_text = notebook_svc.attach_prompt(
                        prompt_text, bot, home=home
                    )
                except Exception:
                    log.exception("notebook trailer failed for %s", bot)
                prompt_images = list(images or [])
                # Adapt to provider vision limits (Pi models.json, then guard fallback).
                cap = attach_svc.max_images_per_prompt(
                    home=home, bot=bot, model_ref=model
                )
                if len(prompt_images) > cap:
                    prompt_images = prompt_images[:cap]
                resp = session.prompt(
                    prompt_text, images=prompt_images or None
                )
                if not resp.get("success"):
                    err = str(resp.get("error") or "Pi rejected the prompt")
                    limit = attach_svc.parse_provider_image_limit(err)
                    if limit is not None:
                        log.warning(
                            "Vision limit %s for bot=%s — retrying with %s image(s)",
                            limit,
                            bot,
                            limit,
                        )
                        attach_svc.note_provider_image_limit(
                            bot, model, limit, home=home
                        )
                        prompt_images = prompt_images[:limit]
                        note = (
                            f"\n\n(Provider limit: at most {limit} image(s) "
                            f"per prompt — older screenshots were left out of this "
                            f"request; they stay in the chat.)"
                        )
                        resp = session.prompt(
                            prompt_text + note, images=prompt_images or None
                        )
                    if not resp.get("success"):
                        state["error"] = str(
                            resp.get("error") or err or "Pi rejected the prompt"
                        )
                        state["settled"].set()
                        return
                # Pi RPC: disposition "handled" means no agent run started —
                # do not wait for agent_settled (see Pi rpc.md).
                disposition = ""
                data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                if isinstance(data, dict):
                    disposition = str(data.get("disposition") or "").strip().lower()
                if not disposition:
                    disposition = str(resp.get("disposition") or "").strip().lower()
                if disposition == "handled":
                    state["settled"].set()
                # Wait until Pi settles. While a vault/desk card is pending,
                # flip busy → waiting so the UI shows a user-wait (not Working).
                while not state["settled"].wait(timeout=2.0):
                    try:
                        st = (bots_svc.get_bot(bot, home=home) or {}).get("status")
                        if st == "waiting":
                            continue
                        from autonomous.db import get_db
                        from autonomous.paths import default_home as _dh

                        with get_db(home or _dh()) as conn:
                            pending_row = conn.execute(
                                "SELECT 1 FROM vault_requests "
                                "WHERE bot=? AND state='pending' LIMIT 1",
                                (bot,),
                            ).fetchone()
                        if pending_row and st == "busy":
                            bots_svc.patch_bot(
                                bot, {"status": "waiting"}, home=home
                            )
                    except Exception:
                        pass
            except PiRpcError as exc:
                # Do not kill a Pi process that is still up. A slow preflight
                # or a multi-hour turn is not a reason to stop the agent; the
                # user does that from the UI. If the process already exited,
                # record the error so the run can settle.
                session = MANAGER.get(bot)
                if session is not None and session.alive:
                    log.warning(
                        "Pi RPC error while session still alive for %s: %s",
                        bot,
                        exc,
                    )
                    while not state["settled"].wait(timeout=2.0):
                        session = MANAGER.get(bot)
                        if session is None or not session.alive:
                            state["error"] = str(exc)
                            state["settled"].set()
                            break
                else:
                    state["error"] = str(exc)
                    state["settled"].set()
            except Exception as exc:
                log.exception("Pi run failed for %s", bot)
                state["error"] = str(exc)
                state["settled"].set()
            finally:
                # Delete / reclaim already dropped this slot. Do not write into
                # the slug or drain a queue that now belongs to a new bot.
                if not _owns_run(bot, settled):
                    return
                # Snapshot before close_assistant() clears state["content"].
                final_assistant = str(state.get("content") or "")
                soft_busy = _is_already_processing_error(state.get("error"))
                if soft_busy:
                    # Don't spam chat with Pi's "already processing" when a resume
                    # raced a live turn — the original run still owns the session.
                    log.warning("soft-skip already-processing for bot=%s", bot)
                    state["error"] = None
                silent_abort = consume_silent_abort(bot)
                if silent_abort:
                    # Intentional abort (secret scrub): no « ⚠️ aborted » bubble.
                    state["error"] = None
                    state["aborted"] = True
                # Composer parked a new message and asked us to abort → prefer
                # that wording even if llm_abort_count is still zero.
                user_q_interrupt = consume_user_queue_interrupt(bot)
                if not user_q_interrupt:
                    try:
                        user_q_interrupt = bool(
                            chat_svc.list_queued_user_messages(bot, home=home)
                        ) and (
                            int(state.get("llm_abort_count") or 0) > 0
                            or bool(state.get("aborted"))
                            or bool(state.get("last_llm_abort_error"))
                        )
                    except Exception:
                        user_q_interrupt = False
                # Empty settle after aborted LLM (or other error): always leave a
                # visible closing bubble — never a silent tool strip with no reply.
                # A pending human card is a real wait, not a model abort.
                pending_human_wait = False
                try:
                    pending_human_wait = has_pending_human_wait(bot, home=home)
                except Exception:
                    pending_human_wait = False
                if pending_human_wait:
                    state["error"] = None
                elif not soft_busy and not silent_abort:
                    _ensure_empty_settle_error(
                        state, user_queue_interrupt=user_q_interrupt
                    )
                if state.get("user_queue_interrupt"):
                    mark_queue_continue(bot)
                if state["error"] and not state["msg_id"] and not state["content"]:
                    meta_err = {
                        **state["meta_base"],
                        "error": state["error"],
                        "aborted": bool(state.get("aborted")),
                    }
                    if state.get("user_queue_interrupt"):
                        meta_err["kind"] = "user_queue_interrupt"
                    detail = state.get("empty_settle_abort_detail")
                    if detail:
                        meta_err["abort_detail"] = detail
                    chat_svc.create_message(
                        bot,
                        f"⚠️ {state['error']}",
                        role="assistant",
                        meta=meta_err,
                        home=home,
                    )
                else:
                    close_assistant(error=state["error"])
                # Review gate still open at settle → dedicated follow-up that only
                # accepts GUARD:CONTINUE / GUARD:STOP (no tools until then).
                stopped_by_guard = bool(
                    state.get("aborted")
                    and state.get("error")
                    and "GUARD:STOP" in str(state.get("error") or "")
                )
                need_guard_gate = (
                    state.get("guard_gate") == "awaiting"
                    or state.get("guard_gate_violation")
                ) and not stopped_by_guard
                need_guard_resume = bool(state.get("guard_resume_task")) and not (
                    stopped_by_guard or soft_busy
                )
                if need_guard_gate and not soft_busy and not need_guard_resume:
                    _queue_pending_guard_gate(
                        bot,
                        count=int(
                            state.get("guard_gate_count")
                            or state.get("action_count")
                            or 0
                        ),
                        limit=int(state.get("action_limit") or 1000),
                        review_every=int(state.get("review_every") or 0),
                    )
                if silent_abort:
                    # Drop empty / abort placeholders left mid-stream.
                    try:
                        for msg in chat_svc.list_messages(bot, limit=12, home=home):
                            if msg.get("role") != "assistant":
                                continue
                            meta = dict(msg.get("meta") or {})
                            body = (msg.get("content") or "").strip()
                            if meta.get("hidden_prompt"):
                                continue
                            if not body or _is_abort_placeholder(body):
                                chat_svc.update_message(
                                    bot,
                                    msg["id"],
                                    "",
                                    home=home,
                                    meta={
                                        **meta,
                                        "hidden_prompt": True,
                                        "silent_abort_hidden": True,
                                        "streaming": False,
                                    },
                                )
                    except Exception:
                        log.exception("silent abort cleanup failed for %s", bot)
                try:
                    chat_svc.finalize_streaming_assistants(bot, home=home)
                except Exception:
                    pass
                try:
                    from autonomous.services import llm_turns as llm_turns_svc

                    llm_turns_svc.close_running_turns(bot, home=home)
                except Exception:
                    log.exception("close_running llm_turns failed for %s", bot)
                need_secret_fix = bool(
                    state.get("pending_secret_reformulate")
                    or _pending_secret_reformulate.get(bot)
                )
                owns = _release_run(bot, settled)
                if owns and not soft_busy:
                    # Pi can settle/abort without tool_execution_end (hang, kill,
                    # reload) — never leave tool cards stuck on "En cours".
                    try:
                        chat_svc.close_running_tools(
                            bot,
                            error=(
                                "Outil interrompu (run terminé sans résultat)."
                            ),
                            home=home,
                        )
                    except Exception:
                        log.exception(
                            "close_running_tools failed for %s", bot
                        )
                    if pending_human_wait:
                        bots_svc.patch_bot(bot, {"status": "waiting"}, home=home)
                    else:
                        bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
                    try:
                        from autonomous.services import run_budgets as budget_svc

                        budget_svc.on_task_end(
                            bot,
                            home=home,
                            budget_tripped=bool(state.get("budget_tripped")),
                        )
                    except Exception:
                        log.exception("run budget end for %s", bot)
                    try:
                        from autonomous.services import botmail as botmail_svc

                        botmail_svc.on_run_finished(
                            bot,
                            assistant_content=final_assistant,
                            mail_sent=list(state.get("mail_sent") or []),
                            home=home,
                        )
                    except Exception:
                        log.exception("botmail on_run_finished failed for %s", bot)
                    need_finish_abort = bool(
                        (
                            state.get("spin_aborted")
                            or state.get("shot_noreply_aborted")
                        )
                        and not (final_assistant or "").strip()
                        and not state.get("assistant_replied")
                    )
                    # Settle dispatcher: at most one host follow-up.
                    # Priority: secret > paste (chat-shot) > surface-fix >
                    # finish-after-abort (then queue drain elsewhere).
                    if need_secret_fix:
                        # Prefer reformulation over draining a queued user message.
                        threading.Thread(
                            target=_kick_secret_reformulate_run,
                            args=(bot, home),
                            name=f"secret-reform-{bot}",
                            daemon=True,
                        ).start()
                    elif (
                        state.get("chat_shot_pending")
                        and "![" not in (final_assistant or "")
                        and not chat_shot_deliver_already_kicked(bot)
                    ):
                        # show_in_chat capture never pasted — paste before
                        # finish-abort or surface-fix so the bubble lands.
                        note_chat_shot_deliver_kicked(bot)
                        threading.Thread(
                            target=_kick_chat_shot_deliver_run,
                            args=(bot, home),
                            name=f"chat-shot-deliver-{bot}",
                            daemon=True,
                        ).start()
                    elif (
                        (
                            state.get("desk_surface_incomplete")
                            or state.get("chat_shot_verify_needed")
                        )
                        and not desk_incomplete_already_kicked(bot)
                    ):
                        # Empty/mismatch look, or chat shot never verified —
                        # one fix/verify follow-up before accepting idle.
                        note_desk_incomplete_kicked(bot)
                        incomplete = bool(state.get("desk_surface_incomplete"))
                        state["desk_surface_incomplete"] = False
                        verify_steer = (
                            _DESK_INCOMPLETE_STEER
                            if incomplete
                            else _CHAT_SHOT_VERIFY_STEER
                        )

                        def _kick_incomplete(
                            steer: str = verify_steer,
                        ) -> None:
                            import time

                            time.sleep(0.45)
                            try:
                                row = bots_svc.get_bot(bot, home=home)
                                if (row.get("status") or "") in (
                                    "busy",
                                    "waiting",
                                ):
                                    time.sleep(1.2)
                                    if (
                                        bots_svc.get_bot(bot, home=home).get(
                                            "status"
                                        )
                                        or ""
                                    ) in ("busy", "waiting"):
                                        return
                                get_agent(
                                    str(
                                        settings_svc.get(
                                            "agent_backend",
                                            home=home,
                                            default="pi",
                                        )
                                        or "pi"
                                    ),
                                    home=home,
                                ).start_run(bot, steer, home=home)
                            except Exception:
                                log.exception(
                                    "desk-incomplete kick failed for %s", bot
                                )

                        threading.Thread(
                            target=_kick_incomplete,
                            name=f"desk-incomplete-{bot}",
                            daemon=True,
                        ).start()
                    elif need_finish_abort and not spin_finish_already_kicked(bot):
                        # One finish run per user task. After paste / surface
                        # kicks so undelivered shots are not skipped.
                        note_spin_finish_kicked(bot)
                        threading.Thread(
                            target=_kick_finish_after_abort_run,
                            args=(bot, home),
                            name=f"finish-abort-{bot}",
                            daemon=True,
                        ).start()
                    elif need_guard_resume:
                        threading.Thread(
                            target=_kick_guard_resume_run,
                            args=(bot, home),
                            name=f"guard-resume-{bot}",
                            daemon=True,
                        ).start()
                    elif need_guard_gate:
                        threading.Thread(
                            target=_kick_guard_gate_run,
                            args=(bot, home),
                            name=f"guard-gate-{bot}",
                            daemon=True,
                        ).start()
                    else:
                        drained = False
                        try:
                            drained = bool(
                                chat_svc.drain_queued_user_messages(
                                    bot, home=home
                                )
                            )
                        except Exception:
                            log.exception(
                                "drain queued user messages failed for %s", bot
                            )
                        # RPC timeout / provider ⚠️ left idle with no queue —
                        # retry soon (scheduler is a backstop only).
                        if (
                            not drained
                            and state.get("error")
                            and not pending_human_wait
                        ):
                            threading.Thread(
                                target=_kick_retryable_failure_run,
                                args=(bot, home),
                                name=f"retry-fail-{bot}",
                                daemon=True,
                            ).start()
                elif owns and soft_busy:
                    # Slot released but another Pi turn may still be mid-flight.
                    try:
                        bots_svc.patch_bot(bot, {"status": "busy"}, home=home)
                    except Exception:
                        pass

        threading.Thread(target=worker, name=f"pi-run-{bot}", daemon=True).start()
        return ""

    def stop_run(self, bot: str, *, home: Path | None = None) -> None:
        MANAGER.abort(bot)
        MANAGER.stop(bot)
        # Free the in-memory run slot immediately so the next send is not skipped.
        clear_active_run(bot)
        try:
            from autonomous.services import llm_heavy_gate as gate_svc

            gate_svc.release_bot(bot)
        except Exception:
            log.exception("llm gate release_bot failed after stop for %s", bot)
        try:
            chat_svc.close_running_tools(
                bot,
                error="Outil interrompu (stop).",
                home=home,
            )
        except Exception:
            log.exception("close_running_tools failed after stop for %s", bot)
        try:
            from autonomous.services import llm_turns as llm_turns_svc

            llm_turns_svc.close_running_turns(
                bot, home=home, error="Tour LLM interrompu (stop)."
            )
        except Exception:
            log.exception("close_running llm_turns failed after stop for %s", bot)
        # Idle before cancelling cards so clarify finalize does not post a Resume card.
        try:
            bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
        except Exception:
            pass
        try:
            from autonomous.services import clarifies as clarify_svc

            clarify_svc.cancel_pending_for_bot(
                bot, home=home, reason="Agent stopped."
            )
        except Exception:
            log.exception("cancel pending clarifies failed after stop for %s", bot)
        # Pi events already in flight when we stopped (e.g. a tool_execution_start
        # read just after the sweep above) would leave a card stuck on "En cours"
        # forever: sweep again once the reader thread has drained.
        _sweep_tools_later(bot, home=home)
        try:
            chat_svc.drain_queued_user_messages(bot, home=home)
        except Exception:
            log.exception("drain queued user messages failed after stop for %s", bot)

def _sweep_tools_later(bot: str, *, home: Path | None = None) -> None:
    """Close tool cards created by late Pi events after a stop (delayed, best effort)."""

    def _sweep() -> None:
        try:
            if bots_svc.get_bot(bot, home=home).get("status") in ("busy", "waiting"):
                return  # a new run owns the thread now — its own cleanup applies
            chat_svc.close_running_tools(
                bot, error="Outil interrompu (stop).", home=home
            )
            # A message queued while the run was busy must not stay stuck if the
            # immediate drain in stop_run() lost the race with the old worker.
            chat_svc.drain_queued_user_messages(bot, home=home)
        except Exception:
            pass

    for delay in (1.5, 6.0):
        t = threading.Timer(delay, _sweep)
        t.daemon = True
        t.start()

def get_agent(backend: str | None = None, *, home: Path | None = None) -> AgentBackend:
    name = backend
    if name is None:
        name = str(settings_svc.get("agent_backend", home=home, default="pi") or "pi")
    if name == "pi":
        return PiAgent()
    return NullAgent()
