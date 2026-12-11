from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from autonomous.services import chat as chat_svc

# Inter-bot mail: no tool cards — only received exchange bubbles in chat.
_HIDDEN_TOOL_CARDS = frozenset(
    {
        "bot_list",
        "bot_tell",
        "bot_ask",
        "bot_delegate",
        "bot_models",
        "bot_create",
        "bot_delete",
        "schedule_list",
        "schedule_create",
        "schedule_update",
        "schedule_delete",
        "webhook_list",
        "webhook_create",
        "webhook_update",
        "webhook_delete",
        # Inline markdown / attach card — no tool card noise.
        "files_share_image",
        # Batch-order marker: not a user-visible tool.
        "batch_sequential",
        "files_attach",
        "files_claim_mail",
        # Shared memory: MemoryProposalCard only (no 🔧 dump in chat).
        "memory_propose",
        "memory_list",
        "memory_get",
        "memory_search",
        "notebook_list",
        "notebook_get",
        "notebook_remember",
        "notebook_close",
        # Approval: ApprovalCard only.
        "ask_approval",
        # Clarify: ClarifyCard only.
        "ask_clarify",
        # User secret report: system card only.
        "report_user_secret",
        # Chat history search — no tool card noise.
        "chat_search",
        # Emoji on the user bubble — no tool card.
        "react",
        # Desk auth: DeskRequestCard only (no « vm_request_desk · En cours » tool row).
        "vm_request_desk",
    }
)

# Desk pointer tools — keep coords in meta for chat analysis overlays.
_POINTER_TOOLS = frozenset({"vm_click", "vm_drag", "vm_scroll"})

def _format_tool_card(
    tool_name: str,
    *,
    args: dict[str, Any] | None = None,
    status: str = "running",
    result: str | None = None,
) -> str:
    lines = [f"🔧 {tool_name}", f"status: {status}"]
    if args:
        try:
            args_s = json.dumps(args, ensure_ascii=False, indent=2)
        except TypeError:
            args_s = str(args)
        lines.append(args_s)
    if result:
        lines.append("---")
        lines.append(result)
    return "\n".join(lines)


def patch_running_terminal_output(
    bot: str,
    output: str,
    *,
    home: Path | None = None,
) -> bool:
    """Update the open ``vm_terminal_exec`` card with stdout/stderr so far.

    Called from the docker-exec reader while the command is still running.
    Returns True when a running card was patched.
    """
    text = (output or "").rstrip("\n")
    # Newest first — parallel tools are rare for shell; take the latest running
    # vm_terminal_exec for this bot.
    for msg in reversed(chat_svc.list_messages(bot, limit=80, home=home)):
        meta = dict(msg.get("meta") or {})
        if meta.get("kind") != "tool":
            continue
        if meta.get("tool_name") != "vm_terminal_exec":
            continue
        if meta.get("status") != "running":
            continue
        args = meta.get("args") if isinstance(meta.get("args"), dict) else {}
        content = _format_tool_card(
            "vm_terminal_exec",
            args=args,
            status="running",
            result=text or None,
        )
        # Keep a live flag so the UI can prefer the streaming body.
        meta["partial"] = True
        chat_svc.update_message(bot, msg["id"], content, home=home, meta=meta)
        return True
    return False

def _tool_result_text(result: Any) -> str:
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            if parts:
                return "\n".join(parts)
        try:
            return json.dumps(result, ensure_ascii=False, indent=2)
        except TypeError:
            return str(result)
    try:
        return json.dumps(result, ensure_ascii=False, indent=2)
    except TypeError:
        return str(result)

