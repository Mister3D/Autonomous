"""Aborted LLM streams must close the provider socket."""

from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from autonomous.services.agent_runtime.llm import stream_chat


class _Endpoint:
    model_ref = "local/demo"
    provider = "local"
    model_id = "demo"
    api_key = ""
    context_window = 32000
    max_tokens = 32

    def __init__(self, base: str) -> None:
        self.base_url = base
        self.chat_url = base + "/chat/completions"


class _HangHandler(BaseHTTPRequestHandler):
    started = threading.Event()
    release = threading.Event()

    def log_message(self, *_a, **_k) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n')
        self.wfile.flush()
        _HangHandler.started.set()
        _HangHandler.release.wait(timeout=8)
        try:
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            return


def _serve() -> tuple[ThreadingHTTPServer, str]:
    _HangHandler.started.clear()
    _HangHandler.release.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HangHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, f"http://{host}:{port}/v1"


def _fd_count() -> int:
    return len(os.listdir("/proc/self/fd"))


def test_abort_unblocks_hanging_provider_stream():
    server, base = _serve()
    abort = threading.Event()
    result: dict = {}

    def _run() -> None:
        result["comp"] = stream_chat(
            _Endpoint(base),
            [{"role": "user", "content": "hello"}],
            None,
            thinking="off",
            abort=abort,
        )

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    try:
        assert _HangHandler.started.wait(timeout=3)
        abort.set()
        worker.join(timeout=3)
        assert not worker.is_alive()
        assert result["comp"].stop_reason == "aborted"
    finally:
        _HangHandler.release.set()
        server.shutdown()
        server.server_close()


def test_abort_before_read_does_not_leak_fds():
    before = _fd_count()
    for _ in range(8):
        server, base = _serve()
        abort = threading.Event()
        abort.set()
        try:
            # Abort is set before stream_chat iterates the body. The socket
            # must still drop, including when the generator never starts.
            comp = stream_chat(
                _Endpoint(base),
                [{"role": "user", "content": "hello"}],
                None,
                thinking="off",
                abort=abort,
            )
            assert comp.stop_reason == "aborted"
        finally:
            _HangHandler.release.set()
            server.shutdown()
            server.server_close()
    after = _fd_count()
    assert after <= before + 4
