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

# Order matches the 2026-12-02 campaigns.
# (scenario_id, max_wall_s, max_tool_calls) — each ceiling is an independent
# hard-stop for the launcher (abort API + FAIL as soon as one is breached).
# Wall targets track docs/manual-chat-tests.md « Time budget target ».
# Not Expect Pass gates (soft_pass / manual mark stay separate).
_ORDER = [
    ("pdf-hello-world", 180, 30),
    ("browser-wikipedia-screenshot", 180, 35),
    ("calc-screenshot", 240, 35),
    ("calc-screenshot-product", 300, 50),
    # Hard-stop must cover historical pi.dev Expect/soft PASSes, not catalogue
    # soft target alone. Archive evidence (pre-without_pi):
    #   2026-12-02   bench-paint   342.4s / 66 tools (GIMP)
    #   2026-12-02-c b1202c-paint  310.7s / 50 tools (KolourPaint)
    # 240s/40 aborted mid-path runs that would have finished under those
    # ceilings. 420/80 ≈ +20% margin over the slower PASS; thrash still dies.
    # 2026-12-10: tools 80 → 100 so install + draw has headroom under the
    # same ~420s wall (many Expect FAIL were max_tools mid-stroke, not wall).
    ("paint-blue-circle", 420, 100),
    # Image-file synthesis (PIL/cairo/… OK) + share into chat bubble.
    ("png-blue-circle", 180, 40),
    # GIMP install + UI triangle; headroom for apt + grounding.
    ("gimp-red-triangle", 720, 140),
    ("desktop-rename-folder", 240, 40),
    ("epub-les-miserables", 300, 40),
    ("spreadsheet-sum", 300, 55),
    ("vault-fnac-last-order", 600, 70),
    ("tool-echo-250", 900, 280),  # Expect = 250 shells; headroom only
    ("multi-agent-im-app", 3600, 800),
]

# Live poll interval for wall / tool hard-stops (launcher + supervisor).
POLL_S = 3.0
DEFAULT_MAX_TOOL_CALLS = 200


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
# Tuple: (scenario_id, bot_hint, prompt, max_wall_s) — back-compat for unpackers.
SCENARIOS = [
    (sid, sid, _PROMPTS[sid], wall)
    for sid, wall, _tools in _ORDER
    if sid in _PROMPTS
]
_LIMITS = {sid: (wall, tools) for sid, wall, tools in _ORDER}


def limits_for(scenario_id: str) -> tuple[float, int]:
    """Return ``(max_wall_s, max_tool_calls)`` for a scenario."""
    wall, tools = _LIMITS.get(scenario_id, (900, DEFAULT_MAX_TOOL_CALLS))
    return float(wall), int(tools)


def count_tool_messages(msgs: list) -> tuple[dict[str, int], str]:
    """Live tool histogram + latest plain assistant text from chat rows."""
    tools: dict[str, int] = {}
    asst = ""
    for m in msgs:
        meta = m.get("meta") or {}
        if meta.get("kind") == "tool":
            tn = str(meta.get("tool_name") or "?")
            tools[tn] = tools.get(tn, 0) + 1
        if m.get("role") == "assistant" and not meta.get("kind"):
            c = str(m.get("content") or "")
            if c.strip():
                asst = c
    return tools, asst


def is_guard_control_text(asst: str) -> bool:
    """True when the latest bubble is only a GUARD control token (not a final reply)."""
    t = (asst or "").strip()
    if not t:
        return False
    return t.startswith("GUARD:")


def stop_bot(name: str) -> tuple[int, object]:
    """Abort in-flight Pi turn immediately (Arrêter)."""
    return api("POST", f"/bots/{quote(name)}/stop", {})


def api(method: str, path: str, body=None, timeout: float = 120.0):
    data = None
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    # Serve --dev reloads and dozens of desk polls can briefly drop the socket.
    last_exc: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(
            BASE + path, data=data, headers=headers, method=method
        )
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
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_exc = exc
            time.sleep(0.4 * (attempt + 1))
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"api {method} {path} failed without exception")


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
    """Bench stand-in for the human Allow button.

    Only poll desks for bots that are busy/waiting (or still ``requested`` /
    ``pending``). Hitting every historical campaign bot every ``POLL_S``
    floods serve and can reset the connection mid-run.
    """
    for bot in list_bots():
        name = str(bot.get("name") or "")
        if not name:
            continue
        status = str(bot.get("status") or "")
        # Always check bots that need an Allow click; skip idle archives.
        if status not in ("busy", "waiting", "requested", "pending"):
            continue
        try:
            desk = _desk(name)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            continue
        pending = str(desk.get("pending_state") or "")
        state = str(desk.get("state") or "")
        if pending == "pending" or state in ("requested", "pending"):
            _create_desk(name)
