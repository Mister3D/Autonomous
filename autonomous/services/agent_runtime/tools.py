"""Agent tools. Descriptions come from the catalogue; execute calls the HTTP API."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import quote, urlencode

from autonomous.services.agent_runtime.api import NOT_CONFIGURED, ToolApi
from autonomous.services.agent_runtime.catalog import load_catalogue, openai_tools
from autonomous.services.agent_runtime.web_search import fetch_url, search_web
from autonomous.services.diy_desktop import (
    diy_desktop_refusal,
    diy_desktop_refusal_for_content,
)
from autonomous.services.gui_input import gui_input_refusal

log = logging.getLogger("autonomous.agent_runtime.tools")

WEB_TOOLS: list[dict[str, Any]] = [
    {
        "name": "web_search",
        "description": (
            "Search the public web (ddgs metasearch: DuckDuckGo and other engines, "
            "no API key). Use for facts, documentation, and current pages. "
            "Do not invent URLs or snippets. Then fetch_content on a result you will cite."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "max_results": {
                    "type": "number",
                    "description": "How many hits (1–10, default 5)",
                },
            },
            "required": ["query"],
            "additionalProperties": True,
        },
    },
    {
        "name": "fetch_content",
        "description": (
            "Fetch a public http(s) page and return visible text. "
            "Use after web_search, or when the user gave a URL. "
            "Does not run inside the VM browser and does not send cookies."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Absolute http(s) URL"},
                "max_chars": {
                    "type": "number",
                    "description": "Max characters of extracted text (default 12000)",
                },
            },
            "required": ["url"],
            "additionalProperties": True,
        },
    },
]


def text_result(text: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "details": details or {},
    }


def err_message(data: Any, status: int) -> str:
    if isinstance(data, dict):
        return str(data.get("message") or data.get("error") or f"HTTP {status}")
    return f"HTTP {status}"


def _q(path: str) -> str:
    return quote(path or ".", safe="")


class ToolRunner:
    def __init__(self, api: ToolApi) -> None:
        self.api = api

    def execute(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        params = args if isinstance(args, dict) else {}
        fn = getattr(self, f"tool_{name}", None)
        if fn is None:
            return text_result(f"Unknown tool {name}", {"error": True})
        try:
            return fn(params)
        except Exception as exc:
            log.exception("tool %s failed", name)
            return text_result(f"{name} failed: {exc}", {"error": True})

    # -- waits --------------------------------------------------------------

    def _poll_until(
        self,
        path: str,
        *,
        interval: float = 1.5,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        import time

        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.api.aborted():
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if self.api.wait(interval):
                return None
            res = self.api.call("GET", path, timeout=30)
            if not res.ok or not isinstance(res.data, dict):
                continue
            state = str(res.data.get("state") or "")
            if state and state != "pending":
                return res.data
        return None

    def _request_and_wait_desk(self, reason: str) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        bot = quote(self.api.bot, safe="")
        desk0 = self.api.call("GET", f"/bots/{bot}/desk", timeout=30)
        state = str((desk0.data or {}).get("state") or "") if desk0.ok else ""
        if state == "running":
            return text_result(
                "Desk already running — no authorization needed.",
                {"ok": True, "state": "running"},
            )
        if state == "sleeping":
            woke = self.api.call("POST", f"/bots/{bot}/desk/wake", {}, timeout=60)
            if woke.ok and str((woke.data or {}).get("state") or "") == "running":
                return text_result(
                    "Desk was sleeping — woken automatically. Continue with VM tools.",
                    {"ok": True, "state": "running", "woken": True},
                )
        posted = self.api.call(
            "POST",
            f"/bots/{bot}/desk/request",
            {"reason": reason},
            timeout=30,
        )
        if not posted.ok:
            return text_result(err_message(posted.data, posted.status), {"error": True})
        while not self.api.aborted():
            if self.api.wait(2.0):
                break
            st = self.api.call("GET", f"/bots/{bot}/desk", timeout=30)
            if not st.ok or not isinstance(st.data, dict):
                continue
            desk = st.data
            if desk.get("state") == "running":
                return text_result(
                    "User authorized the desk — now running. Continue with VM tools.",
                    {
                        "ok": True,
                        "state": "running",
                        "message_id": (posted.data or {}).get("message_id"),
                    },
                )
            if desk.get("pending_state") == "denied":
                return text_result(
                    "User denied desk authorization. Do not invent a workaround.",
                    {"ok": False, "error": True, "state": "denied"},
                )
        return text_result(
            "Aborted while waiting for desk authorization.",
            {"error": True, "state": "aborted"},
        )

    # -- web ----------------------------------------------------------------

    def tool_web_search(self, params: dict[str, Any]) -> dict[str, Any]:
        found = search_web(
            str(params.get("query") or ""),
            max_results=int(params.get("max_results") or 5),
        )
        if not found.get("ok"):
            return text_result(str(found.get("error") or "web_search failed"), {"error": True})
        hits = found.get("hits") or []
        if not hits:
            return text_result(f"No web results for: {found.get('query')}", {"ok": True, "hits": []})
        lines = [f"Web search — {len(hits)} hit(s) for « {found.get('query')} »:"]
        for hit in hits:
            lines.append(f"- {hit.get('title')}\n  {hit.get('url')}\n  {hit.get('snippet')}")
        return text_result("\n".join(lines), {"ok": True, "hits": hits})

    def tool_fetch_content(self, params: dict[str, Any]) -> dict[str, Any]:
        found = fetch_url(
            str(params.get("url") or ""),
            max_chars=int(params.get("max_chars") or 12000),
        )
        if not found.get("ok"):
            return text_result(str(found.get("error") or "fetch_content failed"), {"error": True})
        note = " (truncated)" if found.get("truncated") else ""
        text = f"Fetched {found.get('url')}{note}\n\n{found.get('text')}"
        return text_result(text, {"ok": True, "url": found.get("url")})

    def tool_batch_sequential(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        return text_result(
            "Sequential batch. The other tools in this response run one after another. "
            "Their results arrive together on the next model call.",
            {"mode": "sequential"},
        )

    # -- files --------------------------------------------------------------

    def tool_files_list(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or ".").strip() or "."
        res = self.api.call(
            "GET",
            f"/bots/{quote(self.api.bot, safe='')}/files?path={_q(path)}",
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        entries = res.data if isinstance(res.data, list) else []
        if not entries:
            return text_result(f"(empty) {path}", {"path": path, "entries": []})
        lines = []
        for entry in entries:
            kind = "dir " if entry.get("is_dir") else "file"
            size = "" if entry.get("is_dir") else f" {entry.get('size') or 0}B"
            lines.append(f"{kind}\t{entry.get('path')}{size}")
        return text_result("\n".join(lines), {"path": path, "entries": entries})

    def tool_files_read(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        if not path:
            return text_result("path required", {"error": True})
        res = self.api.call(
            "GET",
            f"/bots/{quote(self.api.bot, safe='')}/files/content?path={_q(path)}",
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        content = str(data.get("content") or "")
        return text_result(content or "(empty file)", {"path": path, "size": data.get("size")})

    def tool_files_write(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        if not path:
            return text_result("path required", {"error": True})
        content = "" if params.get("content") is None else str(params.get("content"))
        from autonomous.services.agent.spin_latch import latch_desk_gui_active

        diy = diy_desktop_refusal_for_content(
            content,
            desk_gui_active=latch_desk_gui_active(self.api.bot),
        )
        if diy:
            return text_result(diy, {"error": True, "code": "diy_desktop_refused"})
        res = self.api.call(
            "PUT",
            f"/bots/{quote(self.api.bot, safe='')}/files/content",
            {"path": path, "content": content},
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Wrote {data.get('path') or path} ({data.get('size') if data.get('size') is not None else len(content)} bytes)",
            {"entry": data},
        )

    def tool_files_mkdir(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        name = str(params.get("name") or "").strip()
        if not name:
            return text_result("name required", {"error": True})
        parent = str(params.get("path") or ".").strip() or "."
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/files/mkdir",
            {"path": parent, "name": name},
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(f"Created directory {data.get('path') or name}", {"entry": data})

    def tool_files_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        if not path or path == ".":
            return text_result(
                "Refuse to delete ~/files root — give a relative path.",
                {"error": True},
            )
        res = self.api.call(
            "DELETE",
            f"/bots/{quote(self.api.bot, safe='')}/files?path={_q(path)}",
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        return text_result(f"Deleted {path}", {"path": path, "ok": True})

    def tool_files_share_image(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        if not path:
            return text_result("path required", {"error": True})
        body: dict[str, Any] = {"path": path}
        caption = str(params.get("caption") or "").strip()
        if caption:
            body["caption"] = caption
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/files/share",
            body,
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        md = str(data.get("markdown") or "").strip()
        text = (
            f"Paste this exact markdown into your reply (inline image):\n\n{md}"
            if md
            else f"Image ready: {data.get('url') or path}"
        )
        return text_result(text, {**data, "ok": True})

    def tool_files_attach(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        if not path:
            return text_result("path required", {"error": True})
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/files/attach",
            {"path": path},
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Attached {data.get('name') or path} to your reply bubble (download card).",
            {**data, "ok": True},
        )

    def tool_files_claim_mail(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Autonomous API not configured.")
        path = str(params.get("path") or "").strip()
        dest = str(params.get("dest") or "").strip()
        if not path or not dest:
            return text_result("path and dest required", {"error": True})
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/files/claim-mail",
            {"path": path, "dest": dest},
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(f"Moved mail attachment to {data.get('path') or dest}.", {**data, "ok": True})

    # -- vm -----------------------------------------------------------------

    def tool_vm_desk_status(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        bot = quote(self.api.bot, safe="")
        res = self.api.call("GET", f"/bots/{bot}")
        if not res.ok:
            return text_result(f"Cannot load bot: {err_message(res.data, res.status)}")
        data = res.data if isinstance(res.data, dict) else {}
        desk = data.get("desk") if isinstance(data.get("desk"), dict) else None
        lines = [
            f"bot: {self.api.bot}",
            f"capability: {data.get('capability') or 'none'}",
            f"desk.state: {(desk or {}).get('state') or 'none'}",
            f"container: {(desk or {}).get('container_id') or '—'}",
        ]
        if desk and desk.get("last_error"):
            lines.append(f"last_error: {desk.get('last_error')}")
        lines.append("internet: off" if data.get("internet") is False else "internet: on")
        cap = data.get("capability") or "none"
        desk_state = (desk or {}).get("state") or "none"
        if desk_state == "sleeping":
            lines.append(
                "Desk is sleeping. VM tools (vm_terminal_exec, screenshot, browser…) wake it "
                "automatically — do NOT call vm_request_desk just to wake."
            )
        elif cap == "none" or not desk or desk_state != "running":
            lines.append(
                "Desk not ready. Call vm_request_desk — "
                "that tool BLOCKS until the user authorizes. Do NOT call other tools meanwhile."
            )
        return text_result(
            "\n".join(lines),
            {"capability": data.get("capability"), "desk_state": (desk or {}).get("state")},
        )

    def tool_vm_request_desk(self, params: dict[str, Any]) -> dict[str, Any]:
        reason = str(params.get("reason") or "").strip() or (
            "Le bot a besoin de sa VM (terminal et écran) pour continuer."
        )
        return self._request_and_wait_desk(reason)

    def _share_screenshot_markdown(self, data: dict[str, Any]) -> str:
        """Build chat markdown via files/share (same path as the TypeScript tool)."""
        shot_id = str(data.get("id") or data.get("screenshot_id") or "").strip()
        rel = str(data.get("path") or "").strip()
        if not rel and shot_id:
            rel = f".autonomous/screenshots/{shot_id}.png"
        if not rel:
            return ""
        w, h = data.get("width"), data.get("height")
        caption = (
            f"Capture {w}×{h}"
            if isinstance(w, int) and isinstance(h, int) and w and h
            else "Capture d’écran"
        )
        share = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/files/share",
            {"path": rel, "caption": caption},
            timeout=30,
        )
        if not share.ok or not isinstance(share.data, dict):
            return ""
        return str(share.data.get("markdown") or "").strip()

    def _format_screenshot(self, data: dict[str, Any], show: bool, extra: str = "") -> dict[str, Any]:
        markdown = str(data.get("markdown") or "").strip()
        if show and not markdown:
            # Screen API does not return markdown; share the PNG like vm.ts.
            markdown = self._share_screenshot_markdown(data)
        shot_id = data.get("id") or data.get("screenshot_id")
        path = str(data.get("path") or "").strip()
        url = str(data.get("url") or "").strip()
        w = data.get("width") or "?"
        h = data.get("height") or "?"
        text = f"Screenshot captured {w}×{h}.\n"
        if shot_id:
            text += f"id: {shot_id}\n"
        if path:
            text += f"path: {path}\n"
        if url:
            text += f"url: {url}\n"
        if show:
            text += (
                "Show this capture to the user IN your assistant reply: paste the markdown "
                "below where you want the image to appear (same pattern as files_share_image). "
                "Do not tell the user to open the tool row — the picture belongs in your message.\n"
            )
            if markdown:
                text += f"Paste this markdown into your reply:\n{markdown}\n"
            text += (
                "NEXT REQUIRED: paste that markdown into your assistant reply now. "
                "You never see the pixels — one optional vm_look (colour / shape / "
                "on-screen text) is enough before you describe the capture; do not "
                "stack another chat screenshot or keep clicking/dragging until the "
                "user sees this one.\n"
            )
        else:
            text += "Silent capture (show_in_chat=false) — not for the user reply.\n"
        text += "(PNG is never attached to the model — use vm_ground for pixel localization.)"
        if extra:
            text += "\n" + extra
        details: dict[str, Any] = {
            "ok": True,
            "screenshot_id": shot_id,
            "path": path,
            "url": url,
            "width": data.get("width"),
            "height": data.get("height"),
            "markdown": markdown,
        }
        return text_result(text, details)

    def tool_vm_screenshot(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        show = params.get("show_in_chat") is not False
        bot = quote(self.api.bot, safe="")
        path = f"/bots/{bot}/screen/screenshot"
        res = self.api.call("POST", path, {"show_in_chat": show}, timeout=60)
        if not res.ok:
            code = ""
            if isinstance(res.data, dict):
                code = str(res.data.get("code") or res.data.get("error_code") or "")
            hint = err_message(res.data, res.status)
            if code in ("no_capability", "desk_not_running"):
                wait = self._request_and_wait_desk("Screenshot impossible sans VM.")
                if (wait.get("details") or {}).get("state") == "running":
                    retry = self.api.call("POST", path, {"show_in_chat": show}, timeout=60)
                    if retry.ok and isinstance(retry.data, dict):
                        return self._format_screenshot(
                            retry.data, show, "(Desk was authorized during this call.)"
                        )
                    hint = err_message(retry.data, retry.status)
                else:
                    return wait
            return text_result(hint, {"error": True, "code": code})
        data = res.data if isinstance(res.data, dict) else {}
        return self._format_screenshot(data, show)

    def tool_vm_look(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {"show_in_chat": False}
        if params.get("question"):
            body["question"] = str(params["question"])
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/screen/describe",
            body,
            timeout=120,
        )
        if not res.ok:
            return text_result(f"vm_look failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        if data.get("ok") is False:
            why = str(data.get("text") or err_message(data, res.status) or "").strip()
            return text_result(
                f"vm_look refused: {why}" if why else "vm_look refused.",
                {"error": True, "code": data.get("code") or "dom_observe_required"},
            )
        return text_result(
            str(data.get("text") or "(no description)"),
            {"ok": True, "screenshot_id": data.get("screenshot_id")},
        )

    def tool_vm_ground(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {
            "instruction": params.get("instruction"),
            "verify": params.get("verify") is not False,
            "check_exists": True,
            "show_in_chat": params.get("show_in_chat") is not False,
        }
        if params.get("action_hint"):
            body["action_hint"] = params.get("action_hint")
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/screen/ground",
            body,
            timeout=180,
        )
        if not res.ok:
            return text_result(
                f"vm_ground failed: {err_message(res.data, res.status)}",
                {"error": True},
            )
        data = res.data if isinstance(res.data, dict) else {}
        if not data.get("ok"):
            lines = [
                "Grounding failed (ok=false). Do NOT click or invent coordinates.",
                f"status: {data.get('status') or '?'}",
            ]
            if data.get("error"):
                lines.append(f"error: {data.get('error')}")
            if data.get("grounder_raw"):
                lines.append(f"grounder: {data.get('grounder_raw')}")
            lines.append(
                "NEXT: do not ground the same toolbar/palette icon again — "
                "use that app's menus or vm_key chords (Ctrl+…, Alt+…). "
                "Stay on this app until one vm_look shows the task cannot be done here."
            )
            return text_result("\n".join(lines), {"ok": False, "status": data.get("status"), "error": data.get("error")})
        action = str(data.get("action") or "click")
        lines = [
            "Grounding ok — no gesture performed yet.",
            f"action: {action}",
            f"x: {data.get('x')}",
            f"y: {data.get('y')}",
        ]
        if data.get("x2") is not None:
            lines.extend([f"x2: {data.get('x2')}", f"y2: {data.get('y2')}"])
        if data.get("direction"):
            lines.append(f"direction: {data.get('direction')}")
        verifier = data.get("verifier") if isinstance(data.get("verifier"), dict) else {}
        if verifier.get("answer"):
            lines.append(f"verifier: {verifier.get('answer')}")
        if data.get("source") == "snapshot":
            lines.append(
                "This point is the snapshot screen= point. vm_click it now. "
                "Do not vm_look or vm_ground again before that click."
            )
        if action == "drag":
            lines.append(
                "NEXT REQUIRED: call vm_drag with these x,y,x2,y2 (press–drag–release). Do NOT vm_click."
            )
        elif action in ("click", "left_double", "right_single"):
            lines.append("NEXT: call vm_click with these x,y (unless you need another ground).")
        instr = str(params.get("instruction") or "")
        import re

        if re.search(r"\b(digit|key|button)\b", instr, re.I) and re.search(r"\b[0-9]\b", instr):
            lines.append(
                "TIP: for a multi-digit number or formula, focus the display once then "
                "vm_type the whole string — do not ground every digit."
            )
        return text_result(
            "\n".join(lines),
            {
                "ok": True,
                "action": action,
                "x": data.get("x"),
                "y": data.get("y"),
                "x2": data.get("x2"),
                "y2": data.get("y2"),
                "screenshot_id": data.get("screenshot_id"),
            },
        )

    def _screen(self, name: str, body: dict[str, Any], *, timeout: float = 60) -> Any:
        return self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/screen/{name}",
            body,
            timeout=timeout,
        )

    def tool_vm_click(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._screen(
            "click",
            {
                "x": round(float(params.get("x") or 0)),
                "y": round(float(params.get("y") or 0)),
                "button": str(params.get("button") or "left").lower(),
            },
        )
        if not res.ok:
            return text_result(f"vm_click failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        head = (
            f"Moved the pointer to ({data.get('x')},{data.get('y')}) (hover)."
            if data.get("button") == "move"
            else f"Clicked {data.get('button') or 'left'} at ({data.get('x')},{data.get('y')})."
        )
        tip = ""
        if data.get("button") != "move":
            tip = (
                "\nNEXT: if this click selected a toolbar/palette/tool control, "
                "ONE vm_look to confirm the mode before vm_drag. Wrong mode → "
                "menus/vm_key chords — do not re-ground the same icon strip."
            )
        page = f"\n\n{data.get('page')}" if data.get("page") else ""
        return text_result(
            head + tip + page,
            {"ok": True, "x": data.get("x"), "y": data.get("y"), "button": data.get("button")},
        )

    def tool_vm_type(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        method = "paste" if str(params.get("method") or "type").lower() == "paste" else "type"
        res = self._screen("type", {"text": str(params.get("text") or ""), "method": method})
        if not res.ok:
            return text_result(f"vm_type failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Typed {data.get('chars')} char(s) via {data.get('method')}.",
            {"ok": True, "chars": data.get("chars"), "method": data.get("method")},
        )

    def tool_vm_scroll(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {"dy": round(float(params.get("dy") or 0))}
        if params.get("x") is not None:
            body["x"] = round(float(params["x"]))
        if params.get("y") is not None:
            body["y"] = round(float(params["y"]))
        res = self._screen("scroll", body)
        if not res.ok:
            return text_result(f"vm_scroll failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        page = f"\n\n{data.get('page')}" if data.get("page") else ""
        return text_result(
            f"Scrolled dy={data.get('dy')} at ({data.get('x') or 0},{data.get('y') or 0})." + page,
            {"ok": True, "dy": data.get("dy")},
        )

    def tool_vm_key(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        repeats = max(1, min(int(params.get("repeats") or 1), 50))
        res = self._screen("key", {"key": str(params.get("key") or ""), "repeats": repeats})
        if not res.ok:
            return text_result(f"vm_key failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        page = f"\n\n{data.get('page')}" if data.get("page") else ""
        return text_result(
            f"Key {data.get('key')} ×{data.get('repeats')}." + page,
            {"ok": True, "key": data.get("key"), "repeats": data.get("repeats")},
        )

    def tool_vm_drag(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body = {
            "x": round(float(params.get("x") or 0)),
            "y": round(float(params.get("y") or 0)),
            "x2": round(float(params.get("x2") or 0)),
            "y2": round(float(params.get("y2") or 0)),
        }
        res = self._screen("drag", body)
        if not res.ok:
            return text_result(f"vm_drag failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        page = f"\n\n{data.get('page')}" if data.get("page") else ""
        return text_result(
            f"Dragged ({data.get('x')},{data.get('y')}) → ({data.get('x2')},{data.get('y2')})."
            "\nNEXT: if this stroke was the task goal, call vm_look once to verify "
            "colour and shape before claiming success. "
            "If the stroke did not appear, focus the target window (wmctrl -a) "
            "and drag on the document/canvas area — not toolbar chrome."
            + page,
            {"ok": True, "x": data.get("x"), "y": data.get("y"), "x2": data.get("x2"), "y2": data.get("y2")},
        )

    def tool_vm_terminal_exec(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        command = str(params.get("command") or "").strip()
        if not command:
            return text_result("command is required")
        refusal = gui_input_refusal(command)
        if refusal:
            return text_result(refusal, {"error": True, "code": "gui_input_refused"})
        from autonomous.services.agent.spin_latch import latch_desk_gui_active

        diy = diy_desktop_refusal(
            command,
            desk_gui_active=latch_desk_gui_active(self.api.bot),
        )
        if diy:
            return text_result(diy, {"error": True, "code": "diy_desktop_refused"})
        timeout = max(1, min(int(float(params.get("timeout") or 30)), 600))
        bot = quote(self.api.bot, safe="")

        def _exec() -> Any:
            return self.api.call(
                "POST",
                f"/bots/{bot}/terminal/exec",
                {"command": command, "timeout": timeout},
                timeout=timeout + 20,
            )

        res = _exec()
        if self.api.aborted() or (res.status == 0 and isinstance(res.data, dict) and res.data.get("error") == "aborted"):
            return text_result(
                f"[timeout after {timeout}s] The timeout stopped this command.",
                {"error": True, "timed_out": True},
            )
        if not res.ok:
            code = ""
            if isinstance(res.data, dict):
                code = str(res.data.get("error_code") or res.data.get("code") or "")
            hint = err_message(res.data, res.status)
            if code in ("no_capability", "desk_not_running"):
                wait = self._request_and_wait_desk("Commande VM impossible sans bureau.")
                if (wait.get("details") or {}).get("state") == "running":
                    retry = _exec()
                    if retry.ok and isinstance(retry.data, dict):
                        output = str(retry.data.get("output") or "")
                        body = f"\n{output}" if output else "\n(no output)"
                        return text_result(
                            f"$ {command}\nexit_code={retry.data.get('exit_code')}{body}\n(Desk was authorized during this call.)",
                            {"exit_code": retry.data.get("exit_code"), "log_id": retry.data.get("id")},
                        )
                    hint = err_message(retry.data, retry.status)
                else:
                    return wait
            return text_result(hint, {"error": True, "code": code})
        data = res.data if isinstance(res.data, dict) else {}
        output = str(data.get("output") or "")
        body = f"\n{output}" if output else "\n(no output)"
        return text_result(
            f"$ {command}\nexit_code={data.get('exit_code')}{body}",
            {"exit_code": data.get("exit_code"), "log_id": data.get("id")},
        )

    # -- browser ------------------------------------------------------------

    def _browser(self, method: str, leaf: str, body: dict[str, Any] | None = None) -> Any:
        return self.api.call(
            method,
            f"/bots/{quote(self.api.bot, safe='')}/browser/{leaf}",
            body,
            timeout=90,
        )

    def tool_browser_tabs(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser("GET", "tabs")
        if not res.ok:
            return text_result(f"browser_tabs failed: {err_message(res.data, res.status)}", {"error": True})
        pages = (res.data or {}).get("pages") if isinstance(res.data, dict) else []
        pages = pages or []
        lines = [f"{i + 1}. {p.get('title') or '(no title)'} — {p.get('url') or ''}" for i, p in enumerate(pages)]
        text = f"Chrome pages:\n{chr(10).join(lines)}" if lines else "No Chrome page targets."
        return text_result(text, {"ok": True, "pages": pages})

    def tool_browser_switch_tab(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser(
            "POST",
            "switch_tab",
            {
                "index": float(params["index"]) if params.get("index") is not None else 0,
                "match": str(params.get("match") or ""),
            },
        )
        if not res.ok or (isinstance(res.data, dict) and res.data.get("ok") is False):
            return text_result(f"browser_switch_tab failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Active tab is now: {data.get('title') or '(no title)'} — {data.get('url') or ''}",
            {"ok": True},
        )

    def tool_browser_close_tab(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser(
            "POST",
            "close_tab",
            {
                "index": float(params["index"]) if params.get("index") is not None else 0,
                "match": str(params.get("match") or ""),
            },
        )
        if not res.ok or (isinstance(res.data, dict) and res.data.get("ok") is False):
            return text_result(f"browser_close_tab failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        pages = data.get("pages") if isinstance(data.get("pages"), list) else []
        lines = [f"{i + 1}. {p.get('title') or '(no title)'} — {p.get('url') or ''}" for i, p in enumerate(pages)]
        return text_result(
            f"Closed {data.get('closed') or 'tab'}. Remaining tabs:\n" + "\n".join(lines),
            {"ok": True},
        )

    def tool_browser_navigate(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        url = str(params.get("url") or "").strip()
        res = self._browser("POST", "navigate", {"url": url})
        if not res.ok:
            return text_result(f"browser_navigate failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        page = f"\n\n{data.get('page')}" if data.get("page") else ""
        return text_result(
            f"Navigated to {data.get('navigated') or url}." + page,
            {"ok": True, "navigated": data.get("navigated")},
        )

    def tool_browser_wait_load(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {}
        if params.get("timeout") is not None:
            body["timeout"] = params.get("timeout")
        res = self._browser("POST", "wait_load", body)
        if not res.ok:
            return text_result(f"browser_wait_load failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(str(data.get("message") or data.get("text") or "Page load settled."), {"ok": True, **data})

    def tool_browser_reset_session(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser("POST", "reset_session", {})
        if not res.ok:
            return text_result(f"browser_reset_session failed: {err_message(res.data, res.status)}", {"error": True})
        return text_result("Browser session reset.", {"ok": True})

    def _browser_read(self, leaf: str, params: dict[str, Any], label: str) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {}
        if params.get("max_chars") is not None:
            body["max_chars"] = params.get("max_chars")
        if params.get("selector"):
            body["selector"] = str(params.get("selector"))
        res = self._browser("POST", leaf, body)
        if not res.ok:
            return text_result(f"{label} failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        text = data.get("text") or data.get("html") or data.get("content") or json.dumps(data, ensure_ascii=False)[:8000]
        return text_result(str(text), {"ok": True})

    def tool_browser_text(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._browser_read("text", params, "browser_text")

    def tool_browser_links(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser("POST", "links", {})
        if not res.ok:
            return text_result(f"browser_links failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        links = data.get("links") if isinstance(data.get("links"), list) else data
        if isinstance(links, list):
            lines = []
            for link in links[:80]:
                if isinstance(link, dict):
                    lines.append(f"- {link.get('text') or ''} → {link.get('href') or link.get('url') or ''}")
                else:
                    lines.append(f"- {link}")
            return text_result("\n".join(lines) or "(no links)", {"ok": True, "links": links})
        return text_result(json.dumps(data, ensure_ascii=False)[:8000], {"ok": True})

    def tool_browser_html(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._browser_read("html", params, "browser_html")

    def tool_browser_scroll(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser(
            "POST",
            "scroll",
            {
                "dy": float(params["dy"]) if params.get("dy") is not None else 600,
                "dx": float(params["dx"]) if params.get("dx") is not None else 0,
            },
        )
        if not res.ok:
            return text_result(f"browser_scroll failed: {err_message(res.data, res.status)}", {"error": True})
        pos = (res.data or {}).get("position") if isinstance(res.data, dict) else {}
        pos = pos or {}
        return text_result(
            f"Scrolled. position y={pos.get('y', '?')} height={pos.get('height', '?')}.",
            {"ok": True, "position": pos},
        )

    def tool_browser_snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {
            "max_elements": float(params["max_elements"]) if params.get("max_elements") is not None else 60
        }
        if params.get("query"):
            body["query"] = str(params["query"])
        res = self._browser("POST", "snapshot", body)
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("ok") is False:
            return text_result(f"browser_snapshot failed: {err_message(res.data, res.status)}", {"error": True})
        els = data.get("elements") if isinstance(data.get("elements"), list) else []
        lines = [
            "Click with vm_click at screen= (real mouse). Never browser_click_selector.",
            f"url: {data.get('url') or '?'}",
            f"title: {data.get('title') or '?'}",
            f"scrollY: {data.get('scrollY', '?')} / height: {data.get('scrollHeight', '?')} (viewport {data.get('innerHeight', '?')})",
            f"controls: {data.get('count', len(els))}",
            "",
        ]
        overlays = data.get("overlays") if isinstance(data.get("overlays"), list) else []
        if overlays:
            lines.append("!! BLOCKING OVERLAY — vm_click its screen= point first (real mouse), then snapshot again:")
            for ov in overlays:
                lines.append(f"   [{ov.get('kind')}] \"{str(ov.get('text') or '')[:200]}\"")
                for control in ov.get("controls") or []:
                    screen = control.get("screen") or {}
                    lines.append(
                        f"   - {control.get('tag')} \"{str(control.get('text') or '')[:60]}\" screen={screen.get('x')},{screen.get('y')}"
                    )
            lines.append("")
        for el in els:
            bits = [
                "[offscreen]" if el.get("in_viewport") is False else "[in-view]",
                f"[COVERED by {el.get('occluded_by')}]" if el.get("occluded_by") else "",
                "[FOCUSED]" if el.get("focused") else "",
                f"[filled {el.get('filled')} chars]" if isinstance(el.get("filled"), (int, float)) else "",
                el.get("tag") or "?",
                f"type={el.get('type')}" if el.get("type") else "",
                f"role={el.get('role')}" if el.get("role") else "",
                f"\"{str(el.get('text'))[:80]}\"" if el.get("text") else "",
                f"name={el.get('name')}" if el.get("name") else "",
                f"→ {str(el.get('href'))[:100]}" if el.get("href") else "",
                f"screen={el['screen'].get('x')},{el['screen'].get('y')}" if isinstance(el.get("screen"), dict) else "",
            ]
            lines.append("- " + " ".join(b for b in bits if b))
        if not els:
            lines.append(
                "(no control in the top document. If a form or widget is visible, "
                "call browser_frames_snapshot. If it is only drawn, vm_ground it. "
                "Do not invent a coordinate.)"
            )
        if data.get("text"):
            lines.extend(["", "Visible text:", str(data.get("text"))[:800]])
        return text_result("\n".join(lines), {"ok": True, "count": data.get("count"), "scrollY": data.get("scrollY")})

    def tool_browser_frames_snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        body: dict[str, Any] = {
            "max_elements": float(params["max_elements"]) if params.get("max_elements") is not None else 60
        }
        if params.get("query"):
            body["query"] = str(params["query"])
        res = self._browser("POST", "frames_snapshot", body)
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("ok") is False:
            return text_result(
                f"browser_frames_snapshot failed: {err_message(res.data, res.status)}",
                {"error": True},
            )
        lines = [
            f"url: {data.get('url') or '?'}",
            f"chrome_h: {data.get('chrome_h', '?')}",
            f"controls: {data.get('count', 0)}",
        ]
        if data.get("query_fallback"):
            lines.append(
                "NOTE: nothing matched your query — showing ALL controls instead "
                "(a widget is often not named what you expect; run this tool WITHOUT query)."
            )
        lines.append("")
        for fr in data.get("frames") or []:
            fb = fr.get("box_screen") or {}
            lines.append(f"## {fr.get('type') or 'frame'} {str(fr.get('url') or '')[:100]}")
            elements = fr.get("elements") or []
            if (
                fr.get("type") == "iframe"
                and not elements
                and isinstance(fb, dict)
                and float(fb.get("w") or 0) > 40
                and float(fb.get("h") or 0) > 20
            ):
                lines.append(
                    "- (no readable controls: the widget is drawn inside the iframe — "
                    "vm_look, then vm_ground its checkbox or button. Do not click the box center.)"
                )
            for el in elements:
                center = el.get("center_screen") or {}
                bits = [
                    el.get("tag") or "?",
                    f"class={str(el.get('className'))[:60]}" if el.get("className") else "",
                    f"id={el.get('id')}" if el.get("id") else "",
                    f"\"{str(el.get('text'))[:60]}\"" if el.get("text") else "",
                    f"screen={center.get('x')},{center.get('y')}" if center.get("x") is not None else "",
                ]
                lines.append("- " + " ".join(b for b in bits if b))
            lines.append("")
        return text_result("\n".join(lines), {"ok": True, "count": data.get("count"), "chrome_h": data.get("chrome_h")})

    def tool_browser_click_selector(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result(NOT_CONFIGURED)
        res = self._browser("POST", "click_selector", {"selector": str(params.get("selector") or "")})
        data = res.data if isinstance(res.data, dict) else {}
        if not res.ok or data.get("ok") is False:
            return text_result(
                f"browser_click_selector failed: {err_message(res.data, res.status)}",
                {"error": True},
            )
        return text_result(
            f"Clicked {data.get('tag') or 'element'}: {str(data.get('text') or '')[:80]}",
            {"ok": True, "tag": data.get("tag")},
        )

    # -- vault --------------------------------------------------------------

    def _vault_wait(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Vault unavailable: Autonomous API env not set for this Pi session.")
        created = self.api.call(
            "POST",
            "/vault/requests",
            {"bot": self.api.bot, "kind": kind, **payload},
        )
        if not created.ok:
            return text_result(f"Failed to create vault request: {err_message(created.data, created.status)}")
        req = created.data if isinstance(created.data, dict) else {}
        if req.get("state") and req.get("state") != "pending":
            return text_result(self._vault_redact(req), {"request_id": req.get("id"), "state": req.get("state")})
        while not self.api.aborted():
            if self.api.wait(1.5):
                break
            polled = self.api.call("GET", f"/vault/requests/{req.get('id')}")
            if not polled.ok or not isinstance(polled.data, dict):
                continue
            req = polled.data
            if req.get("state") and req.get("state") != "pending":
                return text_result(
                    self._vault_redact(req),
                    {"request_id": req.get("id"), "state": req.get("state")},
                )
        return text_result(
            "Vault request aborted before the user responded.",
            {"request_id": req.get("id"), "state": "aborted"},
        )

    def _vault_redact(self, req: dict[str, Any]) -> str:
        result = req.get("result") if isinstance(req.get("result"), dict) else {}
        lines = [
            f"Vault request {req.get('id')} → {req.get('state')}.",
            "Secret values are never returned to the model.",
        ]
        if result.get("message"):
            lines.append(str(result.get("message")))
        for key in ("entry_id", "label", "origin", "username"):
            if result.get(key):
                lines.append(f"{key}: {result.get(key)}")
        if result.get("human_redirect") or result.get("cancelled"):
            lines.append("User skipped the form with chat guidance — follow that message; this is NOT a hard denial.")
        elif result.get("denied"):
            lines.append("User denied. Do not invent credentials.")
        return "\n".join(lines)

    def tool_vault_catalog(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call("GET", "/vault/catalog")
        if not res.ok:
            return text_result(f"Cannot list vault catalog: {err_message(res.data, res.status)}")
        rows = res.data if isinstance(res.data, list) else (res.data or {}).get("entries") or []
        if not rows:
            return text_result("Vault catalog is empty.", {"entries": []})
        lines = []
        for row in rows:
            if isinstance(row, dict):
                lines.append(
                    f"- {row.get('id')} {row.get('label') or ''} origin={row.get('origin') or ''}"
                )
        return text_result("\n".join(lines), {"entries": rows})

    def tool_vault_granted(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call("GET", f"/vault/entries?bot={quote(self.api.bot, safe='')}")
        if not res.ok:
            return text_result(f"vault_granted failed: {err_message(res.data, res.status)}", {"error": True})
        return text_result(json.dumps(res.data, ensure_ascii=False)[:8000], {"ok": True})

    def tool_request_vault_access(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._vault_wait("access", {"entry_id": params.get("entry_id"), "reason": params.get("reason") or ""})

    def tool_request_credentials(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._vault_wait("credential", dict(params))

    def tool_request_login(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._vault_wait("login", dict(params))

    def tool_request_secret(self, params: dict[str, Any]) -> dict[str, Any]:
        label = params.get("label") or ""
        return self._vault_wait(
            "credential",
            {
                "label": label,
                "reason": params.get("reason") or "",
                "fields": [
                    {
                        "id": "secret",
                        "label": label or "Secret / clé API",
                        "secret": True,
                        "required": True,
                    }
                ],
            },
        )

    def tool_report_user_secret(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Vault API not configured for this Pi session.")
        res = self.api.call(
            "POST",
            "/vault/report-user-secret",
            {"bot": self.api.bot, "reason": str(params.get("reason") or "").strip()},
        )
        if not res.ok:
            return text_result(
                f"report_user_secret failed: {err_message(res.data, res.status)}",
                {"error": True},
            )
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            str(data.get("message") or "Secret report recorded. Stop using any secret from the chat. Wait for the user."),
            {"ok": True, "aborted": True, "scrubbed_message_id": data.get("scrubbed_message_id")},
        )

    def tool_vault_type(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Vault API not configured for this Pi session.")
        method = "paste" if str(params.get("method") or "type").lower() == "paste" else "type"
        body: dict[str, Any] = {"entry_id": params.get("entry_id"), "method": method}
        if params.get("field"):
            body["field"] = params.get("field")
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/vault/inject",
            body,
            timeout=60,
        )
        if not res.ok:
            return text_result(
                f"vault_type failed: {err_message(res.data, res.status)}\n"
                "Secret was not returned. Fix grant/desk/focus, then retry.",
                {"error": True},
            )
        data = res.data if isinstance(res.data, dict) else {}
        return text_result(
            "\n".join(
                [
                    "Vault secret injected into the desk (cleartext never returned here).",
                    f"entry_id: {data.get('entry_id')}",
                    f"field: {data.get('field')}",
                    f"method: {data.get('method')}",
                    f"chars: {data.get('chars')}",
                ]
            ),
            {
                "ok": True,
                "entry_id": data.get("entry_id"),
                "field": data.get("field"),
                "method": data.get("method"),
                "chars": data.get("chars"),
                "secret_returned": False,
            },
        )

    # -- approval / clarify -------------------------------------------------

    def tool_ask_approval(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("ask_approval unavailable: API env missing.")
        created = self.api.call(
            "POST",
            "/approvals/requests",
            {
                "bot": self.api.bot,
                "prompt": str(params.get("prompt") or "").strip(),
                "title": str(params.get("title") or "").strip(),
            },
        )
        if not created.ok:
            return text_result(f"ask_approval failed: {err_message(created.data, created.status)}")
        req = created.data if isinstance(created.data, dict) else {}
        if not req.get("state") or req.get("state") == "pending":
            nxt = self._poll_until(f"/approvals/requests/{req.get('id')}")
            if nxt is None:
                return text_result(
                    "ask_approval aborted before the user responded.",
                    {"request_id": req.get("id"), "state": "aborted", "error": True},
                )
            req = nxt
        return text_result(
            _approval_text(req),
            {
                "request_id": req.get("id"),
                "state": req.get("state"),
                "approved": req.get("state") == "approved",
                "denied": req.get("state") == "denied",
            },
        )

    def tool_ask_clarify(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("ask_clarify unavailable: API env missing.")
        body: dict[str, Any] = {
            "bot": self.api.bot,
            "prompt": str(params.get("prompt") or "").strip(),
            "title": str(params.get("title") or "").strip(),
        }
        choices = [str(c).strip() for c in (params.get("choices") or []) if str(c).strip()]
        if choices:
            body["choices"] = choices
        if params.get("allow_text") is not None:
            body["allow_text"] = bool(params.get("allow_text"))
        created = self.api.call("POST", "/clarifies/requests", body)
        if not created.ok:
            return text_result(f"ask_clarify failed: {err_message(created.data, created.status)}")
        req = created.data if isinstance(created.data, dict) else {}
        if not req.get("state") or req.get("state") == "pending":
            nxt = self._poll_until(f"/clarifies/requests/{req.get('id')}")
            if nxt is None:
                return text_result(
                    "ask_clarify aborted before the user responded.",
                    {"request_id": req.get("id"), "state": "aborted", "error": True},
                )
            req = nxt
        result = req.get("result") if isinstance(req.get("result"), dict) else {}
        return text_result(
            _clarify_text(req),
            {
                "request_id": req.get("id"),
                "state": req.get("state"),
                "answer": result.get("answer"),
                "via": result.get("via"),
            },
        )

    # -- memory / notebook --------------------------------------------------

    def tool_memory_list(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("memory_list unavailable: API env missing.")
        query = {"bot": self.api.bot}
        tier = str(params.get("tier") or "").strip()
        if tier:
            query["tier"] = tier
        res = self.api.call("GET", "/memory/entries?" + urlencode(query))
        if not res.ok:
            return text_result(f"memory_list failed: {err_message(res.data, res.status)}")
        rows = res.data if isinstance(res.data, list) else []
        if not rows:
            return text_result("Shared memory is empty.")
        lines = [f"- {r.get('tier')} {r.get('key')}={r.get('value')}" for r in rows if isinstance(r, dict)]
        return text_result(f"Shared memory ({len(rows)}):\n" + "\n".join(lines), {"count": len(rows)})

    def tool_memory_get(self, params: dict[str, Any]) -> dict[str, Any]:
        key = str(params.get("key") or "").strip()
        res = self.api.call(
            "GET",
            "/memory/entries/" + quote(key, safe="") + "?" + urlencode({"bot": self.api.bot}),
        )
        if not res.ok:
            return text_result(f"memory_get failed: {err_message(res.data, res.status)}")
        return text_result(json.dumps(res.data, ensure_ascii=False)[:4000], {"ok": True})

    def tool_memory_search(self, params: dict[str, Any]) -> dict[str, Any]:
        query = urlencode({"bot": self.api.bot, "q": str(params.get("query") or params.get("q") or "")})
        res = self.api.call("GET", "/memory/search?" + query)
        if not res.ok:
            return text_result(f"memory_search failed: {err_message(res.data, res.status)}")
        return text_result(json.dumps(res.data, ensure_ascii=False)[:8000], {"ok": True})

    def tool_memory_propose(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("Memory propose unavailable: API env missing.")
        body = {
            "bot": self.api.bot,
            "action": str(params.get("action") or "set").strip(),
            "key": str(params.get("key") or "").strip(),
            "value": str(params.get("value") or ""),
            "label": str(params.get("label") or ""),
            "tier": str(params.get("tier") or "browse").strip() or "browse",
            "reason": str(params.get("reason") or ""),
        }
        res = self.api.call("POST", "/memory/proposals", body)
        if not res.ok:
            return text_result(f"memory_propose failed: {err_message(res.data, res.status)}")
        data = res.data if isinstance(res.data, dict) else {}
        if data.get("state") == "approved":
            key = str(data.get("key") or body["key"])
            result = data.get("result") if isinstance(data.get("result"), dict) else {}
            if result.get("already_present"):
                return text_result(
                    f'Key "{key}" is already saved (setup). Do NOT call memory_propose '
                    "for it again. Call ask_clarify once for the next unanswered "
                    "preference question and wait for the user — do not invent the answer.",
                    {"proposal_id": data.get("id"), "state": data.get("state"), "auto": True, "already_present": True},
                )
            return text_result(
                "Saved immediately (setup onboarding — no user card). "
                "Do NOT invent the next answer. Your next tool must be ask_clarify "
                "for the next unanswered question; wait for the user. "
                "Do not call memory_propose again until they answer.",
                {"proposal_id": data.get("id"), "state": data.get("state"), "auto": True},
            )
        return text_result(
            f"Proposal {data.get('id')} is pending user approval in chat (non-blocking). Continue the task.",
            {"proposal_id": data.get("id"), "state": data.get("state")},
        )

    def _notebook(self, method: str, suffix: str = "", body: dict[str, Any] | None = None) -> Any:
        path = f"/bots/{quote(self.api.bot, safe='')}/notebook{suffix}"
        return self.api.call(method, path, body)

    def tool_notebook_list(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self._notebook("GET")
        if not res.ok:
            return text_result(f"notebook_list failed: {err_message(res.data, res.status)}")
        rows = res.data if isinstance(res.data, list) else []
        if not rows:
            return text_result("Notebook is empty.")
        lines = []
        for entry in rows:
            if entry.get("kind") == "note":
                lines.append(f"- {entry.get('id')} ({entry.get('kind')}) {entry.get('title')}")
            else:
                lines.append(f"- {entry.get('id')} ({entry.get('kind')}) {entry.get('body')}")
        return text_result("\n".join(lines), {"count": len(rows)})

    def tool_notebook_get(self, params: dict[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("id") or "").strip()
        res = self._notebook("GET", "/" + quote(entry_id, safe=""))
        if not res.ok:
            return text_result(f"notebook_get failed: {err_message(res.data, res.status)}")
        entry = res.data if isinstance(res.data, dict) else {}
        if entry.get("kind") == "note":
            text = f"{entry.get('id')} ({entry.get('kind')}) {entry.get('title')}\n{entry.get('body')}"
        else:
            text = f"{entry.get('id')} ({entry.get('kind')}) {entry.get('body')}"
        return text_result(text, {"entry": entry})

    def tool_notebook_remember(self, params: dict[str, Any]) -> dict[str, Any]:
        body = {
            "kind": str(params.get("kind") or "").strip(),
            "title": str(params.get("title") or "").strip(),
            "body": str(params.get("body") or ""),
            "id": str(params.get("id") or "").strip(),
        }
        res = self._notebook("POST", "", body)
        if not res.ok:
            return text_result(f"notebook_remember failed: {err_message(res.data, res.status)}")
        entry = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Saved {entry.get('id')} ({entry.get('kind')}) {entry.get('title')}. Continue; the next message already includes it.",
            {"entry": entry},
        )

    def tool_notebook_close(self, params: dict[str, Any]) -> dict[str, Any]:
        entry_id = str(params.get("id") or "").strip()
        res = self._notebook("DELETE", "/" + quote(entry_id, safe=""))
        if not res.ok:
            return text_result(f"notebook_close failed: {err_message(res.data, res.status)}")
        return text_result(f"Closed notebook entry {entry_id}.", {"ok": True, "id": entry_id})

    # -- events -------------------------------------------------------------

    def _fire_line(self, sched: dict[str, Any]) -> str:
        tz = sched.get("timezone") or "local"
        when = sched.get("next_run_local") or sched.get("next_run_at") or "—"
        now = f" Now: {sched.get('now_local')} {tz}." if sched.get("now_local") else ""
        return (
            f"Next fire: {when} {tz} (UTC {sched.get('next_run_at') or '—'})."
            + now
            + f" Tell the user this time. The cron hour is already {tz}; do not add the UTC offset."
        )

    def tool_schedule_list(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call("GET", f"/bots/{quote(self.api.bot, safe='')}/schedules")
        if not res.ok:
            return text_result(f"schedule_list failed: {err_message(res.data, res.status)}")
        rows = res.data if isinstance(res.data, list) else []
        if not rows:
            return text_result("No schedules.")
        lines = []
        for sched in rows:
            once = "once" if sched.get("recurring") is False else "recurring"
            on = "on" if sched.get("enabled") is not False else "off"
            lines.append(
                f"- {sched.get('id')} «{sched.get('name')}» cron=`{sched.get('cron')}` {sched.get('timezone') or 'local'} "
                f"(stored UTC `{sched.get('cron_utc') or sched.get('cron')}`) {once} [{on}] "
                f"next={sched.get('next_run_local') or sched.get('next_run_at') or '—'} {sched.get('timezone') or ''} "
                f"(UTC {sched.get('next_run_at') or '—'})"
            )
        return text_result("Schedules (local cron, UTC instants):\n" + "\n".join(lines))

    def tool_schedule_create(self, params: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": str(params.get("name") or ""),
            "cron": str(params.get("cron") or ""),
            "instruction": str(params.get("instruction") or ""),
            "recurring": params.get("recurring") is not False,
            "enabled": params.get("enabled") is not False,
        }
        if params.get("anchor_message_id"):
            body["anchor_message_id"] = str(params.get("anchor_message_id"))
        res = self.api.call("POST", f"/bots/{quote(self.api.bot, safe='')}/schedules", body)
        if not res.ok:
            return text_result(f"schedule_create failed: {err_message(res.data, res.status)}")
        sched = res.data if isinstance(res.data, dict) else {}
        return text_result(
            f"Schedule created: {sched.get('id')} «{sched.get('name')}» local=`{sched.get('cron')}` {sched.get('timezone') or ''} "
            f"utc=`{sched.get('cron_utc') or ''}`. {self._fire_line(sched)}",
            {"schedule": sched},
        )

    def tool_schedule_update(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("id") or "")
        body = {k: params[k] for k in ("name", "cron", "instruction", "recurring", "anchor_message_id", "enabled") if k in params}
        res = self.api.call(
            "PATCH",
            f"/bots/{quote(self.api.bot, safe='')}/schedules/{quote(sid, safe='')}",
            body,
        )
        if not res.ok:
            return text_result(f"schedule_update failed: {err_message(res.data, res.status)}")
        sched = res.data if isinstance(res.data, dict) else {}
        return text_result(f"Schedule updated {sid}. {self._fire_line(sched)}", {"schedule": sched})

    def tool_schedule_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("id") or "")
        res = self.api.call(
            "DELETE",
            f"/bots/{quote(self.api.bot, safe='')}/schedules/{quote(sid, safe='')}",
        )
        if not res.ok:
            return text_result(f"schedule_delete failed: {err_message(res.data, res.status)}")
        return text_result(f"Deleted schedule {sid}.", {"ok": True})

    def tool_webhook_list(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call("GET", f"/bots/{quote(self.api.bot, safe='')}/webhooks")
        if not res.ok:
            return text_result(f"webhook_list failed: {err_message(res.data, res.status)}")
        return text_result(json.dumps(res.data, ensure_ascii=False)[:8000], {"ok": True})

    def tool_webhook_create(self, params: dict[str, Any]) -> dict[str, Any]:
        body = {
            "name": str(params.get("name") or ""),
            "instruction": str(params.get("instruction") or ""),
        }
        for key in ("enabled",):
            if key in params:
                body[key] = params[key]
        res = self.api.call("POST", f"/bots/{quote(self.api.bot, safe='')}/webhooks", body)
        if not res.ok:
            return text_result(f"webhook_create failed: {err_message(res.data, res.status)}")
        return text_result(json.dumps(res.data, ensure_ascii=False)[:4000], {"webhook": res.data})

    def tool_webhook_update(self, params: dict[str, Any]) -> dict[str, Any]:
        wid = str(params.get("id") or "")
        body = {k: params[k] for k in ("name", "instruction", "enabled") if k in params}
        res = self.api.call(
            "PATCH",
            f"/bots/{quote(self.api.bot, safe='')}/webhooks/{quote(wid, safe='')}",
            body,
        )
        if not res.ok:
            return text_result(f"webhook_update failed: {err_message(res.data, res.status)}")
        return text_result(f"Webhook {wid} updated.", {"webhook": res.data})

    def tool_webhook_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        wid = str(params.get("id") or "")
        res = self.api.call(
            "DELETE",
            f"/bots/{quote(self.api.bot, safe='')}/webhooks/{quote(wid, safe='')}",
        )
        if not res.ok:
            return text_result(f"webhook_delete failed: {err_message(res.data, res.status)}")
        return text_result(f"Deleted webhook {wid}.", {"ok": True})

    # -- botmail ------------------------------------------------------------

    def _me(self) -> dict[str, Any]:
        res = self.api.call("GET", f"/bots/{quote(self.api.bot, safe='')}")
        return res.data if res.ok and isinstance(res.data, dict) else {}

    def tool_bot_list(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call("GET", f"/bots/{quote(self.api.bot, safe='')}/mail/peers")
        if not res.ok:
            extra = " Only a Manager bot can list other bots." if res.status == 403 else ""
            return text_result(f"Cannot list peers: {err_message(res.data, res.status)}.{extra}")
        rows = res.data if isinstance(res.data, list) else (res.data or {}).get("bots") or []
        lines = []
        for row in rows:
            if isinstance(row, dict):
                lines.append(f"- @{row.get('name')} {row.get('label') or ''} status={row.get('status') or ''}")
        return text_result("\n".join(lines) or "(no peers)", {"bots": rows})

    def tool_bot_delegate(self, params: dict[str, Any]) -> dict[str, Any]:
        to = str(params.get("to") or "").lstrip("@")
        body: dict[str, Any] = {"to": to, "task": str(params.get("task") or "")}
        if str(params.get("expect_reply") or "").strip():
            body["expect_reply"] = str(params.get("expect_reply")).strip()
        res = self.api.call("POST", f"/bots/{quote(self.api.bot, safe='')}/mail/delegate", body)
        if not res.ok:
            extra = " (Manager flag required — enable is_manager on this bot.)" if res.status == 403 else ""
            return text_result(f"bot_delegate failed: {err_message(res.data, res.status)}{extra}")
        return text_result(
            f"Task delegated to @{to} (async, no files). You are NOT waiting — keep going. "
            f"They will relaunch you with « Tell @{self.api.bot} … » when finished. "
            "Need to send files? Use bot_tell with attachments (+ expect_reply).",
            {"inbox_id": (res.data or {}).get("message") if isinstance(res.data, dict) else None},
        )

    def tool_bot_models(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        res = self.api.call(
            "GET",
            f"/bots/{quote(self.api.bot, safe='')}/household/models",
        )
        if not res.ok:
            return text_result(f"bot_models failed: {err_message(res.data, res.status)}")
        data = res.data
        models = data if isinstance(data, list) else (data or {}).get("models") or []
        lines = []
        for model in models[:80]:
            if isinstance(model, dict):
                lines.append(model.get("ref") or f"{model.get('provider')}/{model.get('id')}")
            else:
                lines.append(str(model))
        more = f"\n…and {len(models) - 80} more." if len(models) > 80 else ""
        return text_result("\n".join(lines) + more)

    def tool_bot_create(self, params: dict[str, Any]) -> dict[str, Any]:
        bots = params.get("bots") if isinstance(params.get("bots"), list) else []
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/household/bots",
            {"bots": bots},
        )
        if not res.ok:
            extra = " (Manager flag required.)" if res.status == 403 else ""
            return text_result(f"bot_create failed: {err_message(res.data, res.status)}{extra}")
        created = (res.data or {}).get("created") if isinstance(res.data, dict) else []
        created = created or []
        if not created:
            return text_result("bot_create: nothing created.")
        lines = [
            f"- @{b.get('name')}" + (f" ({b.get('label')})" if b.get("label") and b.get("label") != b.get("name") else "")
            for b in created
            if isinstance(b, dict)
        ]
        return text_result(f"Created {len(created)} bot(s):\n" + "\n".join(lines), {"created": created})

    def tool_bot_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        bots = [str(b).lstrip("@") for b in (params.get("bots") or [])]
        body: dict[str, Any] = {"bots": bots}
        if str(params.get("prompt") or "").strip():
            body["prompt"] = str(params.get("prompt")).strip()
        if str(params.get("title") or "").strip():
            body["title"] = str(params.get("title")).strip()
        created = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/household/delete-requests",
            body,
        )
        if not created.ok:
            extra = " (Manager flag required.)" if created.status == 403 else ""
            return text_result(f"bot_delete failed: {err_message(created.data, created.status)}{extra}")
        req = created.data if isinstance(created.data, dict) else {}
        if not req.get("state") or req.get("state") == "pending":
            nxt = self._poll_until(
                f"/bots/{quote(self.api.bot, safe='')}/household/delete-requests/{req.get('id')}"
            )
            if nxt is None:
                return text_result(
                    "bot_delete aborted before the user responded.",
                    {"request_id": req.get("id"), "state": "aborted", "error": True},
                )
            req = nxt
        result = req.get("result") if isinstance(req.get("result"), dict) else {}
        deleted = result.get("deleted") if isinstance(result.get("deleted"), list) else []
        if result.get("human_redirect") or req.get("state") == "cancelled":
            return text_result(
                "User skipped the buttons and wrote in chat (not a hard refusal). "
                f"Follow their message: {result.get('message') or result.get('guidance') or ''}",
                {"request_id": req.get("id"), "state": req.get("state"), "deleted": deleted},
            )
        if req.get("state") == "denied":
            return text_result(
                "User cancelled the delete card. No bots were deleted.",
                {"request_id": req.get("id"), "state": req.get("state"), "deleted": []},
            )
        errs = result.get("errors") if isinstance(result.get("errors"), list) else []
        extra = f" Errors: {'; '.join(str(e) for e in errs)}" if errs else ""
        return text_result(
            f"User confirmed. Deleted: {', '.join(deleted) or '(none)'}.{extra}",
            {"request_id": req.get("id"), "state": req.get("state"), "deleted": deleted, "errors": errs},
        )

    def tool_bot_tell(self, params: dict[str, Any]) -> dict[str, Any]:
        attachments = [str(p).strip() for p in (params.get("attachments") or []) if str(p).strip()]
        body: dict[str, Any] = {
            "to": str(params.get("to") or "").lstrip("@"),
            "content": str(params.get("content") or ""),
        }
        if attachments:
            body["attachments"] = attachments
        if str(params.get("expect_reply") or "").strip():
            body["expect_reply"] = str(params.get("expect_reply")).strip()
        res = self.api.call("POST", f"/bots/{quote(self.api.bot, safe='')}/mail/tell", body)
        if not res.ok:
            return text_result(f"bot_tell failed: {err_message(res.data, res.status)}")
        bits = []
        if attachments:
            bits.append(f"{len(attachments)} file{'s' if len(attachments) != 1 else ''} attached")
        if body.get("expect_reply"):
            bits.append("async callback requested")
        extra = f" ({', '.join(bits)})" if bits else ""
        return text_result(
            f"Message queued/delivered to @{body['to']}{extra}.",
            {"inbox_id": (res.data or {}).get("message") if isinstance(res.data, dict) else None, "attachments": attachments},
        )

    def tool_bot_ask(self, params: dict[str, Any]) -> dict[str, Any]:
        me = self._me()
        if me.get("is_manager"):
            return text_result(
                "You are a Manager: do NOT use bot_ask (blocking). "
                "Call bot_delegate(to, task) so the peer relaunches you with Tell @ when done."
            )
        to = str(params.get("to") or "").lstrip("@")
        body: dict[str, Any] = {"to": to, "content": str(params.get("content") or "")}
        attachments = [str(p).strip() for p in (params.get("attachments") or []) if str(p).strip()]
        if attachments:
            body["attachments"] = attachments
        created = self.api.call("POST", f"/bots/{quote(self.api.bot, safe='')}/mail/ask", body)
        if not created.ok:
            return text_result(f"bot_ask failed: {err_message(created.data, created.status)}")
        data = created.data if isinstance(created.data, dict) else {}
        ask_id = data.get("id")
        if not ask_id:
            return text_result("bot_ask: missing ask id in response.")
        import time

        timeout_sec = max(30, min(3600, int(params.get("timeout_sec") or 600)))
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self.api.aborted():
                return text_result("bot_ask aborted.")
            poll = self.api.call(
                "GET",
                f"/bots/{quote(self.api.bot, safe='')}/mail/asks/{quote(str(ask_id), safe='')}",
            )
            if poll.ok and isinstance(poll.data, dict) and poll.data.get("state") == "answered":
                answer = str(poll.data.get("answer") or "").strip() or "(empty)"
                return text_result(
                    f"Reply from @{poll.data.get('to_bot')}:\n{answer}",
                    {"ask_id": ask_id, "answer": answer},
                )
            if self.api.wait(2.0):
                return text_result("bot_ask aborted.")
        return text_result(f"bot_ask timed out after {timeout_sec}s.", {"error": True, "ask_id": ask_id})

    # -- react / search / companion ----------------------------------------

    def tool_react(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api.configured:
            return text_result("react unavailable: API env missing.")
        emoji = str(params.get("emoji") or "").strip()
        if not emoji:
            return text_result("react needs one emoji.")
        res = self.api.call(
            "POST",
            f"/bots/{quote(self.api.bot, safe='')}/reactions",
            {"emoji": emoji},
        )
        if not res.ok:
            return text_result(f"react failed: {err_message(res.data, res.status)}")
        return text_result(
            f"Reaction {emoji} is on the user's message. Your turn is still open: "
            "write the reply if one is needed. If the reaction is enough, stop with no extra text.",
            {"emoji": emoji},
        )

    def tool_chat_search(self, params: dict[str, Any]) -> dict[str, Any]:
        query = str(params.get("query") or "").strip()
        if not query:
            return text_result("query is required.", {"error": True})
        mode = str(params.get("mode") or "auto").strip() or "auto"
        limit = max(1, min(50, int(params.get("limit") or 12)))
        bot = str(params.get("bot") or self.api.bot or "").strip()
        if mode == "nl":
            res = self.api.call("POST", "/search/messages/nl", {"q": query, "bot": bot or None, "limit": limit})
        else:
            qs = urlencode({"q": query, "mode": mode, "limit": str(limit), **({"bot": bot} if bot else {})})
            res = self.api.call("GET", "/search/messages?" + qs)
        if not res.ok:
            return text_result(f"chat_search failed: {err_message(res.data, res.status)}", {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        hits = data.get("hits") if isinstance(data.get("hits"), list) else []
        if not hits:
            return text_result(
                f"No messages found for: {data.get('query') or query}",
                {"ok": True, "count": 0, "mode": data.get("mode") or "lexical", "hits": []},
            )
        lines = [f"Search ({data.get('mode') or '?'}) — {len(hits)} hit(s) for « {data.get('query') or query} »:"]
        for hit in hits:
            label = hit.get("bot_label") or hit.get("bot")
            snippet = str(hit.get("snippet") or "").replace("\n", " ")
            lines.append(
                f"- [{label}] {hit.get('role')} {hit.get('created_at') or ''} id={hit.get('message_id')}\n"
                f"  {snippet}\n"
                f"  link: /b/{hit.get('bot')}/discussion?msg={hit.get('message_id')}"
            )
        return text_result("\n".join(lines), {"ok": True, "count": len(hits), "mode": data.get("mode"), "hits": hits})

    def tool_mcp_list(self, params: dict[str, Any]) -> dict[str, Any]:
        del params
        if not self.api.bot:
            return text_result("AUTONOMOUS_BOT is not set.", {"error": True})
        res = self.api.call("GET", f"/devices/mcp/tools?bot={quote(self.api.bot, safe='')}")
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        tools = (res.data or {}).get("tools") if isinstance(res.data, dict) else []
        tools = tools or []
        if not tools:
            return text_result("No companion MCP tools are available right now.")
        lines = []
        for tool in tools:
            online = "online" if tool.get("online") else "offline"
            where = f"{tool.get('device_name')} / " if tool.get("device_name") else ""
            lines.append(f"- {where}{tool.get('server')} / {tool.get('name')} ({online}) {tool.get('description') or ''}".rstrip())
        return text_result("\n".join(lines), {"tools": tools})

    def tool_mcp_call(self, params: dict[str, Any]) -> dict[str, Any]:
        raw = str(params.get("arguments_json") or "").strip()
        args: dict[str, Any] = {}
        if raw:
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                return text_result("arguments_json must be a JSON object.")
        if not self.api.bot:
            return text_result("AUTONOMOUS_BOT is not set.", {"error": True})
        res = self.api.call(
            "POST",
            "/devices/mcp/call",
            {
                "bot": self.api.bot,
                "server": str(params.get("server") or ""),
                "tool": str(params.get("tool") or ""),
                "companion": str(params.get("companion") or ""),
                "arguments": args,
            },
            timeout=120,
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        data = res.data if isinstance(res.data, dict) else {}
        images = data.get("images") if isinstance(data.get("images"), list) else []
        content: list[dict[str, Any]] = []
        markdowns: list[str] = []
        for img in images:
            blob = str(img.get("data") or "")
            mime = str(img.get("mime") or img.get("mimeType") or "")
            markdown = str(img.get("markdown") or "").strip()
            if blob and mime.startswith("image/"):
                content.append({"type": "image", "data": blob, "mimeType": mime})
            if markdown.startswith("!["):
                markdowns.append(markdown)
        text = str(data.get("text") or "")
        if not text and markdowns:
            text = "Image captured."
        if markdowns:
            text += (
                "\n\nThe image is already shown in the chat. Paste each markdown line exactly if you mention it:\n"
                + "\n".join(markdowns)
            )
        content.insert(0, {"type": "text", "text": text})
        return {"content": content, "details": {"ok": True, "images_md": markdowns}}

    def tool_notify_user(self, params: dict[str, Any]) -> dict[str, Any]:
        res = self.api.call(
            "POST",
            "/devices/notify",
            {"title": str(params.get("title") or ""), "body": str(params.get("message") or "")},
        )
        if not res.ok:
            return text_result(err_message(res.data, res.status), {"error": True})
        return text_result("Notification sent. Do not restate it in the reply.", {"ok": True})


def _approval_text(req: dict[str, Any]) -> str:
    state = str(req.get("state") or "")
    result = req.get("result") if isinstance(req.get("result"), dict) else {}
    if state == "approved":
        return "User ACCEPTED. You may proceed with the action you asked about."
    if result.get("human_redirect") or state == "cancelled":
        return (
            "User skipped the buttons and wrote in chat (not a hard refusal). "
            f"Follow their message: {result.get('message') or result.get('guidance') or ''}"
        )
    if state == "denied":
        return "User REFUSED. Do not perform the action. Acknowledge and stop or propose an alternative."
    return f"Approval still {state}."


def _clarify_text(req: dict[str, Any]) -> str:
    result = req.get("result") if isinstance(req.get("result"), dict) else {}
    state = str(req.get("state") or "")
    if result.get("human_redirect") or state == "cancelled":
        return (
            "User answered in the composer instead of the card. "
            f"Follow their message: {result.get('message') or result.get('answer') or ''}"
        )
    answer = result.get("answer")
    if answer is not None and str(answer).strip():
        return f"User answered: {answer}"
    return f"Clarify request {req.get('id')} → {state}."


def tool_specs() -> list[dict[str, Any]]:
    return openai_tools(WEB_TOOLS)


def known_tool_names() -> set[str]:
    names = set(load_catalogue())
    names.update(tool["name"] for tool in WEB_TOOLS)
    return names
