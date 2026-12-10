"""Keep each provider request inside the model's image budget.

Older pictures stay in the session file and in the chat. Only the newest N
image blocks are sent (same rule as the former vision_budget hook).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

PLACEHOLDER = (
    "(earlier image omitted: this model accepts only a few images per request; "
    "the picture is still in the chat — take a fresh screenshot if you need that screen)"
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
