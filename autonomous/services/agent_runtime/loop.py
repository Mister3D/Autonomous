"""In-process agent loop: streaming chat, tools, steers, compaction."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from autonomous.services.agent_runtime.compact import budgets, compact_messages
from autonomous.services.agent_runtime.models import LlmEndpoint, resolve_endpoint
from autonomous.services.agent_runtime.session_store import SessionStore
from autonomous.services.agent_runtime.tools import ToolRunner, known_tool_names, tool_specs
from autonomous.services.agent_runtime.vision import (
    cap_messages,
    cap_tool_results,
    vision_cap,
)
from autonomous.services.agent_runtime import llm as llm_mod
from autonomous.services.agent_runtime.goal_check import (
    GOAL_CHECK_PROMPT,
    GOAL_CONTINUE_STEER,
    MAX_GOAL_CONTINUES,
    is_guard_token_reply,
    parse_goal_verdict,
)

log = logging.getLogger("autonomous.agent_runtime")

EventFn = Callable[[dict[str, Any]], None]

# Host mid-run steers land as user messages. Several can queue during one tool
# wave; merge them into a single message (priority order) before the next LLM
# call so the model does not see conflicting HOST/APPROACH stacks.
_STEER_RANK = (
    ("guard", ("GUARD:CONTINUE", "GUARD RAIL", "GUARD:STOP")),
    ("secret", ("SECRET BLOCKED:",)),
    (
        "chat_shot",
        (
            "captured a desktop screenshot",
            "paste that image markdown",
            "chat screenshot is waiting",
            "never pasted",
        ),
    ),
    (
        "surface",
        (
            "task surface is still empty",
            "does not match the user's requested",
            "desk_surface",
        ),
    ),
    (
        "hop",
        (
            "stop hopping",
            "launched more than one desktop app",
            "third setsid",
            "setsid launch is blocked",
        ),
    ),
    (
        "finish",
        (
            "previous run was stopped after too much screen work",
            "answer the user now",
        ),
    ),
    (
        "look",
        (
            "screen reading",
            "vm_look or vm_ground",
            "do not call vm_look",
        ),
    ),
    (
        "key",
        (
            "keyboard chords",
            "flooding vm_key",
            "do not call vm_key",
            "exact key",
            "vm_key is paused",
        ),
    ),
    (
        "click",
        (
            "pointer clicks",
            "do not call vm_click",
            "clicking chrome",
            "vm_click is paused",
        ),
    ),
    (
        "shell",
        (
            "shell use",
            "pointer-injection shells",
            "driving the gui from the shell",
            "pointer-injection shells are paused",
        ),
    ),
)
_STEER_PRIORITY = {
    "guard": 100,
    "secret": 95,
    "chat_shot": 90,
    "surface": 85,
    "hop": 80,
    "finish": 75,
    "look": 50,
    "key": 40,
    "click": 40,
    "shell": 35,
    "other": 10,
}


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _steer_kind(text: str) -> str:
    low = (text or "").lower()
    for kind, needles in _STEER_RANK:
        for needle in needles:
            if needle.lower() in low:
                return kind
    return "other"


def merge_steers(steers: list[str]) -> str | None:
    """Collapse queued host steers into one user message (priority order).

    Higher-priority kinds (chat-shot / surface / hop) appear first. Near-
    duplicate bodies are dropped. Returns None when nothing remains.
    """
    cleaned: list[tuple[int, str]] = []
    seen: set[str] = set()
    for order, raw in enumerate(steers):
        text = str(raw or "").strip()
        if not text:
            continue
        key = " ".join(text.lower().split())
        if key in seen:
            continue
        seen.add(key)
        cleaned.append((order, text))
    if not cleaned:
        return None
    if len(cleaned) == 1:
        return cleaned[0][1]
    ranked = sorted(
        cleaned,
        key=lambda item: (
            -_STEER_PRIORITY.get(_steer_kind(item[1]), 10),
            item[0],
        ),
    )
    return "\n\n".join(text for _, text in ranked)


class AgentRuntime:
    """One durable session. Speaks the same events the chat host already handles."""

    def __init__(
        self,
        bot: str,
        *,
        session_id: str,
        model: str,
        home: Path | None,
        emit: EventFn,
    ) -> None:
        self.bot = bot
        self.session_id = session_id
        self.model = (model or "").strip()
        self.home = home
        self.emit = emit
        self.thinking = "medium"
        self.abort_event = threading.Event()
        self._lock = threading.Lock()
        self._busy = False
        self._steers: list[str] = []
        self._turn: threading.Thread | None = None
        self.store = SessionStore(bot, session_id, home=home)
        self._closed = False
        self._goal_continues = 0

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def handle(self, command: str, fields: dict[str, Any]) -> dict[str, Any]:
        if command == "get_state":
            return {
                "success": True,
                "data": {"model": self.model, "thinking": self.thinking},
            }
        if command == "set_model":
            model_id = str(fields.get("modelId") or "").strip()
            provider = str(fields.get("provider") or "").strip()
            self.model = f"{provider}/{model_id}" if provider and model_id else model_id
            return {"success": True, "data": {"model": self.model}}
        if command == "set_thinking_level":
            self.thinking = str(fields.get("level") or "medium").strip() or "medium"
            return {"success": True, "data": {"level": self.thinking}}
        if command == "steer":
            message = str(fields.get("message") or "")
            if message.strip():
                with self._lock:
                    self._steers.append(message)
            return {"success": True}
        if command == "prompt":
            with self._lock:
                if self._busy:
                    return {
                        "success": False,
                        "error": "Agent is already processing",
                    }
                self._busy = True
                self.abort_event.clear()
            self._turn = threading.Thread(
                target=self._run_turn,
                args=(str(fields.get("message") or ""), fields.get("images")),
                name=f"agent-{self.bot}",
                daemon=True,
            )
            self._turn.start()
            return {"success": True}
        return {"success": False, "error": f"unknown command {command}"}

    def abort(self) -> None:
        self.abort_event.set()

    def close(self) -> None:
        self._closed = True
        self.abort_event.set()
        thread = self._turn
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=1.5)
        if self.busy:
            self._emit({"type": "agent_settled", "aborted": True, "reason": "session_stopped"})
            with self._lock:
                self._busy = False

    def _emit(self, record: dict[str, Any]) -> None:
        try:
            self.emit(record)
        except Exception:
            log.exception("agent event handler failed for %s", self.bot)

    def _freeze_system(self) -> None:
        if self.store.system:
            return
        from autonomous.services.pi_rpc import (
            _BASE_SYSTEM_PROMPT,
            build_append_system_prompt,
        )

        is_manager = False
        try:
            from autonomous.services import bots as bots_svc

            row = bots_svc.get_bot(self.bot, home=self.home)
            is_manager = bool(row.get("is_manager"))
            self.thinking = bots_svc.normalize_thinking_level(row.get("thinking"))
        except Exception:
            log.exception("bot row for system prompt failed for %s", self.bot)
        append = build_append_system_prompt(
            self.bot, home=self.home, is_manager=is_manager
        )
        system = _BASE_SYSTEM_PROMPT
        if append:
            system = system + "\n\n" + append
        self.store.set_system(system)

    def _take_steers(self) -> list[str]:
        with self._lock:
            found = list(self._steers)
            self._steers.clear()
        return found

    def _append_merged_steers(self) -> None:
        """Drain the steer queue into at most one user message before `_complete`."""
        merged = merge_steers(self._take_steers())
        if merged:
            self.store.append({"role": "user", "content": merged})

    def _run_turn(self, message: str, images: Any) -> None:
        aborted = False
        self._goal_continues = 0
        try:
            self._freeze_system()
            self.store.append(self._user_message(message, images))
            while not self.abort_event.is_set() and not self._closed:
                self._append_merged_steers()
                self._maybe_compact()
                if self.abort_event.is_set():
                    aborted = True
                    break
                comp = self._complete()
                if comp is None:
                    aborted = True
                    break
                if (
                    comp.stop_reason == "error"
                    and not comp.tool_calls
                    and self._compact_after_overflow(comp.error)
                ):
                    comp = self._complete()
                    if comp is None:
                        aborted = True
                        break
                if comp.stop_reason == "aborted" or self.abort_event.is_set():
                    aborted = True
                    self._emit_message_end(comp, aborted=True)
                    break
                self._emit_message_end(comp, aborted=False)
                if comp.stop_reason == "error" and not comp.tool_calls:
                    break
                if not comp.tool_calls:
                    if self._goal_says_continue(comp):
                        self.store.append(
                            {"role": "user", "content": GOAL_CONTINUE_STEER}
                        )
                        continue
                    break
                self._run_tools(comp.tool_calls)
                if self.abort_event.is_set():
                    aborted = True
                    break
        except Exception as exc:
            log.exception("agent turn failed for %s", self.bot)
            self._emit(
                {
                    "type": "message_end",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": ""}],
                        "stopReason": "error",
                        "errorMessage": str(exc),
                        "usage": {"input": 0, "output": 0},
                        "responseModel": self.model,
                    },
                }
            )
        finally:
            # Clear busy before the host observes settle, otherwise the next
            # prompt (queue drain) is rejected as "already processing".
            with self._lock:
                self._busy = False
            self._emit(
                {
                    "type": "agent_settled",
                    "aborted": aborted or self.abort_event.is_set(),
                }
            )

    def _user_message(self, message: str, images: Any) -> dict[str, Any]:
        blocks: list[dict[str, Any]] = []
        if message:
            blocks.append({"type": "text", "text": message})
        for img in images or []:
            if not isinstance(img, dict):
                continue
            mime = str(img.get("mimeType") or img.get("mime") or "image/png")
            data = img.get("data")
            if not data:
                continue
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{data}"},
                }
            )
        if len(blocks) == 1 and blocks[0].get("type") == "text":
            return {"role": "user", "content": message}
        if not blocks:
            return {"role": "user", "content": message}
        return {"role": "user", "content": blocks}

    def _provider_messages(self) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        if self.store.system:
            messages.append({"role": "system", "content": self.store.system})
        names_by_id = _tool_names_by_call_id(self.store.messages)
        for msg in self.store.messages:
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or None,
                        "tool_calls": msg["tool_calls"],
                    }
                )
            elif role in ("tool", "toolResult"):
                messages.append(_provider_tool_message(msg, names_by_id))
            else:
                messages.append({"role": role, "content": msg.get("content") or ""})
        return _pair_orphan_tool_results(messages)

    def _compact_after_overflow(self, error: str | None) -> bool:
        window = _overflow_context_window(error)
        if window is None:
            return False
        before = len(self.store.messages)
        self._maybe_compact(context_window=window, force=True)
        return len(self.store.messages) < before or (
            bool(self.store.messages)
            and str(self.store.messages[0].get("content") or "").startswith(
                "[compacted context]"
            )
        )

    def _maybe_compact(
        self, *, context_window: int | None = None, force: bool = False
    ) -> None:
        try:
            endpoint = resolve_endpoint(self.model)
        except Exception:
            return
        reserve, keep_tokens = budgets()
        from autonomous.services.llm_heavy_gate import estimate_tokens

        window = int(context_window or endpoint.context_window or 0)
        if window <= 0:
            window = endpoint.context_window
        if not force and estimate_tokens(self.store.messages) + reserve <= window:
            return
        head, tail = _split_recent(self.store.messages, keep_tokens)
        if not head:
            return
        before = estimate_tokens(self.store.messages)
        self._emit({"type": "compaction_start", "reason": "threshold"})
        error = ""
        details: dict[str, Any] = {}
        try:
            def summarize(prompt: str) -> str:
                # Compaction must finish even if the turn is soft-aborted
                # (queued composer message, Stop after the fact). Context is
                # already full — cancelling the summary leaves the session stuck.
                try:
                    from autonomous.services.agent.slot import touch_run_progress

                    touch_run_progress(self.bot)
                except Exception:
                    pass
                comp = llm_mod.stream_chat(
                    endpoint,
                    [
                        {
                            "role": "system",
                            "content": "You write durable conversation checkpoints. No tools.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    None,
                    thinking=self.thinking,
                    abort=None,
                    max_tokens=2048,
                )
                if comp.error and not comp.text:
                    raise RuntimeError(comp.error)
                return comp.text

            summary_only, details = _summarize_head(head, summarize)
            self.store.replace_messages(summary_only + tail)
        except Exception as exc:
            error = str(exc)
            log.warning("compaction failed for %s: %s", self.bot, exc)
            if "lowering the thinking" not in error.lower():
                error = (
                    "chunked compaction recovery failed; try lowering the thinking "
                    f"level and retry. {error}"
                )
        after = 0
        try:
            after = estimate_tokens(self.store.messages)
        except Exception:
            after = 0
        result: dict[str, Any] = {
            "tokensBefore": before,
            "estimatedTokensAfter": after,
            "details": details,
        }
        # Never mark compaction as user-cancelled: soft abort during/after
        # summarize must not surface as « résumé annulé ».
        self._emit(
            {
                "type": "compaction_end",
                "reason": "threshold",
                "aborted": False,
                "errorMessage": error,
                "result": result,
            }
        )

    def _complete(self):
        try:
            endpoint = resolve_endpoint(self.model)
        except Exception as exc:
            from autonomous.services.agent_runtime.llm import Completion

            comp = Completion(stop_reason="error", error=str(exc), model=self.model)
            return comp
        from autonomous.services import chat_attachments as attach_svc

        cap = vision_cap(
            self.bot,
            home=self.home,
            fallback=attach_svc.max_images_per_prompt(
                home=self.home, bot=self.bot, model_ref=self.model
            ),
        )
        messages = cap_tool_results(cap_messages(self._provider_messages(), cap))
        tools = tool_specs()
        payload = {
            "model": endpoint.model_id,
            "messages": messages,
            "tools": tools,
            "parallel_tool_calls": True,
        }
        self._trace(payload)
        lease_id = self._acquire_gate(endpoint, payload)
        text_started = False

        def on_text(delta: str) -> None:
            nonlocal text_started
            text_started = True
            self._emit(
                {
                    "type": "message_update",
                    "assistantMessageEvent": {"type": "text_delta", "delta": delta},
                }
            )

        try:
            comp = llm_mod.stream_chat(
                endpoint,
                messages,
                tools,
                thinking=self.thinking,
                abort=self.abort_event,
                on_text=on_text,
            )
        finally:
            self._release_gate(lease_id)
        if comp.tool_calls:
            self._emit(
                {
                    "type": "message_update",
                    "assistantMessageEvent": {
                        "type": "toolcall_start",
                        "toolCall": {
                            "id": comp.tool_calls[0]["id"],
                            "name": comp.tool_calls[0]["name"],
                        },
                    },
                }
            )
        return comp

    def _goal_says_continue(self, comp: Any) -> bool:
        """Ask YES/NO whether the user objective is done. NO → keep the turn."""
        if self.abort_event.is_set() or self._closed:
            return False
        if self._goal_continues >= MAX_GOAL_CONTINUES:
            return False
        if is_guard_token_reply(getattr(comp, "text", "") or ""):
            return False
        if self._goal_check_blocked():
            return False
        verdict = self._ask_goal_verdict()
        if self.abort_event.is_set() or self._closed:
            return False
        if verdict is False:
            self._goal_continues += 1
            log.info(
                "goal check NO for %s — continue %s/%s",
                self.bot,
                self._goal_continues,
                MAX_GOAL_CONTINUES,
            )
            return True
        return False

    def _goal_check_blocked(self) -> bool:
        try:
            from autonomous.services.agent.waits import has_pending_human_wait

            if has_pending_human_wait(self.bot, home=self.home):
                return True
        except Exception:
            log.exception("goal check wait lookup failed for %s", self.bot)
        try:
            from autonomous.services import run_budgets as budget_svc

            if budget_svc.pending_card(self.bot, home=self.home):
                return True
        except Exception:
            log.exception("goal check budget lookup failed for %s", self.bot)
        return False

    def _ask_goal_verdict(self) -> bool | None:
        """Hidden YES/NO call. Fail open (None) on transport or parse errors."""
        try:
            endpoint = resolve_endpoint(self.model)
        except Exception:
            return None
        from autonomous.services import chat_attachments as attach_svc

        cap = vision_cap(
            self.bot,
            home=self.home,
            fallback=attach_svc.max_images_per_prompt(
                home=self.home, bot=self.bot, model_ref=self.model
            ),
        )
        messages = cap_tool_results(cap_messages(self._provider_messages(), cap))
        messages.append({"role": "user", "content": GOAL_CHECK_PROMPT})
        payload = {
            "model": endpoint.model_id,
            "messages": messages,
            "max_tokens": 32,
        }
        lease_id = self._acquire_gate(endpoint, payload)
        try:
            check = llm_mod.stream_chat(
                endpoint,
                messages,
                None,
                thinking="off",
                abort=self.abort_event,
                on_text=None,
                max_tokens=32,
            )
        except Exception:
            log.exception("goal check failed for %s", self.bot)
            return None
        finally:
            self._release_gate(lease_id)
        try:
            from autonomous.services import bots as bots_svc

            bots_svc.add_token_usage(
                self.bot,
                int(check.prompt_tokens or 0),
                int(check.completion_tokens or 0),
                home=self.home,
            )
        except Exception:
            log.exception("goal check token usage failed for %s", self.bot)
        if check.stop_reason == "aborted" or self.abort_event.is_set():
            return None
        if check.error and not (check.text or "").strip():
            return None
        return parse_goal_verdict(check.text)

    def _trace(self, payload: dict[str, Any]) -> None:
        try:
            from autonomous.paths import bot_pi_dir
            from autonomous.services import llm_turns as llm_turns_svc

            folder = bot_pi_dir(self.bot, self.home) / "llm_turns"
            folder.mkdir(parents=True, exist_ok=True)
            name = f"req_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.json"
            path = folder / name
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            llm_turns_svc.open_turn(
                self.bot,
                request_file=f"llm_turns/{name}",
                request_kind="provider",
                home=self.home,
                model=self.model,
            )
            try:
                from autonomous.services.agent.slot import touch_run_progress

                touch_run_progress(self.bot)
            except Exception:
                pass
        except Exception:
            log.exception("llm trace failed for %s", self.bot)

    def _acquire_gate(self, endpoint: LlmEndpoint, payload: dict[str, Any]) -> str | None:
        try:
            from autonomous.services.llm_heavy_gate import acquire, estimate_tokens

            lease = acquire(
                self.bot,
                estimate_tokens(payload),
                model=endpoint.model_ref or self.model,
                home=self.home,
                wait_sec=20,
            )
            return lease.get("lease_id")
        except Exception:
            log.info("llm gate fail-open for %s", self.bot)
            return None

    def _release_gate(self, lease_id: str | None) -> None:
        if not lease_id:
            return
        try:
            from autonomous.services.llm_heavy_gate import release

            release(lease_id)
        except Exception:
            log.exception("llm gate release failed for %s", self.bot)

    def _emit_message_end(self, comp: Any, *, aborted: bool) -> None:
        content: list[dict[str, Any]] = []
        if comp.text:
            content.append({"type": "text", "text": comp.text})
        tool_calls_store = []
        for call in comp.tool_calls or []:
            content.append(
                {
                    "type": "toolCall",
                    "id": call["id"],
                    "name": call["name"],
                    "arguments": call["arguments"],
                }
            )
            tool_calls_store.append(
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                    },
                }
            )
        stop = "aborted" if aborted else (comp.stop_reason or "stop")
        self.store.append(
            {
                "role": "assistant",
                "content": comp.text or None,
                "tool_calls": tool_calls_store or None,
            }
        )
        self._emit(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "content": content,
                    "stopReason": stop,
                    "errorMessage": comp.error,
                    "usage": {
                        "input": int(comp.prompt_tokens or 0),
                        "output": int(comp.completion_tokens or 0),
                    },
                    "responseModel": comp.model or self.model,
                },
            }
        )

    def _run_tools(self, calls: list[dict[str, Any]]) -> None:
        from autonomous.services.agent_runtime.api import ToolApi
        from autonomous.services.pi_rpc import _pi_session_env

        env = _pi_session_env(self.bot, self.home)
        api = ToolApi(
            base=env.get("AUTONOMOUS_API_BASE") or "",
            token=env.get("AUTONOMOUS_TOKEN") or "",
            bot=self.bot,
            abort=self.abort_event,
        )
        runner = ToolRunner(api)
        sequential = any(call.get("name") == "batch_sequential" for call in calls)
        known = known_tool_names()

        def _one(call: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int, bool]:
            name = str(call.get("name") or "")
            args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
            if self.abort_event.is_set():
                return (
                    call,
                    {
                        "content": [{"type": "text", "text": "aborted"}],
                        "details": {"error": True, "aborted": True},
                    },
                    0,
                    True,
                )
            from autonomous.services.agent.spin_latch import refuse_latched_tool

            refusal, stop_run = refuse_latched_tool(self.bot, name, args)
            if refusal:
                if stop_run:
                    self.abort_event.set()
                return (
                    call,
                    {
                        "content": [{"type": "text", "text": refusal}],
                        "details": {"error": True, "spin_blocked": True},
                    },
                    0,
                    True,
                )
            if name not in known:
                result = {
                    "content": [{"type": "text", "text": f"Unknown tool {name}"}],
                    "details": {"error": True},
                }
            else:
                result = runner.execute(name, args)
            return call, result, 0, bool((result.get("details") or {}).get("error"))

        if sequential or len(calls) == 1:
            for call in calls:
                if self.abort_event.is_set():
                    return
                self._emit_tool_start(call)
                started = time.monotonic()
                _call, result, _ignored, is_error = _one(call)
                self._finish_tool(call, result, int((time.monotonic() - started) * 1000), is_error)
            return

        for call in calls:
            self._emit_tool_start(call)
        started_at = {call["id"]: time.monotonic() for call in calls}
        finished: dict[str, tuple[dict[str, Any], dict[str, Any], int, bool]] = {}
        with ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
            futures = {pool.submit(_one, call): call for call in calls}
            for fut in as_completed(futures):
                call, result, _ignored, is_error = fut.result()
                elapsed = int((time.monotonic() - started_at.get(call["id"], time.monotonic())) * 1000)
                finished[str(call.get("id"))] = (call, result, elapsed, is_error)
                self._emit_tool_end(call, result, elapsed, is_error)
        for call in calls:
            item = finished.get(str(call.get("id")))
            if item:
                self._store_tool_result(item[0], item[1])

    def _emit_tool_start(self, call: dict[str, Any]) -> None:
        self._emit(
            {
                "type": "tool_execution_start",
                "toolCallId": call.get("id"),
                "toolName": call.get("name"),
                "args": call.get("arguments") or {},
            }
        )

    def _finish_tool(
        self,
        call: dict[str, Any],
        result: dict[str, Any],
        duration_ms: int,
        is_error: bool,
    ) -> None:
        self._emit_tool_end(call, result, duration_ms, is_error)
        self._store_tool_result(call, result)

    def _emit_tool_end(
        self,
        call: dict[str, Any],
        result: dict[str, Any],
        duration_ms: int,
        is_error: bool,
    ) -> None:
        self._emit(
            {
                "type": "tool_execution_end",
                "toolCallId": call.get("id"),
                "toolName": call.get("name"),
                "args": call.get("arguments") or {},
                "isError": is_error,
                "result": result,
                "durationMs": duration_ms,
            }
        )

    def _store_tool_result(self, call: dict[str, Any], result: dict[str, Any]) -> None:
        content = result.get("content")
        text = ""
        if isinstance(content, list):
            text = "\n".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        elif isinstance(content, str):
            text = content
        self.store.append(
            {
                "role": "tool",
                "tool_call_id": call.get("id"),
                "name": call.get("name"),
                "content": text,
            }
        )


def _tool_call_name(call: Any) -> str:
    if not isinstance(call, dict):
        return ""
    fn = call.get("function")
    if isinstance(fn, dict) and fn.get("name"):
        return str(fn.get("name") or "")
    return str(call.get("name") or "")


def _tool_names_by_call_id(messages: list[dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for call in msg.get("tool_calls") or []:
            call_id = str((call or {}).get("id") or "")
            name = _tool_call_name(call)
            if call_id and name:
                names[call_id] = name
    return names


def _provider_tool_message(
    msg: dict[str, Any], names_by_id: dict[str, str]
) -> dict[str, Any]:
    """OpenAI tool row Muse Glimmer can render: always a name, plus the call id."""
    call_id = msg.get("tool_call_id") or msg.get("toolCallId") or ""
    call_id = str(call_id).strip()
    name = str(msg.get("name") or msg.get("toolName") or "").strip()
    if not name and call_id:
        name = names_by_id.get(call_id, "")
    if not name:
        name = "tool"
    out: dict[str, Any] = {
        "role": "tool",
        "name": name,
        "content": msg.get("content") or "",
    }
    if call_id:
        out["tool_call_id"] = call_id
    return out


_OVERFLOW_WINDOW_RE = re.compile(
    r"context(?: window)?[^\d]{0,40}\((\d+)\)",
    re.IGNORECASE,
)


def _overflow_context_window(error: str | None) -> int | None:
    """Real provider window from an overflow error, or None."""
    text = str(error or "")
    lowered = text.lower()
    if "context window" not in lowered and "exceeds the context" not in lowered:
        return None
    matches = [int(n) for n in _OVERFLOW_WINDOW_RE.findall(text)]
    if matches:
        return matches[-1]
    return None


def _pair_orphan_tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give every tool result a preceding assistant tool_call.

    Compaction can keep a tail that starts on a tool row whose call was
    summarized away. Some Muse Glimmer frontends drop ``name`` and
    ``tool_call_id``, then reject that orphan with
    ``tool message has no name and no matching tool_call_id``.
    """
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    invented = 0
    for msg in messages:
        role = msg.get("role")
        if role == "assistant":
            for call in msg.get("tool_calls") or []:
                call_id = str((call or {}).get("id") or "").strip()
                if call_id:
                    seen.add(call_id)
            out.append(msg)
            continue
        if role != "tool":
            out.append(msg)
            continue
        row = dict(msg)
        call_id = str(row.get("tool_call_id") or "").strip()
        name = str(row.get("name") or "tool").strip() or "tool"
        if not call_id:
            invented += 1
            call_id = f"call_orphan_{invented}"
            row["tool_call_id"] = call_id
        if call_id not in seen:
            out.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": "{}"},
                        }
                    ],
                }
            )
            seen.add(call_id)
        out.append(row)
    return out


