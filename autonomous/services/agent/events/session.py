"""Live Pi turn: assistant bubbles + tool cards + guard + compaction."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services.agent.compaction import (
    compaction_card_reuse_id,
    compaction_notice,
)
from autonomous.services.agent.context import RunContext
from autonomous.services.agent.events.dispatcher import dispatch
from autonomous.services.agent.guard.gate import (
    _GUARD_GATE_RETRY_STEER,
    _block_tools_for_guard_gate,
    _open_deferred_review,
    _release_guard_gate,
    _remember_done_shell,
    _review_milestone_already_posted,
    _wants_guard_continue,
    _wants_guard_stop,
    _wants_guard_token,
)
from autonomous.services.agent.guard.phase import RunPhase
from autonomous.services.agent.slot import touch_run_progress
from autonomous.services.agent.spin_latch import (
    bump_chat_shot_post_tools,
    clear_chat_shot_pending,
    note_chat_shot_pending,
    note_chat_shot_verify_needed,
    note_click_gate,
    note_click_verify_gate,
    note_hop_gate,
    note_key_gate,
    note_shell_gate,
    note_shot_needs_look,
    note_stroke_gate,
    note_vision_gate,
    remember_spin_latch,
)
from autonomous.services.agent.steers import (
    _approach_steer_for,
    _maybe_reformulate_secret_leak,
    note_click_verify_after_look,
    note_desk_setup_after_look,
    note_empty_surface_after_stroke,
    onboarding_memory_should_abort,
    spin_should_abort,
)
from autonomous.services.agent.tools_ui import (
    _HIDDEN_TOOL_CARDS,
    _POINTER_TOOLS,
    _extract_share_image_markdown,
    _find_running_tool_msg,
    _format_tool_card,
    _mcp_image_markdowns,
    _message_text,
    _pointer_fields,
    _screenshot_fields,
    _tool_result_details,
    _tool_result_text,
    _tool_timed_out,
    content_has_valid_share_image,
    repair_assistant_image_markdown,
)
from autonomous.services.events import BUS
from autonomous.services.pi_rpc import MANAGER

log = logging.getLogger("autonomous.agent.events")

# After the last tool of a wave finishes, if the runtime emits no further
# events we abort so the host can settle. A blocking human card is a wait,
# not a stall — see stall_watch_should_abort.
_POST_TOOLS_STALL_SEC = 90.0

# When the run already captured a screenshot but never wrote an assistant
# reply, a high tool count means the model is thrashing (look/shell/click)
# instead of answering. Abort so the bot can idle with the evidence already
# in chat. Shell-only marathons (no screenshot) are unaffected.
# Chat-shot deliverable latch soft-gates earlier; this remains a hard backstop.
_SHOT_NO_REPLY_ABORT_AT = 60


def _async_steer(bot: str, message: str) -> None:
    """Steer off the Pi stdout thread — ``request()`` must not block on_event."""

    def _run() -> None:
        try:
            MANAGER.steer(bot, message)
        except Exception:
            log.exception("async steer failed for %s", bot)

    threading.Thread(
        target=_run, name=f"pi-steer-{bot}", daemon=True
    ).start()


_VISION_FAIL_SWITCH = (
    "APPROACH — {what} failed {n} times in a row. Stop repeating that vision call.\n"
    "Use vm_key, vm_type, vm_drag, or vm_click, then take ONE screenshot and "
    "answer the user. In one sentence, tell the user what you change. "
    "Do not ask permission."
)

_VISION_FAIL_LAST = (
    "APPROACH — {what} has now failed {n} times in a row.\n"
    "Do NOT call vm_look or vm_ground again this turn. "
    "Use vm_key, vm_type, vm_drag, or vm_click once, "
    "then take ONE screenshot and answer the user. "
    "In one sentence say what you change."
)


def _rewrite_vision_failure_steer(tool_name: str, steer: str | None) -> str | None:
    """Keep a failed look/ground/key on GUI tools.

    The generic switch steer says « less conventional method », which models
    read as a shell pointer or an app hop. Spin steers (the success-path look
    loop) are left unchanged. Failed ``vm_key`` stays on chords/menus.
    """
    if not steer:
        return steer
    if tool_name == "vm_key" and "less conventional" in steer:
        from autonomous.services.agent.steers import _APPROACH_KEY_SWITCH_STEER

        marker = "failed "
        start = steer.find(marker)
        if start < 0:
            return steer
        n = steer[start + len(marker) :].split(" ", 1)[0]
        if not n.isdigit():
            return steer
        return _APPROACH_KEY_SWITCH_STEER.format(what=tool_name, n=n)
    if tool_name not in ("vm_look", "vm_ground"):
        return steer
    last = "ONE inventive attempt" in steer
    switch = "less conventional" in steer
    if not last and not switch:
        return steer
    marker = "failed "
    start = steer.find(marker)
    if start < 0:
        return steer
    n = steer[start + len(marker) :].split(" ", 1)[0]
    if not n.isdigit():
        return steer
    template = _VISION_FAIL_LAST if last else _VISION_FAIL_SWITCH
    return template.format(what=tool_name, n=n)


def _async_abort_settle(bot: str, state: dict[str, Any], *, reason: str) -> None:
    """Stop the in-process loop now; settle the host slot off this thread.

    ``abort()`` only sets an event (it does not wait on stdin). Doing that
    inline means the tool wave cannot start another model call before the
    flag is visible. ``settled`` stays async so this handler can finish the
    tool card before the worker tears the run down.
    """
    try:
        MANAGER.abort(bot)
    except Exception:
        log.exception("%s abort failed for %s", reason, bot)

    def _run() -> None:
        settled = state.get("settled")
        if settled is not None and not settled.is_set():
            settled.set()

    threading.Thread(
        target=_run, name=f"pi-abort-{reason}-{bot}", daemon=True
    ).start()


def _message_has_tool_calls(message_obj: dict[str, Any]) -> bool:
    content = message_obj.get("content")
    if not isinstance(content, list):
        return False
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("toolCall", "tool_use", "tool_call"):
            return True
    return False


def _llm_turn_running(bot: str, *, home: Path | None = None) -> bool:
    """True while the model call is still open (prefill can exceed 90 s)."""
    try:
        from autonomous.services import llm_turns as llm_turns_svc

        return llm_turns_svc.find_open_turn(bot, home=home) is not None
    except Exception:
        return False


def _compaction_card_running(bot: str, *, home: Path | None = None) -> bool:
    """True while the thread still shows a running compaction card."""
    try:
        recent = chat_svc.list_messages(bot, limit=12, home=home)
    except Exception:
        return False
    for msg in reversed(recent):
        meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
        if meta.get("kind") != "compaction":
            continue
        return str(meta.get("status") or "") == "running"
    return False


def stall_watch_should_abort(
    bot: str,
    settled: threading.Event,
    *,
    tools_in_flight: int = 0,
    compacting: bool = False,
    home: Path | None = None,
) -> bool:
    """True when a post-tools silence is a real stall, not a live wait.

    A blocking human card (clarify / vault / approval / desk) emits no
    runtime events while the user thinks. A tool still in flight is the
    same: silence is expected. Compaction is also a wait: summarizing a
    full context can take minutes with no chat tokens. None of those
    cases is an abort.
    """
    from autonomous.services.agent.slot import (
        _LAST_PROGRESS,
        _PROGRESS_LOCK,
        run_in_progress,
    )

    if settled.is_set() or not run_in_progress(bot):
        return False
    if int(tools_in_flight or 0) > 0:
        return False
    if compacting or _compaction_card_running(bot, home=home):
        return False
    if _llm_turn_running(bot, home=home):
        return False
    try:
        from autonomous.services.agent.waits import has_pending_human_wait

        if has_pending_human_wait(bot, home=home):
            return False
    except Exception:
        log.exception("stall watch: pending-wait check failed for %s", bot)
    with _PROGRESS_LOCK:
        last = float(_LAST_PROGRESS.get(bot) or 0.0)
    import time as _time

    if last and (_time.monotonic() - last) < (_POST_TOOLS_STALL_SEC - 5.0):
        # Fresh events arrived after this watch was armed — leave it.
        return False
    return True


def _schedule_post_tools_stall_watch(
    bot: str,
    settled: threading.Event,
    *,
    ctx: dict[str, Any] | None = None,
    home: Path | None = None,
) -> None:
    """If the runtime goes silent after tools, abort so the worker can idle."""

    def _watch() -> None:
        # Keep watching: a skip (human card, compact, tool still running)
        # is not the end of the turn. A one-shot check used to abort a
        # long summarize, then leave the bot idle after the card said done.
        while not settled.wait(timeout=_POST_TOOLS_STALL_SEC):
            try:
                in_flight = 0
                compacting = False
                if ctx is not None:
                    in_flight = int(ctx.get("tools_in_flight") or 0)
                    compacting = bool(ctx.get("compacting"))
                if not stall_watch_should_abort(
                    bot,
                    settled,
                    tools_in_flight=in_flight,
                    compacting=compacting,
                    home=home,
                ):
                    continue
                log.warning(
                    "Runtime silent for %.0fs after tools for bot=%s — aborting stalled run",
                    _POST_TOOLS_STALL_SEC,
                    bot,
                )
                try:
                    MANAGER.abort(bot)
                except Exception:
                    log.exception("stall abort failed for %s", bot)
                if not settled.is_set():
                    settled.set()
                return
            except Exception:
                log.exception("post-tools stall watch failed for %s", bot)
                return

    threading.Thread(
        target=_watch, name=f"run-stall-{bot}", daemon=True
    ).start()


class RunSession:
    """One ``start_run`` turn: Pi ``on_event`` handlers + assistant helpers."""

    def __init__(self, ctx: RunContext) -> None:
        self.ctx = ctx
        self.bot = ctx.bot
        self.home = ctx.home
        self.model = ctx.model
        self.session_id = ctx.session_id

    def handlers(self) -> dict[str, Any]:
        """Event-type → handler map for ``dispatch``."""
        return {
            "compaction_start": self.note_compaction,
            "compaction_end": self.note_compaction,
            "message_update": self.on_message_update,
            "tool_execution_start": self.on_tool_execution_start,
            "tool_execution_end": self.on_tool_execution_end,
            "agent_settled": self.on_agent_settled,
            "message_end": self.on_message_end,
            "auto_retry_end": self.on_auto_retry_end,
        }

    def _image_fallbacks(self) -> list[str]:
        """Pending share markdown + last chat-shot line (even after a flush)."""
        out: list[str] = []
        for item in list(self.ctx.get("pending_images_md") or []):
            md = str(item or "").strip()
            if md.startswith("![") and md not in out:
                out.append(md)
        last = str(self.ctx.get("last_chat_shot_md") or "").strip()
        if last.startswith("![") and last not in out:
            out.append(last)
        return out

    def flush_pending_images(self, *, persist: bool = False) -> None:
        """Ensure shared-image markdown stays in the assistant text.

        The list is kept until the bubble closes. ``message_end`` replaces
        the draft with the model's text, and this puts the image back when
        the model did not paste it (or pasted a hallucinated ``/tmp/…`` URL).
        """
        fallbacks = self._image_fallbacks()
        if not fallbacks:
            return
        content = self.ctx.get("content") or ""
        merged = repair_assistant_image_markdown(content, fallbacks)
        # Still append any fallback not present after repair (no broken link
        # to replace — model forgot the image entirely). Never re-append desk
        # screenshots — those belong on the tool card only.
        extras = [
            md
            for md in fallbacks
            if md and md not in merged and "/files/raw?path=" in md
        ]
        if extras:
            merged = (merged.rstrip() + "\n\n" + "\n\n".join(extras)).strip()
        if merged == content:
            return
        self.ctx["content"] = merged
        msg_id = self.ctx.get("msg_id")
        if persist and msg_id:
            try:
                chat_svc.update_message(
                    self.bot,
                    msg_id,
                    merged,
                    home=self.home,
                    meta={
                        **self.ctx["meta_base"],
                        "streaming": True,
                    },
                )
            except Exception:
                pass

    def ensure_assistant(self) -> str:
        if self.ctx["msg_id"]:
            return self.ctx["msg_id"]
        # Reuse bubble opened by files_attach (download card) for the reply text.
        orphan = chat_svc.find_streaming_assistant(self.bot, home=self.home)
        if orphan:
            self.ctx["msg_id"] = orphan["id"]
            # Do not clobber a draft already staged on message_end (text kept
            # while tool calls were still pending, then flushed on settle).
            if not (self.ctx.get("content") or "").strip():
                self.ctx["content"] = orphan.get("content") or ""
            self.flush_pending_images(persist=True)
            return orphan["id"]
        assistant = chat_svc.create_assistant_placeholder(self.bot, home=self.home)
        self.ctx["msg_id"] = assistant["id"]
        if not (self.ctx.get("content") or "").strip():
            self.ctx["content"] = ""
        self.flush_pending_images(persist=True)
        return assistant["id"]

    def drop_mid_run_chatter(self) -> None:
        """Drop status prose that landed between tool waves.

        Keep a GUARD:CONTINUE status bubble, a pending chat image, or a
        files_attach download card. Ordinary « je vérifie… » sentences are
        not user-facing replies.
        """
        text = self.ctx.get("content") or ""
        if _wants_guard_continue(text) or self.ctx.get("pending_images_md"):
            self.close_assistant()
            return
        msg_id = self.ctx.get("msg_id")
        if not msg_id:
            orphan = chat_svc.find_streaming_assistant(self.bot, home=self.home)
            if orphan:
                msg_id = orphan["id"]
                self.ctx["msg_id"] = msg_id
        if msg_id and self._assistant_has_attachments(msg_id):
            self.close_assistant()
            return
        if msg_id:
            try:
                chat_svc.discard_message(self.bot, msg_id, home=self.home)
            except Exception:
                log.exception("discard mid-run chatter failed for %s", self.bot)
        self.ctx["msg_id"] = None
        self.ctx["content"] = ""

    def _assistant_has_attachments(self, msg_id: str) -> bool:
        try:
            for msg in chat_svc.list_messages(self.bot, limit=20, home=self.home):
                if msg.get("id") == msg_id:
                    return bool(msg.get("attachments"))
        except Exception:
            return False
        return False

    def close_assistant(self, *, error: str | None = None) -> None:
        msg_id = self.ctx["msg_id"]
        if not msg_id:
            # Mid-run prose (or file shares) with no open bubble yet — open one
            # so user-facing text is not dropped when tools start.
            has_text = bool((self.ctx.get("content") or "").strip())
            if self.ctx.get("pending_images_md") or has_text:
                self.ensure_assistant()
                msg_id = self.ctx["msg_id"]
            else:
                return
        self.flush_pending_images(persist=False)
        content = self.ctx["content"]
        if error and not content:
            content = f"⚠️ {error}"
        # Whitespace-only turns (common before tool batches) leave timestamp-only
        # bubbles in the thread — drop the placeholder instead of finalising.
        if not error and not (content or "").strip() and not self.ctx.get(
            "pending_images_md"
        ):
            try:
                chat_svc.discard_message(self.bot, msg_id, home=self.home)
            except Exception:
                log.exception("discard empty assistant failed for %s", self.bot)
            self.ctx["msg_id"] = None
            self.ctx["content"] = ""
            self.ctx["pending_images_md"] = []
            return
        meta = {
            **self.ctx["meta_base"],
            "aborted": self.ctx["aborted"],
            "error": error or self.ctx["error"],
        }
        # Vault secret in the reply → hide the leaky bubble and steer a reformulation.
        if content and _maybe_reformulate_secret_leak(
            self.bot,
            msg_id,
            content,
            state=self.ctx,
            home=self.home,
            meta=meta,
        ):
            self.ctx["pending_images_md"] = []
            return
        chat_svc.finalize_assistant(self.bot, msg_id, content, home=self.home, meta=meta)
        # Drop only share lines that actually landed in this bubble (valid
        # files/raw). Keep the rest — the next model turn may still invent a
        # /tmp path and need repair.
        final = str(content or "")
        still = [
            md
            for md in list(self.ctx.get("pending_images_md") or [])
            if md and md not in final
        ]
        self.ctx["pending_images_md"] = still
        self.ctx["msg_id"] = None
        self.ctx["content"] = ""

    def note_compaction(self, record: dict[str, Any]) -> None:
        notice = compaction_notice(record)
        if notice is None:
            return
        text, meta = notice
        status = meta.get("status")
        if status == "running":
            self.ctx["compacting"] = True
            self.close_assistant()
        else:
            self.ctx["compacting"] = False
        msg_id = self.ctx.get("compaction_msg_id")
        try:
            if not msg_id:
                # One card for the whole threshold → overflow storm.
                try:
                    recent = chat_svc.list_messages(self.bot, limit=40, home=self.home)
                    msg_id = compaction_card_reuse_id(recent)
                except Exception:
                    log.exception(
                        "compaction card reuse lookup failed for %s", self.bot
                    )
                    msg_id = None
            # Second failure in the same storm ≈ chunked recovery failed too.
            fail_count = int(self.ctx.get("compaction_fail_count") or 0)
            if status == "error":
                fail_count += 1
                self.ctx["compaction_fail_count"] = fail_count
                if fail_count >= 2:
                    meta["hint"] = "lower_thinking"
            elif status == "done":
                self.ctx["compaction_fail_count"] = 0
            if msg_id:
                chat_svc.update_message(self.bot, msg_id, text, home=self.home, meta=meta)
            else:
                msg = chat_svc.create_message(
                    self.bot, text, role="system", meta=meta, home=self.home
                )
                msg_id = msg["id"]
            self.ctx["compaction_msg_id"] = msg_id if status == "running" else None
        except Exception:
            log.exception("compaction notice failed for %s", self.bot)

    def ensure_llm_turn_open(self) -> None:
        """Fallback clock when llm_trace has not opened a card yet."""
        if self.ctx.get("llm_turn_ensured"):
            return
        try:
            from autonomous.services import llm_turns as llm_turns_svc

            if llm_turns_svc.find_open_turn(self.bot, home=self.home):
                self.ctx["llm_turn_ensured"] = True
                return
            # No request text here — the lone user prompt is not the payload.
            # llm_trace fills request_kind=context when the extension is loaded.
            llm_turns_svc.open_turn(
                self.bot,
                request="",
                model=self.model,
                home=self.home,
            )
            self.ctx["llm_turn_ensured"] = True
        except Exception:
            log.exception("llm_turn open fallback failed for %s", self.bot)

    def on_event(self, record: dict[str, Any]) -> None:
        """Pi RPC callback — routes by ``record['type']`` via ``dispatch``."""
        touch_run_progress(self.bot)
        dispatch(record, self.handlers())

    def on_message_update(self, record: dict[str, Any]) -> None:
        self.ctx.set_phase(RunPhase.STREAMING)
        ev = record.get("assistantMessageEvent") or {}
        etype = ev.get("type")
        if etype == "text_delta":
            delta = ev.get("delta") or ""
            if delta:
                self.ensure_llm_turn_open()
                msg_id = self.ensure_assistant()
                self.ctx["content"] += delta
                # Open the gate as soon as CONTINUE streams — tools in the
                # same turn must not race message_end and get aborted.
                if _wants_guard_continue(self.ctx["content"]):
                    _release_guard_gate(
                        self.bot, state=self.ctx, from_continue=True, home=self.home
                    )
                # Never stream raw vault secrets to the UI.
                try:
                    from autonomous.services import vault as vault_svc

                    safe, hit = vault_svc.scrub_secrets(
                        self.ctx["content"], home=self.home, placeholder=""
                    )
                except Exception:
                    safe, hit = self.ctx["content"], False
                if hit:
                    try:
                        chat_svc.update_message(
                            self.bot,
                            msg_id,
                            safe,
                            home=self.home,
                            meta={
                                **self.ctx["meta_base"],
                                "streaming": True,
                            },
                        )
                    except Exception:
                        pass
                else:
                    BUS.publish(
                        "message.delta",
                        {"bot": self.bot, "id": msg_id, "delta": delta},
                        bot=self.bot,
                    )
        elif etype == "toolcall_start":
            # New model response (tool-only or mixed) — allow another APPROACH.
            self.ctx["approach_steered_turn"] = False
            # Drop mid-run status prose so the tool card is not split by a
            # chat bubble. Do not open a new llm_turn here: message_end often
            # already finalised the reflection; opening again duplicated the row.
            self.drop_mid_run_chatter()

    def on_tool_execution_start(self, record: dict[str, Any]) -> None:
        self.ctx.set_phase(RunPhase.TOOLS)
        self.drop_mid_run_chatter()
        # Seal only if a turn is still running (message_end not yet).
        # Never ensure/open here — that created a second « Réflexion »
        # with only « [tool name] » right before the tool card.
        try:
            from autonomous.services import llm_turns as llm_turns_svc

            llm_turns_svc.seal_turn_for_tools(
                self.bot,
                tool_name=str(record.get("toolName") or ""),
                home=self.home,
            )
        except Exception:
            log.exception("llm_turn tool seal failed for %s", self.bot)
        # CONTINUE may already be in the closed bubble content.
        if _wants_guard_continue(self.ctx.get("content") or ""):
            _release_guard_gate(
                self.bot, state=self.ctx, from_continue=True, home=self.home
            )
        # Same-turn tools after CONTINUE — no separate resume run needed.
        if self.ctx.get("guard_resume_task") and self.ctx.get("guard_gate") is None:
            self.ctx["guard_resume_task"] = False
        self.ctx["action_count"] = int(self.ctx.get("action_count") or 0) + 1
        limit = int(self.ctx.get("action_limit") or 1000)
        review_every = int(self.ctx.get("review_every") or 0)
        count = self.ctx["action_count"]
        # Optional per-bot run budget (continue card — never auto_approve).
        try:
            from autonomous.services import run_budgets as budget_svc

            if budget_svc.trip_if_over(
                self.bot, action_count=count, home=self.home
            ):
                self.ctx["aborted"] = True
                self.ctx["budget_tripped"] = True
                self.ctx["settled"].set()
                return
        except Exception:
            log.exception("run budget check failed for %s", self.bot)
        if count > limit:
            self.ctx["aborted"] = True
            self.ctx["error"] = (
                f"Limite d’actions atteinte ({limit} depuis le dernier "
                "message utilisateur / webhook / cron). "
                "Arrêt automatique de l’agent."
            )
            chat_svc.create_message(
                self.bot,
                f"⚠️ {self.ctx['error']}",
                role="system",
                meta={
                    "kind": "guard",
                    "max_actions": limit,
                    "action_count": count,
                },
                home=self.home,
            )
            try:
                MANAGER.abort(self.bot)
            except Exception:
                pass
            self.ctx["settled"].set()
            return
        # Blocking review: no tools after the milestone until GUARD:CONTINUE|STOP.
        if (
            self.ctx.get("guard_gate") == "awaiting"
            and int(self.ctx.get("guard_gate_count") or 0) > 0
            and count > int(self.ctx["guard_gate_count"])
        ):
            _block_tools_for_guard_gate(self.bot, state=self.ctx, home=self.home)
            return
        if self.ctx.get("guard_tools_blocked"):
            _block_tools_for_guard_gate(self.bot, state=self.ctx, home=self.home)
            return
        # New tool wave after a pack that crossed review_every: open the
        # deferred review now (lot already finished) and block this tool
        # until GUARD:CONTINUE — never open mid-lot when in_flight dips
        # to 0 while parallel siblings are still starting.
        if (
            self.ctx.get("review_due_count") is not None
            and int(self.ctx.get("tools_in_flight") or 0) == 0
            and self.ctx.get("guard_gate") != "awaiting"
        ):
            _open_deferred_review(self.bot, state=self.ctx, home=self.home)
            _block_tools_for_guard_gate(self.bot, state=self.ctx, home=self.home)
            return
        call_id = str(record.get("toolCallId") or "")
        tool_name = str(record.get("toolName") or "tool")
        args = record.get("args") if isinstance(record.get("args"), dict) else {}
        # Periodic self-check: if the milestone falls mid-pack, mark it
        # due and let the current parallel/sequential lot finish — the
        # review card + gate open when in-flight tools hit zero.
        self.ctx["tools_in_flight"] = int(self.ctx.get("tools_in_flight") or 0) + 1
        if (
            review_every > 0
            and count % review_every == 0
            and count < limit
        ):
            steered = self.ctx.setdefault("reviews_steered", set())
            # After a mid-batch gate abort, start_run rebuilds self.ctx with an
            # empty reviews_steered — without this chat check the same
            # milestone (e.g. 70) re-opens forever and the task stalls.
            already = count in steered or _review_milestone_already_posted(
                self.bot, count=count, home=self.home
            )
            if already:
                steered.add(count)
            else:
                steered.add(count)
                self.ctx["review_due_count"] = count
        from autonomous.services import desk as desk_svc

        desk_svc.prepare_vm_tool(self.bot, tool_name, home=self.home)
        if call_id and args:
            self.ctx["tool_args"][call_id] = args
        if tool_name in _HIDDEN_TOOL_CARDS:
            # Still counts toward action limit; no tool card in the thread.
            if call_id:
                self.ctx["tool_msgs"][call_id] = ""
        else:
            content = _format_tool_card(tool_name, args=args, status="running")
            meta = {
                "kind": "tool",
                "status": "running",
                "tool_name": tool_name,
                "tool_call_id": call_id,
                "args": args,
                "action_index": count,
                "action_limit": limit,
                "review_every": review_every,
            }
            meta.update(_pointer_fields(tool_name, args, "", None))
            if tool_name in _POINTER_TOOLS and self.ctx.get("last_shot_id"):
                meta["base_screenshot_id"] = self.ctx["last_shot_id"]
                if call_id:
                    self.ctx["tool_base_shot"][call_id] = self.ctx["last_shot_id"]
            msg = chat_svc.create_message(
                self.bot,
                content,
                role="event",
                meta=meta,
                home=self.home,
            )
            if call_id:
                self.ctx["tool_msgs"][call_id] = msg["id"]

    def on_tool_execution_end(self, record: dict[str, Any]) -> None:
        call_id = str(record.get("toolCallId") or "")
        tool_name = str(record.get("toolName") or "tool")
        end_args = (
            record.get("args") if isinstance(record.get("args"), dict) else {}
        )
        try:
            self.ctx["tools_in_flight"] = max(
                0, int(self.ctx.get("tools_in_flight") or 1) - 1
            )
        except Exception:
            self.ctx["tools_in_flight"] = 0
        # Pi often sends empty args on end — keep those from start.
        args = end_args or dict(self.ctx["tool_args"].get(call_id) or {})
        is_error = bool(record.get("isError"))
        if not is_error:
            pending = self.ctx.setdefault("pending_images_md", [])
            found: list[str] = []
            # Queue share markdown for the *final* assistant reply. Do NOT
            # ensure_assistant/flush here for vm_screenshot — that spawned an
            # empty image-only bubble before the LLM text. Flush on settle /
            # message_end into the real reply instead.
            if tool_name in ("files_share_image", "vm_screenshot"):
                show = True
                if tool_name == "vm_screenshot" and isinstance(args, dict):
                    if "show_in_chat" in args:
                        show = args.get("show_in_chat") is not False
                if show:
                    md = _extract_share_image_markdown(record.get("result"))
                    if md:
                        found.append(md)
                        if tool_name == "vm_screenshot":
                            self.ctx["chat_shot_pending"] = True
                            self.ctx["chat_shot_verify_used"] = False
                            self.ctx["chat_shot_post_tools"] = 0
                            note_chat_shot_pending(self.bot, True)
            found.extend(_mcp_image_markdowns(record.get("result")))
            for md in found:
                if md not in pending:
                    pending.append(md)
                if md:
                    self.ctx["last_chat_shot_md"] = md
            # files_share_image may still open a bubble early (intentional share).
            if found and tool_name == "files_share_image":
                self.ensure_assistant()
                self.flush_pending_images(persist=True)
        if (
            tool_name in ("bot_tell", "bot_ask", "bot_delegate")
            and not is_error
        ):
            to = str(args.get("to") or "").strip().lstrip("@")
            if to:
                self.ctx.setdefault("mail_sent", []).append(
                    {"tool": tool_name, "to": to}
                )
        if tool_name == "vm_terminal_exec" and not is_error:
            cmd = str((args or {}).get("command") or "").strip()
            _remember_done_shell(self.bot, cmd)
        # Same method failing again → tell the model to change method.
        # Not while the guard gate is aborting tools: those did not run.
        if not (
            self.ctx.get("aborted")
            or self.ctx.get("guard_tools_blocked")
            or self.ctx.get("guard_gate") == "awaiting"
        ):
            # Already past the ceiling: do not count another look or emit a
            # "switch method" steer. The runtime refuses the tool itself.
            latched_vision = bool(self.ctx.get("spin_aborted")) and tool_name in (
                "vm_look",
                "vm_ground",
            )
            approach_steer = None
            if not latched_vision:
                approach_details = _tool_result_details(record.get("result"))
                approach_steer = _rewrite_vision_failure_steer(
                    tool_name,
                    _approach_steer_for(
                        self.ctx,
                        tool_name,
                        args,
                        is_error=is_error,
                        details=approach_details,
                        timed_out=_tool_timed_out(
                            _tool_result_text(record.get("result")),
                            details=approach_details,
                            is_error=is_error,
                        ),
                    ),
                )
            if approach_steer:
                # Never RPC-wait on the Pi stdout thread (deadlocks the agent).
                _async_steer(self.bot, approach_steer)
            elif not is_error and tool_name == "vm_look":
                look_text = _tool_result_text(record.get("result"))
                look_details = _tool_result_details(record.get("result"))
                click_verify_steer = note_click_verify_after_look(
                    self.ctx,
                    tool_name,
                    look_text,
                    details=look_details,
                )
                if click_verify_steer:
                    note_click_verify_gate(
                        self.bot,
                        bool(self.ctx.get("spin_click_verify_pending")),
                    )
                    _async_steer(self.bot, click_verify_steer)
                    remember_spin_latch(self.bot, self.ctx)
                else:
                    setup_steer = note_desk_setup_after_look(
                        self.ctx,
                        tool_name,
                        look_text,
                        details=look_details,
                    )
                    # Setup may clear key/click/stroke gates without a new steer.
                    note_key_gate(
                        self.bot, bool(self.ctx.get("spin_key_gated"))
                    )
                    note_click_gate(
                        self.bot, bool(self.ctx.get("spin_click_gated"))
                    )
                    note_stroke_gate(
                        self.bot,
                        bool(self.ctx.get("spin_stroke_gated")),
                    )
                    remember_spin_latch(self.bot, self.ctx)
                    if setup_steer:
                        _async_steer(self.bot, setup_steer)
                    elif self.ctx.get("desk_setup_open"):
                        # Splash / New dialog still open — skip empty-surface
                        # stroke-gating (no canvas to drag yet).
                        pass
                    else:
                        user_goal = ""
                        try:
                            for msg in reversed(
                                chat_svc.list_messages(
                                    self.bot, limit=40, home=self.home
                                )
                            ):
                                if msg.get("role") == "user" and not (
                                    msg.get("meta") or {}
                                ).get("kind"):
                                    user_goal = str(msg.get("content") or "")
                                    break
                        except Exception:
                            user_goal = ""
                        empty_steer = note_empty_surface_after_stroke(
                            self.ctx,
                            tool_name,
                            look_text,
                            details=look_details,
                            user_goal=user_goal,
                        )
                        if empty_steer:
                            note_chat_shot_verify_needed(self.bot, True)
                            # Do not arm stroke-gate over an undelivered chat shot.
                            if not self.ctx.get("chat_shot_pending"):
                                note_stroke_gate(self.bot, True)
                            _async_steer(self.bot, empty_steer)
                            remember_spin_latch(self.bot, self.ctx)
                        else:
                            # Sync latch from ctx — verify clears only on positive
                            # goal confirmation inside note_empty_surface_after_stroke.
                            note_chat_shot_verify_needed(
                                self.bot,
                                bool(self.ctx.get("chat_shot_verify_needed")),
                            )
                            note_stroke_gate(
                                self.bot,
                                bool(self.ctx.get("spin_stroke_gated")),
                            )
                            remember_spin_latch(self.bot, self.ctx)
            # Soft look/key/click/shell gates after last spin steers; hop
            # hard-gate after the 2nd setsid. Cleared only on real pointer
            # progress (type / non-micro non-duplicate drag) — not toolbar clicks.
            note_vision_gate(
                self.bot,
                bool(self.ctx.get("spin_vision_gated")),
                verify_pending=bool(
                    self.ctx.get("spin_vision_verify_pending")
                ),
            )
            note_key_gate(self.bot, bool(self.ctx.get("spin_key_gated")))
            note_click_gate(self.bot, bool(self.ctx.get("spin_click_gated")))
            note_shell_gate(
                self.bot,
                bool(self.ctx.get("spin_shell_gated")),
                desk_gui_active=bool(self.ctx.get("desk_gui_active")),
            )
            note_hop_gate(
                self.bot,
                bool(self.ctx.get("spin_hop_gated")),
                launches=int(self.ctx.get("gui_launch_count") or 0),
            )
            note_stroke_gate(self.bot, bool(self.ctx.get("spin_stroke_gated")))
            note_shot_needs_look(
                self.bot, bool(self.ctx.get("spin_shot_needs_look"))
            )
            note_click_verify_gate(
                self.bot, bool(self.ctx.get("spin_click_verify_pending"))
            )
            # vm_screenshot no longer owes a bubble paste — capture is on the
            # tool card. Keep post-tool counters for verify soft-gates only.
            if not is_error:
                bump_chat_shot_post_tools(self.bot, tool_name)
                if self.ctx.get("chat_shot_pending"):
                    try:
                        self.ctx["chat_shot_post_tools"] = int(
                            self.ctx.get("chat_shot_post_tools") or 0
                        ) + (
                            1
                            if tool_name
                            in (
                                "vm_click",
                                "vm_drag",
                                "vm_key",
                                "vm_hotkey",
                                "vm_ground",
                                "vm_look",
                                "vm_clipboard_paste",
                            )
                            else 0
                        )
                    except Exception:
                        pass
            if spin_should_abort(self.ctx) and not self.ctx.get("spin_aborted"):
                # Look/ground and pointer-shell share one ceiling — stop the
                # run so a vision or xdotool loop cannot keep the bot busy.
                self.ctx["spin_aborted"] = True
                log.warning(
                    "spin ceiling hit for bot=%s look=%s shell=%s — aborting",
                    self.bot,
                    self.ctx.get("spin_look_total"),
                    self.ctx.get("spin_shell_total"),
                )
                _async_abort_settle(self.bot, self.ctx, reason="spin")
            elif (
                onboarding_memory_should_abort(self.ctx)
                and not self.ctx.get("spin_aborted")
            ):
                # Setup invent-loop: memory_propose without ask_clarify.
                self.ctx["spin_aborted"] = True
                log.warning(
                    "onboarding memory loop for bot=%s streak=%s — aborting",
                    self.bot,
                    self.ctx.get("onboarding_mem_streak"),
                )
                _async_abort_settle(
                    self.bot, self.ctx, reason="onboarding_memory_loop"
                )
            elif (
                self.ctx.get("last_shot_id")
                and not self.ctx.get("assistant_replied")
                and int(self.ctx.get("action_count") or 0)
                >= _SHOT_NO_REPLY_ABORT_AT
                and not self.ctx.get("shot_noreply_aborted")
            ):
                self.ctx["shot_noreply_aborted"] = True
                log.warning(
                    "screenshot without assistant reply after %s tools "
                    "for bot=%s — aborting",
                    self.ctx.get("action_count"),
                    self.bot,
                )
                _async_abort_settle(self.bot, self.ctx, reason="shot-noreply")
            remember_spin_latch(self.bot, self.ctx)
        if int(self.ctx.get("tools_in_flight") or 0) == 0 and not self.ctx[
            "settled"
        ].is_set():
            _schedule_post_tools_stall_watch(
                self.bot,
                self.ctx["settled"],
                ctx=self.ctx,
                home=self.home,
            )
        if tool_name not in _HIDDEN_TOOL_CARDS:
            result_text = _tool_result_text(record.get("result"))
            details = _tool_result_details(record.get("result"))
            status = "error" if is_error else "done"
            content = _format_tool_card(
                tool_name, args=args, status=status, result=result_text
            )
            timed_out = _tool_timed_out(
                result_text, details=details, is_error=is_error
            )
            meta = {
                "kind": "tool",
                "status": status,
                "tool_name": tool_name,
                "tool_call_id": call_id,
                "args": args,
                "is_error": is_error,
                "duration_ms": record.get("durationMs"),
                "timed_out": timed_out,
            }
            meta.update(
                _pointer_fields(tool_name, args, result_text, details)
            )
            shot_meta = _screenshot_fields(tool_name, result_text, details)
            meta.update(shot_meta)
            base_shot = self.ctx["tool_base_shot"].pop(call_id, None) if call_id else None
            if tool_name in _POINTER_TOOLS and base_shot:
                meta["base_screenshot_id"] = base_shot
            if shot_meta.get("screenshot_id") and not is_error:
                self.ctx["last_shot_id"] = shot_meta["screenshot_id"]
            msg_id = self.ctx["tool_msgs"].get(call_id)
            if not msg_id and call_id:
                # Recover card if on_event was briefly stolen by a double start.
                msg_id = _find_running_tool_msg(
                    self.bot, call_id, home=self.home
                ) or ""
                if msg_id:
                    self.ctx["tool_msgs"][call_id] = msg_id
            if msg_id:
                chat_svc.update_message(
                    self.bot, msg_id, content, home=self.home, meta=meta
                )
            else:
                chat_svc.create_message(
                    self.bot, content, role="event", meta=meta, home=self.home
                )

    def on_agent_settled(self, record: dict[str, Any]) -> None:
        self.ctx.set_phase(RunPhase.SETTLING)
        self.ctx["aborted"] = bool(record.get("aborted"))
        # Pack ended the turn with a review still due (no next tool wave).
        if self.ctx.get("review_due_count") and self.ctx.get("guard_gate") != "awaiting":
            _open_deferred_review(self.bot, state=self.ctx, home=self.home)
        # Flush leftover files_share_image / MCP images the model never pasted.
        if self.ctx.get("pending_images_md"):
            try:
                self.ensure_assistant()
                self.flush_pending_images(persist=True)
                self.close_assistant()
            except Exception:
                log.exception("flush pending images on settle failed for %s", self.bot)
        self.ctx["settled"].set()

    def on_message_end(self, record: dict[str, Any]) -> None:
        message_obj = record.get("message") or {}
        if message_obj.get("role") == "assistant":
            # New self.model turn: the approach steer may fire again.
            self.ctx["approach_steered_turn"] = False
            text = _message_text(message_obj)
            # Prefer the open bubble. If toolcall_start / tool_execution_start
            # already closed it — or files_attach opened a streaming orphan via
            # HTTP — reuse/create one so the final reply is not dropped.
            #
            # Mid-run text + tool calls: do not persist a chat bubble. Status
            # sentences between tools spam the thread. assistant_replied stays
            # False — settle still needs a final reply. GUARD:CONTINUE rest,
            # chat images, and files_attach cards are kept.
            if (text or "").strip():
                # Repair hallucinated /tmp/… (or bare) image links using the
                # last share markdown before we decide the shot was delivered.
                repaired = repair_assistant_image_markdown(
                    text, self._image_fallbacks()
                )
                if content_has_valid_share_image(repaired):
                    self.ctx["chat_shot_pending"] = False
                    self.ctx.pop("chat_shot_verify_used", None)
                    self.ctx.pop("chat_shot_post_tools", None)
                    self.ctx["chat_shot_verify_needed"] = True
                    clear_chat_shot_pending(self.bot)
                    note_chat_shot_verify_needed(self.bot, True)
                if _message_has_tool_calls(message_obj):
                    self.ctx["assistant_replied"] = False
                    self.ctx["content"] = repaired
                    try:
                        self.drop_mid_run_chatter()
                    except Exception:
                        log.exception(
                            "drop mid-run assistant failed for %s",
                            self.bot,
                        )
                else:
                    self.ctx["assistant_replied"] = True
                    if not self.ctx["msg_id"]:
                        self.ensure_assistant()
                    # Set content *after* ensure_assistant (it must not wipe the
                    # draft when opening a fresh placeholder).
                    self.ctx["content"] = repaired
                    self.flush_pending_images(persist=True)
            if self.ctx.get("guard_gate") == "awaiting" and text:
                if _wants_guard_continue(text):
                    _release_guard_gate(
                        self.bot,
                        state=self.ctx,
                        from_continue=True,
                        home=self.home,
                    )
                elif _wants_guard_stop(text):
                    _release_guard_gate(
                        self.bot, state=self.ctx, home=self.home
                    )
                elif (text or "").strip() and not _wants_guard_token(text):
                    # Spoke without the mandatory token — re-steer, keep gate.
                    _async_steer(self.bot, _GUARD_GATE_RETRY_STEER)
            if text and _wants_guard_stop(text):
                self.ctx["aborted"] = True
                self.ctx["error"] = (
                    "L’agent a choisi de s’arrêter (GUARD:STOP) "
                    "après la revue de progression."
                )
                try:
                    chat_svc.create_message(
                        self.bot,
                        f"⏹ {self.ctx['error']}",
                        role="system",
                        meta={
                            "kind": "guard",
                            "guard_stop": True,
                            "action_count": self.ctx.get("action_count"),
                        },
                        home=self.home,
                    )
                except Exception:
                    pass
                try:
                    MANAGER.abort(self.bot)
                except Exception:
                    pass
                self.ctx["settled"].set()
            err = message_obj.get("errorMessage")
            stop_raw = str(message_obj.get("stopReason") or "").lower()
            if err and stop_raw == "error":
                self.ctx["error"] = str(err)
                from autonomous.services import chat_attachments as attach_svc

                limit = attach_svc.parse_provider_image_limit(str(err))
                if limit is not None:
                    try:
                        attach_svc.note_provider_image_limit(
                            self.bot, self.model, limit, home=self.home
                        )
                    except Exception:
                        log.exception(
                            "remember vision limit failed for %s", self.bot
                        )
            # Empty aborted LLM turns (common after long tools) must not leave
            # the chat without a closing bubble. Count them; settle posts + retries.
            # Do not set state["error"] here — Pi often continues after one abort.
            if stop_raw == "aborted" and not (text or "").strip():
                self.ctx["llm_abort_count"] = int(
                    self.ctx.get("llm_abort_count") or 0
                ) + 1
                self.ctx["last_llm_abort_error"] = str(
                    err or "This operation was aborted"
                )
            elif (text or "").strip() or _message_has_tool_calls(message_obj):
                self.ctx["llm_abort_count"] = 0
                self.ctx.pop("last_llm_abort_error", None)
            usage = message_obj.get("usage")
            tokens_in = 0
            tokens_out = 0
            if isinstance(usage, dict):
                tokens_in = int(usage.get("input") or 0)
                tokens_out = int(usage.get("output") or 0)
                try:
                    bots_svc.add_token_usage(
                        self.bot,
                        tokens_in,
                        tokens_out,
                        home=self.home,
                    )
                except Exception:
                    log.exception("token usage update failed for %s", self.bot)
            # Seal the llm_turn card opened by llm_trace (or create one).
            try:
                from autonomous.services import llm_turns as llm_turns_svc

                llm_turns_svc.finalize_turn(
                    self.bot,
                    response=llm_turns_svc.summarize_assistant_message(
                        message_obj
                    ),
                    response_json=message_obj,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    stop_reason=str(message_obj.get("stopReason") or "")
                    or None,
                    error=str(err) if err else None,
                    model=str(
                        message_obj.get("responseModel")
                        or message_obj.get("model")
                        or self.model
                        or ""
                    )
                    or None,
                    home=self.home,
                )
                # Next provider call may open a fresh card.
                self.ctx["llm_turn_ensured"] = False
            except Exception:
                log.exception("llm_turn finalize failed for %s", self.bot)
            # Terminal text-only reply: persist the bubble now, and if Pi never
            # emits agent_settled (known hang after session write), abort soon.
            stop = str(message_obj.get("stopReason") or "").lower()
            terminal = stop in (
                "stop",
                "end_turn",
                "end-turn",
                "length",
                "max_tokens",
            )
            if (
                terminal
                and (text or "").strip()
                and not _message_has_tool_calls(message_obj)
                and not self.ctx["settled"].is_set()
            ):
                try:
                    self.close_assistant()
                except Exception:
                    log.exception(
                        "finalize terminal assistant failed for %s", self.bot
                    )

                def _settle_nudge() -> None:
                    # A terminal bubble can land while the runtime is still
                    # busy (goal check, then a continued turn). Only treat
                    # silence as a hang once the session is idle.
                    idle_s = 0.0
                    while not self.ctx["settled"].wait(timeout=1.0):
                        busy = False
                        try:
                            sess = MANAGER.get(self.bot)
                            busy = bool(sess is not None and sess.busy)
                        except Exception:
                            busy = False
                        if busy:
                            idle_s = 0.0
                            continue
                        idle_s += 1.0
                        if idle_s < 20.0:
                            continue
                        log.warning(
                            "no agent_settled after terminal reply for bot=%s — aborting",
                            self.bot,
                        )
                        try:
                            MANAGER.abort(self.bot)
                        except Exception:
                            log.exception(
                                "terminal settle abort failed for %s", self.bot
                            )
                        if not self.ctx["settled"].is_set():
                            self.ctx["settled"].set()
                        return

                threading.Thread(
                    target=_settle_nudge,
                    name=f"pi-settle-{self.bot}",
                    daemon=True,
                ).start()

    def on_auto_retry_end(self, record: dict[str, Any]) -> None:
        if record.get("success") is False and not self.ctx["settled"].is_set():
            self.ctx["error"] = self.ctx["error"] or "Pi provider failed after retries"
            self.ctx["settled"].set()
