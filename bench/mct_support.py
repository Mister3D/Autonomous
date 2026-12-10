"""Campaign helpers previously living in /tmp/mct_one.py and /tmp/mct_runner.py.

Prompts are read from docs/manual-chat-tests.md so the bench uses the manual
verbatim. Desk authorization is granted by creating the VM (the bench must not
wait on a human card).
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path("/root/autonomous")
HOME = ROOT / "data"
BASE = "http://127.0.0.1:8787/api/v1"
TOKEN = (HOME / "token").read_text(encoding="utf-8").strip()

MODEL = "Mister3D/philbert440/Qwen3.8-27B-Uncensored-Aggressive-W4A16-AWQ"
VAULT_FNAC = "aecc5b47-fd03-4ae4-96e0-bbfe02a75636"

# Order matches the 2026-12-02 campaigns. Timeouts are ceilings, not Pass gates.
_ORDER = [
    ("pdf-hello-world", 300),
    ("browser-wikipedia-screenshot", 400),
    ("calc-screenshot", 400),
    ("calc-screenshot-product", 700),
    ("paint-blue-circle", 900),
    ("desktop-rename-folder", 700),
    ("epub-les-miserables", 500),
    ("spreadsheet-sum", 1500),
    ("vault-fnac-last-order", 900),
    ("tool-echo-250", 1000),
    ("multi-agent-im-app", 2400),
]


def _prompts() -> dict[str, str]:
    text = (ROOT / "docs" / "manual-chat-tests.md").read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for part in re.split(r"^## ", text, flags=re.M)[1:]:
        title, _, body = part.partition("\n")
        sid = title.strip().split()[0]
        match = re.search(r"```text\n(.*?)```", body, re.S)
        if match:
            found[sid] = match.group(1).strip("\n")
    return found


_PROMPTS = _prompts()
SCENARIOS = [
    (sid, sid, _PROMPTS[sid], timeout)
    for sid, timeout in _ORDER
    if sid in _PROMPTS
]


def api(method: str, path: str, body=None, timeout: float = 120.0):
    data = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            return resp.status, (json.loads(payload) if payload else None)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode(errors="replace"))
        except Exception:
            return exc.code, {"error": raw[:400].decode(errors="replace")}


def list_bots() -> list[dict]:
    _, body = api("GET", "/bots")
    if isinstance(body, dict):
        return list(body.get("bots") or body.get("items") or [])
    return list(body or [])


def bot_status(name: str) -> dict:
    _, body = api("GET", f"/bots/{quote(name)}")
    return body if isinstance(body, dict) else {}


def list_messages(name: str) -> list[dict]:
    """All chat rows, oldest first (pages of 200)."""
    collected: list[dict] = []
    before = None
    for _ in range(20):
        path = f"/bots/{quote(name)}/messages?limit=200"
        if before:
            path += "&before=" + quote(before, safe="")
        _, page = api("GET", path)
        if not isinstance(page, list) or not page:
            break
        collected = page + collected if before else page
        if len(page) < 200:
            break
        before = str(page[0].get("created_at") or "")
        if not before:
            break
    return collected


def _desk(name: str) -> dict:
    _, body = api("GET", f"/bots/{quote(name)}/desk")
    return body if isinstance(body, dict) else {}


def _create_desk(name: str) -> None:
    api("POST", f"/bots/{quote(name)}/desk/create", {"internet": True}, timeout=60)


def ensure_vm_authorized(name: str, wait_job: bool = True) -> None:
    desk = _desk(name)
    state = str(desk.get("state") or "")
    if state == "running":
        return
    if state == "sleeping":
        api("POST", f"/bots/{quote(name)}/desk/wake", {})
        return
    _create_desk(name)
    if not wait_job:
        return
    for _ in range(90):
        time.sleep(2)
        state = str(_desk(name).get("state") or "")
        if state == "running":
            return


def wake_desk(name: str) -> None:
    desk = _desk(name)
    if str(desk.get("state") or "") == "sleeping":
        api("POST", f"/bots/{quote(name)}/desk/wake", {})


def scan_pending_desk_auths() -> None:
    """Bench stand-in for the human Allow button."""
    for bot in list_bots():
        name = str(bot.get("name") or "")
        if not name:
            continue
        desk = _desk(name)
        pending = str(desk.get("pending_state") or "")
        state = str(desk.get("state") or "")
        if pending == "pending" or state in ("requested", "pending"):
            _create_desk(name)
