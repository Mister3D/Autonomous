"""Keep each provider request inside the model's image / tool-result budgets.

Older pictures stay in the session file and in the chat. Only the newest N
image blocks are sent (same rule as the former vision_budget hook).

Tool-result text is trimmed the same way: the session keeps full outputs;
only the provider payload omits or truncates older bodies.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

PLACEHOLDER = (
    "(earlier image omitted: this model accepts only a few images per request; "
    "the picture is still in the chat — take a fresh screenshot if you need that screen)"
)

# Newest tool results kept verbatim (older → one-line omit). Truncate long
# recent bodies so a single apt dump cannot dominate the prompt.
TOOL_RESULT_KEEP = 12
TOOL_RESULT_MAX_CHARS = 6000
TOOL_RESULT_OMIT = (
    "(earlier tool output omitted; re-run the tool if you need that output again)"
)


def _cap_file(bot: str, home: Path | None) -> int | None:
    try:
        from autonomous.paths import bot_pi_dir

        path = bot_pi_dir(bot, home) / "vision_image_cap"
        raw = path.read_text(encoding="utf-8").strip()
        n = int(raw)
    except (OSError, ValueError):
        return None
    if n < 1:
        return None
    return min(32, n)


def vision_cap(bot: str, *, home: Path | None, fallback: int) -> int:
    cap = max(1, min(32, int(fallback or 2)))
    tighter = _cap_file(bot, home)
    if tighter is not None:
        cap = min(cap, tighter)
    return cap


def _is_image_block(block: Any) -> bool:
    if not isinstance(block, dict):
        return False
    kind = block.get("type")
    if kind in ("image", "image_url", "input_image"):
        return True
    return False


def cap_messages(messages: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    limit = max(1, min(32, int(cap)))
    slots: list[tuple[int, int]] = []
    for mi, msg in enumerate(messages):
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        if msg.get("role") not in ("user", "tool", "toolResult"):
            continue
        for bi, block in enumerate(content):
            if _is_image_block(block):
                slots.append((mi, bi))
    if len(slots) <= limit:
        return messages
    drop = set(slots[: len(slots) - limit])
    out: list[dict[str, Any]] = []
    for mi, msg in enumerate(messages):
        content = msg.get("content")
        if not isinstance(content, list) or not any((mi, bi) in drop for bi in range(len(content))):
            out.append(msg)
            continue
        blocks: list[Any] = []
        noted = False
        for bi, block in enumerate(content):
            if (mi, bi) in drop:
                if not noted:
                    blocks.append({"type": "text", "text": PLACEHOLDER})
                    noted = True
                continue
            blocks.append(block)
            noted = False
        nxt = dict(msg)
        nxt["content"] = blocks
        out.append(nxt)
    return out


def _tool_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _set_tool_content(msg: dict[str, Any], text: str) -> dict[str, Any]:
    nxt = dict(msg)
    content = msg.get("content")
    if isinstance(content, list):
        nxt["content"] = [{"type": "text", "text": text}]
    else:
        nxt["content"] = text
    return nxt


def cap_tool_results(
    messages: list[dict[str, Any]],
    *,
    keep: int = TOOL_RESULT_KEEP,
    max_chars: int = TOOL_RESULT_MAX_CHARS,
) -> list[dict[str, Any]]:
    """Omit older tool bodies and truncate long recent ones (provider only).

    Mirrors ``cap_messages`` for images: durable session / chat keep the full
    text; the next LLM call only sees the newest ``keep`` tool results in full
    (each capped at ``max_chars``).
    """
    keep_n = max(1, int(keep))
    max_n = max(64, int(max_chars))
    tool_idxs = [
        i
        for i, msg in enumerate(messages)
        if msg.get("role") in ("tool", "toolResult")
    ]
    if not tool_idxs:
        return messages
    keep_set = set(tool_idxs[-keep_n:])
    out: list[dict[str, Any]] = []
    for i, msg in enumerate(messages):
        if i not in tool_idxs:
            out.append(msg)
            continue
        text = _tool_content_text(msg.get("content"))
        if i not in keep_set:
            if text.strip() == TOOL_RESULT_OMIT:
                out.append(msg)
            else:
                out.append(_set_tool_content(msg, TOOL_RESULT_OMIT))
            continue
        if len(text) <= max_n:
            out.append(msg)
            continue
        trimmed = text[: max_n - 40].rstrip() + "\n…(tool output truncated)"
        out.append(_set_tool_content(msg, trimmed))
    return out
