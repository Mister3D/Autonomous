"""Streaming OpenAI-compatible chat completions (stdlib HTTP, cancellable)."""

from __future__ import annotations

import json
import logging
import socket
import threading
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from autonomous.services.agent_runtime.models import LlmEndpoint

log = logging.getLogger("autonomous.agent_runtime.llm")

TextFn = Callable[[str], None]
ToolFn = Callable[[int, dict[str, Any]], None]

_THINKING_EFFORT = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "high",
    "max": "high",
}


@dataclass
class Completion:
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    stop_reason: str = "stop"
    error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""


def reasoning_fields(level: str) -> dict[str, Any]:
    """Provider extras for a bot thinking level. Empty when the level is off."""
    lvl = (level or "medium").strip().lower()
    if lvl == "off":
        return {"chat_template_kwargs": {"enable_thinking": False}}
    effort = _THINKING_EFFORT.get(lvl)
    if not effort:
        return {}
    return {"reasoning_effort": effort}


def _http_post(
    url: str,
    body: dict[str, Any],
    *,
    api_key: str,
    abort: threading.Event | None,
) -> tuple[int, str, Any]:
    """POST JSON. Returns (status, content_type, raw_bytes_or_stream_lines).

    For ``stream=True`` the third value is a generator of decoded lines and
    the socket stays open until the generator is closed.
    """
    parts = urlsplit(url)
    scheme = parts.scheme or "http"
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "Content-Length": str(len(payload)),
        "Connection": "close",
    }
    if api_key and api_key.lower() not in ("none", "null"):
        headers["Authorization"] = f"Bearer {api_key}"
    if scheme == "https":
        import ssl
        from http.client import HTTPSConnection

        conn = HTTPSConnection(
            host, port, timeout=None, context=ssl.create_default_context()
        )
    else:
        from http.client import HTTPConnection

        conn = HTTPConnection(host, port, timeout=None)

    closed = threading.Event()

    def _kill() -> None:
        if abort is None:
            return
        while not closed.wait(0.2):
            if abort.is_set():
                try:
                    sock = getattr(conn, "sock", None)
                    if isinstance(sock, socket.socket):
                        sock.close()
                except OSError:
                    pass
                return

    if abort is not None:
        threading.Thread(target=_kill, name="llm-abort", daemon=True).start()

    def _close() -> None:
        closed.set()
        try:
            conn.close()
        except OSError:
            pass

    try:
        conn.request("POST", path, body=payload, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        ctype = resp.getheader("Content-Type") or ""
        if body.get("stream") and status < 400:
            def _lines():
                try:
                    while True:
                        if abort is not None and abort.is_set():
                            break
                        line = resp.readline()
                        if not line:
                            break
                        yield line.decode("utf-8", errors="replace")
                finally:
                    _close()

            return status, ctype, _lines()
        raw = resp.read()
        _close()
        return status, ctype, raw
    except Exception:
        _close()
        raise


def _apply_sse_line(
    line: str,
    comp: Completion,
    tool_buf: dict[int, dict[str, Any]],
    on_text: TextFn | None,
) -> None:
    raw = line.strip()
    if not raw.startswith("data:"):
        return
    data = raw[5:].strip()
    if not data or data == "[DONE]":
        return
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return
    if isinstance(obj.get("usage"), dict):
        usage = obj["usage"]
        comp.prompt_tokens = int(usage.get("prompt_tokens") or comp.prompt_tokens or 0)
        comp.completion_tokens = int(
            usage.get("completion_tokens") or comp.completion_tokens or 0
        )
    err = obj.get("error")
    if isinstance(err, dict) and err.get("message"):
        comp.error = str(err.get("message"))
        comp.stop_reason = "error"
    choices = obj.get("choices") or []
    if not choices:
        return
    choice = choices[0] if isinstance(choices[0], dict) else {}
    delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
    text = delta.get("content")
    if isinstance(text, str) and text:
        comp.text += text
        if on_text:
            on_text(text)
    for tc in delta.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        idx = int(tc.get("index") or 0)
        slot = tool_buf.setdefault(
            idx, {"id": "", "name": "", "arguments": ""}
        )
        if tc.get("id"):
            slot["id"] = str(tc["id"])
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        if fn.get("name"):
            slot["name"] += str(fn["name"])
        if fn.get("arguments"):
            slot["arguments"] += str(fn["arguments"])
    finish = str(choice.get("finish_reason") or "")
    if finish:
        if finish in ("tool_calls", "function_call"):
            comp.stop_reason = "toolUse"
        elif finish in ("length", "max_tokens"):
            comp.stop_reason = "length"
        elif finish in ("stop", "end_turn"):
            comp.stop_reason = "stop"
        else:
            comp.stop_reason = finish


def _finalize_tools(comp: Completion, tool_buf: dict[int, dict[str, Any]]) -> None:
    calls: list[dict[str, Any]] = []
    for idx in sorted(tool_buf):
        slot = tool_buf[idx]
        raw_args = slot.get("arguments") or ""
        try:
            args = json.loads(raw_args) if str(raw_args).strip() else {}
        except json.JSONDecodeError:
            args = {"_raw": raw_args}
        if not isinstance(args, dict):
            args = {"value": args}
        call_id = slot.get("id") or f"call_{idx}"
        name = str(slot.get("name") or "").strip()
        if not name:
            continue
        calls.append({"id": call_id, "name": name, "arguments": args})
    comp.tool_calls = calls
    if calls and comp.stop_reason in ("stop", ""):
        comp.stop_reason = "toolUse"


def stream_chat(
    endpoint: LlmEndpoint,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    thinking: str,
    abort: threading.Event | None = None,
    on_text: TextFn | None = None,
    max_tokens: int | None = None,
) -> Completion:
    """One streaming completion. Raises on transport failure; HTTP errors land in ``error``."""
    body: dict[str, Any] = {
        "model": endpoint.model_id,
        "messages": messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = tools
        body["parallel_tool_calls"] = True
    if max_tokens or endpoint.max_tokens:
        body["max_tokens"] = int(max_tokens or endpoint.max_tokens or 0)
    extras = reasoning_fields(thinking)
    body.update(extras)

    def _once(payload: dict[str, Any]) -> Completion:
        status, _ctype, result = _http_post(
            endpoint.chat_url,
            payload,
            api_key=endpoint.api_key,
            abort=abort,
        )
        comp = Completion(model=endpoint.model_id)
        if abort is not None and abort.is_set():
            comp.stop_reason = "aborted"
            comp.error = "This operation was aborted"
            return comp
        if status >= 400:
            raw = result if isinstance(result, (bytes, bytearray)) else b""
            text = raw.decode("utf-8", errors="replace") if raw else ""
            try:
                parsed = json.loads(text) if text else {}
            except json.JSONDecodeError:
                parsed = {}
            msg = ""
            if isinstance(parsed, dict):
                err = parsed.get("error")
                if isinstance(err, dict):
                    msg = str(err.get("message") or "")
                elif isinstance(err, str):
                    msg = err
                msg = msg or str(parsed.get("message") or "")
            comp.error = msg or text[:800] or f"HTTP {status}"
            comp.stop_reason = "error"
            return comp
        tool_buf: dict[int, dict[str, Any]] = {}
        if isinstance(result, (bytes, bytearray)):
            # Non-streaming fallback.
            try:
                obj = json.loads(result.decode("utf-8"))
            except json.JSONDecodeError:
                comp.error = result.decode("utf-8", errors="replace")[:800]
                comp.stop_reason = "error"
                return comp
            _apply_sse_line(
                "data: " + json.dumps(obj),
                comp,
                tool_buf,
                on_text,
            )
        else:
            for line in result:
                if abort is not None and abort.is_set():
                    comp.stop_reason = "aborted"
                    comp.error = comp.error or "This operation was aborted"
                    break
                _apply_sse_line(line, comp, tool_buf, on_text)
        _finalize_tools(comp, tool_buf)
        return comp

    comp = _once(body)
    # Unknown reasoning fields are common on plain OpenAI-compatible servers.
    if (
        comp.stop_reason == "error"
        and extras
        and comp.error
        and any(
            token in comp.error.lower()
            for token in ("reasoning", "enable_thinking", "chat_template", "unknown")
        )
    ):
        log.info("retrying LLM call without thinking extras (%s)", comp.error[:160])
        slim = {k: v for k, v in body.items() if k not in extras}
        comp = _once(slim)
    return comp