def _tool_result_details(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        details = result.get("details")
        if isinstance(details, dict):
            return details
    return {}

def _tool_timed_out(
    result_text: str,
    *,
    details: dict[str, Any] | None = None,
    is_error: bool = False,
) -> bool:
    """True when the tool stopped because a timeout fired (not a normal error)."""
    del is_error  # reserved — timeout may still be reported as isError by Pi
    details = details or {}
    if details.get("timed_out") is True or details.get("timeout") is True:
        return True
    if details.get("state") == "timeout":
        return True
    # docker/subprocess convention used by vm_terminal_exec
    try:
        if int(details.get("exit_code")) == 124:
            return True
    except (TypeError, ValueError):
        pass
    low = (result_text or "").lower()
    if "[timeout after" in low:
        return True
    if "timed out waiting" in low or "timed out after" in low:
        return True
    if "desk authorization" in low and "timed out" in low:
        return True
    return False

_SHARE_IMG_MD = re.compile(
    r"!\[[^\]]*\]\(/api/v1/bots/[^/\s\)]+/files/raw\?path=[^)]+\)"
)
_ANY_IMG_MD = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
# Absolute host/VM paths models invent instead of pasting files/raw markdown.
_ABS_FS_IMG = re.compile(
    r"^/(?:tmp|home|var|usr|etc|root|opt|mnt|media)(?:/|$)",
    re.IGNORECASE,
)


def _is_valid_share_image_url(url: str) -> bool:
    raw = str(url or "").strip()
    return bool(
        re.match(r"^/api/v1/bots/[^/\s]+/files/raw\?path=", raw, flags=re.I)
    )


def content_has_valid_share_image(text: str) -> bool:
    """True when the bubble contains real ``files/raw`` image markdown."""
    return bool(_SHARE_IMG_MD.search(str(text or "")))


def repair_assistant_image_markdown(
    content: str, fallbacks: list[str] | None = None
) -> str:
    """Replace hallucinated image URLs with real share markdown.

    Models often paste ``![…](/tmp/autonomous-capture/….png)`` or a bare
    filename instead of the ``files/raw`` line from ``vm_screenshot`` /
    ``files_share_image``. When *fallbacks* (pending share markdown) are
    available, swap those broken links so the chat ``<img>`` resolves.
    """
    text = str(content or "")
    unused: list[str] = []
    for item in fallbacks or []:
        md = str(item or "").strip()
        if md.startswith("![") and "/files/raw?path=" in md and md not in unused:
            unused.append(md)
    if not unused and not _ANY_IMG_MD.search(text):
        return text

    def _repl(match: re.Match[str]) -> str:
        url = str(match.group(2) or "").strip()
        if _is_valid_share_image_url(url):
            # Consume a matching fallback so we do not append a duplicate.
            for i, md in enumerate(unused):
                if md == match.group(0) or url in md:
                    unused.pop(i)
                    break
            return match.group(0)
        # Absolute filesystem path → always wrong for chat serving.
        if _ABS_FS_IMG.match(url) or (
            url.startswith("/") and not url.startswith("/api/")
        ):
            if unused:
                return unused.pop(0)
            return match.group(0)
        # Relative / other non-share links: only rewrite when we still owe a
        # chat screenshot (fallbacks present) — otherwise leave workspace paths.
        if unused and not url.startswith("/api/"):
            return unused.pop(0)
        return match.group(0)

    repaired = _ANY_IMG_MD.sub(_repl, text)
    extras = [md for md in unused if md and md not in repaired]
    if extras:
        repaired = (repaired.rstrip() + "\n\n" + "\n\n".join(extras)).strip()
    return repaired


def _mcp_image_markdowns(result: Any) -> list[str]:
    """Chat markdown for images an MCP tool returned (details.images_md)."""
    details = _tool_result_details(result)
    raw = details.get("images_md")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        md = str(item or "").strip()
        if (
            md.startswith("![")
            and "/files/raw?path=" in md
            and md not in out
        ):
            out.append(md)
    return out

def _extract_share_image_markdown(result: Any) -> str | None:
    """Pull the exact chat markdown from a files_share_image tool result."""
    details = _tool_result_details(result)
    md = str(details.get("markdown") or "").strip()
    if md.startswith("![") and "/files/raw?path=" in md:
        return md
    text = _tool_result_text(result)
    found = _SHARE_IMG_MD.search(text or "")
    return found.group(0) if found else None

def _find_running_tool_msg(
    bot: str, call_id: str, *, home: Path | None = None
) -> str | None:
    if not call_id:
        return None
    for msg in reversed(chat_svc.list_messages(bot, limit=40, home=home)):
        meta = msg.get("meta") or {}
        if (
            meta.get("kind") == "tool"
            and meta.get("tool_call_id") == call_id
            and meta.get("status") == "running"
        ):
            return str(msg["id"])
    return None

def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None

def _pointer_fields(
    tool_name: str,
    args: dict[str, Any],
    result_text: str,
    details: dict[str, Any] | None,
) -> dict[str, Any]:
    """Flatten click/drag coords into message.meta for always-on chat overlays."""
    if tool_name not in _POINTER_TOOLS:
        return {}
    src: dict[str, Any] = {}
    if isinstance(details, dict):
        src.update(details)
    src.update(args or {})
    out: dict[str, Any] = {"pointer": True, "pointer_kind": tool_name}
    for key in ("x", "y", "x2", "y2", "dy"):
        n = _as_int(src.get(key))
        if n is not None:
            out[key] = n
    button = src.get("button")
    if button:
        out["button"] = str(button)

    text = result_text or ""
    if "x" not in out or "y" not in out:
        if tool_name == "vm_click":
            m = re.search(r"at\s*\((\-?\d+)\s*,\s*(\-?\d+)\)", text)
            if m:
                out["x"], out["y"] = int(m.group(1)), int(m.group(2))
            btn = re.search(r"Clicked\s+(\w+)\s+at", text, re.I)
            if btn and "button" not in out:
                out["button"] = btn.group(1).lower()
        elif tool_name == "vm_drag":
            m = re.search(
                r"\((\-?\d+)\s*,\s*(\-?\d+)\)\s*→\s*\((\-?\d+)\s*,\s*(\-?\d+)\)",
                text,
            )
            if m:
                out["x"] = int(m.group(1))
                out["y"] = int(m.group(2))
                out["x2"] = int(m.group(3))
                out["y2"] = int(m.group(4))
        elif tool_name == "vm_scroll":
            m = re.search(
                r"dy=(\-?\d+)\s+at\s*\((\-?\d+)\s*,\s*(\-?\d+)\)",
                text,
            )
            if m:
                out["dy"] = int(m.group(1))
                out["x"] = int(m.group(2))
                out["y"] = int(m.group(3))
    return out

def _screenshot_fields(
    tool_name: str,
    result_text: str,
    details: dict[str, Any] | None,
) -> dict[str, Any]:
    """Keep screenshot id/url on tool meta so the chat can nest the image under the tool."""
    if tool_name not in ("vm_screenshot", "vm_ground"):
        return {}
    out: dict[str, Any] = {}
    src = details if isinstance(details, dict) else {}
    shot_id = str(src.get("screenshot_id") or "").strip()
    url = str(src.get("url") or "").strip()
    text = result_text or ""
    if not shot_id:
        m = re.search(r"(?m)^id:\s*([0-9a-f-]{8,})\s*$", text, re.I)
        if not m:
            m = re.search(r"screenshot_id[\"\s:=]+([0-9a-f-]{8,})", text, re.I)
        if m:
            shot_id = m.group(1)
    if not url:
        m = re.search(r"(?m)^url:\s*(\S+)\s*$", text)
        if not m:
            m = re.search(r"(/api/v1/bots/\S+/screen/screenshots/[0-9a-f-]+\.png)", text)
        if m:
            url = m.group(1)
    if shot_id:
        out["screenshot_id"] = shot_id
    if url:
        out["screenshot_url"] = url
    return out

def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        return "".join(parts)
    return ""

def _not_ready_text(info: dict[str, Any]) -> str:
    local = info.get("local_doc") or "docs/features/agent-runtime.md"
    if not info.get("installed"):
        return (
            "The agent runtime is not available. "
            f"See {local}"
        )
    return (
        "No model is configured. Add an OpenAI-compatible provider "
        f"in Settings → LLM (~/.pi/agent/models.json). Docs: {local}"
    )
