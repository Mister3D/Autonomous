"""HTTP client for agent tools — same routes the former Pi extensions called."""

from __future__ import annotations

import json
import logging
import socket
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("autonomous.agent_runtime.api")

NOT_CONFIGURED = "Autonomous API not configured for this Pi session."


@dataclass
class ApiResult:
    ok: bool
    status: int
    data: Any


def _split_url(url: str) -> tuple[str, str, int, str]:
    parts = urlsplit(url)
    scheme = parts.scheme or "http"
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return scheme, host, port, path


def request_json(
    method: str,
    url: str,
    *,
    token: str,
    body: Any = None,
    timeout: float | None = 120.0,
    abort: threading.Event | None = None,
) -> ApiResult:
    """One JSON API call. ``abort`` closes the socket so Stop can unblock a tool."""
    if abort is not None and abort.is_set():
        return ApiResult(False, 0, {"error": "aborted"})
    scheme, host, port, path = _split_url(url)
    payload = None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Connection": "close",
    }
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(payload))
    try:
        if scheme == "https":
            import ssl

            conn_cls = __import__("http.client", fromlist=["HTTPSConnection"]).HTTPSConnection
            conn = conn_cls(host, port, timeout=timeout, context=ssl.create_default_context())
        else:
            from http.client import HTTPConnection

            conn = HTTPConnection(host, port, timeout=timeout)
    except OSError as exc:
        return ApiResult(False, 0, {"error": str(exc)})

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
        threading.Thread(target=_kill, name="agent-api-abort", daemon=True).start()
    try:
        conn.request(method.upper(), path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = int(resp.status)
        ctype = resp.getheader("Content-Type") or ""
        if "application/json" in ctype:
            try:
                data = json.loads(raw.decode("utf-8")) if raw else None
            except json.JSONDecodeError:
                data = {"message": raw.decode("utf-8", errors="replace")}
        else:
            data = {"message": raw.decode("utf-8", errors="replace")}
        if abort is not None and abort.is_set():
            return ApiResult(False, status, {"error": "aborted"})
        return ApiResult(200 <= status < 300, status, data)
    except Exception as exc:
        if abort is not None and abort.is_set():
            return ApiResult(False, 0, {"error": "aborted"})
        log.debug("agent API %s %s failed: %s", method, url, exc)
        return ApiResult(False, 0, {"error": str(exc)})
    finally:
        closed.set()
        try:
            conn.close()
        except OSError:
            pass


class ToolApi:
    """Bound to one bot token and the serve base URL."""

    def __init__(
        self,
        *,
        base: str,
        token: str,
        bot: str,
        abort: threading.Event | None = None,
    ) -> None:
        self.base = (base or "").rstrip("/")
        self.token = token
        self.bot = bot
        self.abort = abort or threading.Event()

    @property
    def configured(self) -> bool:
        return bool(self.base and self.token and self.bot)

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        timeout: float | None = 120.0,
    ) -> ApiResult:
        if not self.configured:
            return ApiResult(False, 0, {"error": NOT_CONFIGURED})
        if not path.startswith("/"):
            path = "/" + path
        return request_json(
            method,
            self.base + path,
            token=self.token,
            body=body,
            timeout=timeout,
            abort=self.abort,
        )

    def aborted(self) -> bool:
        return self.abort.is_set()

    def wait(self, seconds: float) -> bool:
        """Sleep up to ``seconds``. Returns True if aborted."""
        return self.abort.wait(timeout=seconds)