def _split_recent(
    messages: list[dict[str, Any]], keep_tokens: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from autonomous.services.agent_runtime.compact import align_tool_tail_start
    from autonomous.services.llm_heavy_gate import estimate_tokens

    kept: list[dict[str, Any]] = []
    used = 0
    for msg in reversed(messages):
        used += estimate_tokens(msg)
        kept.append(msg)
        if used >= keep_tokens and len(kept) >= 2:
            break
    kept.reverse()
    start = align_tool_tail_start(messages, len(messages) - len(kept))
    if start <= 0:
        return [], messages
    return messages[:start], messages[start:]


def _summarize_head(head: list[dict[str, Any]], summarize: Callable[[str], str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from autonomous.services.agent_runtime.compact import render_transcript

    prompt = (
        "<conversation>\n"
        + render_transcript(head)
        + "\n</conversation>\n\n"
        "Create a structured context checkpoint summary that another LLM will use to continue the work.\n"
    )
    from autonomous.services.agent_runtime.compact import STRUCTURE_HINT

    try:
        text = (summarize(prompt + STRUCTURE_HINT) or "").strip()
        passes = 1
        chunked = False
    except Exception:
        text = ""
        passes = 1
        chunked = False
    if not text:
        rewritten, details = compact_messages(head, summarize, keep_recent=max(1, min(4, len(head) // 2)))
        # The helper already returns a checkpoint plus a recent tail of the head.
        return rewritten, details
    checkpoint = [
        {
            "role": "user",
            "content": (
                "[compacted context]\n"
                + text
                + "\n\nContinue the task from this checkpoint. Do not repeat it back."
            ),
        },
        {
            "role": "assistant",
            "content": "Understood. I will continue from the checkpoint.",
        },
    ]
    return checkpoint, {"passes": passes, "chunked": chunked, "recovery": False}
