"""Web search and page fetch for the agent.

Search uses `ddgs` (the actively maintained successor of duckduckgo-search,
https://pypi.org/project/ddgs/). It is a project dependency in pyproject.toml;
install.sh and `pip install -e .` install it. The import stays lazy so a
missing package is reported by the tool instead of crashing the hub.
Fetch uses the stdlib.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

log = logging.getLogger("autonomous.agent_runtime.web")

_TAG_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.I | re.S)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = data.strip()
        if text:
            self.parts.append(text)


def _ddgs_class() -> Any | None:
    try:
        from ddgs import DDGS  # type: ignore
    except ImportError:
        return None
    return DDGS


def ddgs_available() -> bool:
    return _ddgs_class() is not None


def search_web(query: str, *, max_results: int = 5) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query is required"}
    ddgs_cls = _ddgs_class()
    if ddgs_cls is None:
        return {
            "ok": False,
            "error": (
                "web_search needs the Python package ddgs "
                "(project dependency; install.sh or pip install -e .). "
                "It is not installed in this environment."
            ),
        }
    limit = max(1, min(10, int(max_results or 5)))
    try:
        with ddgs_cls() as client:
            rows = list(client.text(q, max_results=limit))
    except Exception as exc:
        log.warning("ddgs search failed: %s", exc)
        return {"ok": False, "error": f"web_search failed: {exc}"}
    hits = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        hits.append(
            {
                "title": str(row.get("title") or ""),
                "url": str(row.get("href") or row.get("url") or ""),
                "snippet": str(row.get("body") or row.get("snippet") or ""),
            }
        )
    return {"ok": True, "query": q, "hits": hits}


def _public_http_url(url: str) -> str | None:
    raw = (url or "").strip()
    parts = urlparse(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
        ):
            return None
    return raw


def fetch_url(url: str, *, max_chars: int = 12000, timeout: float = 20.0) -> dict[str, Any]:
    safe = _public_http_url(url)
    if not safe:
        return {"ok": False, "error": "Only public http(s) URLs can be fetched."}
    req = Request(
        safe,
        headers={
            "User-Agent": "AutonomousBot/1.0 (+https://github.com/Mister3D/Autonomous)",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
        },
    )
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310 — public URL checked
            ctype = resp.headers.get("Content-Type") or ""
            raw = resp.read(1_000_000)
            final = resp.geturl()
    except (URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "error": f"fetch_content failed: {exc}"}
    text = raw.decode("utf-8", errors="replace")
    if "html" in ctype.lower() or text.lstrip().startswith("<"):
        text = _TAG_RE.sub(" ", text)
        parser = _TextExtractor()
        try:
            parser.feed(text)
        except Exception:
            parser.parts = [text]
        text = "\n".join(parser.parts)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    cap = max(500, min(50000, int(max_chars or 12000)))
    clipped = text[:cap]
    return {
        "ok": True,
        "url": final or safe,
        "content_type": ctype,
        "text": clipped,
        "truncated": len(text) > cap,
    }
