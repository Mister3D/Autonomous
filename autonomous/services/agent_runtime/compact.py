"""Context compaction without Pi: one summary, then chunked recovery."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("autonomous.agent_runtime.compact")

OVERLAP = 4
MAX_DEPTH = 8

STRUCTURE_HINT = """Use this EXACT format:

## Goal
[What is the user trying to accomplish?]

## Constraints & Preferences
- [Requirements mentioned by the user, or "(none)"]

## Progress
### Done
- [x] [Completed work]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues, if any]

## Key Decisions
- **[Decision]**: [Rationale]

## Next Steps
1. [What should happen next]

## Critical Context
- [Facts, paths, IDs, credentials *labels* (never secret values) needed to continue]
"""

SummarizeFn = Callable[[str], str]


def budgets() -> tuple[int, int]:
    """(reserve_tokens, keep_recent_tokens) from ~/.pi/agent/settings.json if present."""
    reserve, keep = 8192, 12000
    path = Path.home() / ".pi" / "agent" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return reserve, keep
    block = data.get("compaction") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return reserve, keep
    try:
        reserve = int(block.get("reserveTokens") or reserve)
    except (TypeError, ValueError):
        pass
    try:
        keep = int(block.get("keepRecentTokens") or keep)
    except (TypeError, ValueError):
        pass
    return max(1024, reserve), max(1024, keep)


def _text_of(msg: dict[str, Any]) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        bits: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                bits.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                bits.append(block)
        return "\n".join(bits)
    if msg.get("tool_calls"):
        names = []
        for call in msg["tool_calls"]:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict):
                names.append(str(fn.get("name") or ""))
            elif isinstance(call, dict):
                names.append(str(call.get("name") or ""))
        return "[tools] " + ", ".join(n for n in names if n)
    return ""


def render_transcript(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "unknown")
        text = _text_of(msg).strip()
        if not text:
            continue
        lines.append(f"{role}: {text}")
    return "\n\n".join(lines)


def _split(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    mid = max(1, len(messages) // 2)
    overlap = min(OVERLAP, mid, len(messages) - mid)
    right_from = max(0, mid - overlap)
    return messages[:mid], messages[right_from:]


def _prompt(conversation: str, previous: str | None) -> str:
    if previous and previous.strip():
        return (
            f"<conversation>\n{conversation}\n</conversation>\n\n"
            f"<previous-summary>\n{previous.strip()}\n</previous-summary>\n\n"
            "The messages above are NEW conversation messages to incorporate into "
            "the existing summary in <previous-summary>.\n"
            "Produce an updated structured checkpoint that another LLM can use to continue the work.\n"
            + STRUCTURE_HINT
        )
    return (
        f"<conversation>\n{conversation}\n</conversation>\n\n"
        "The messages above are a conversation to summarize. Create a structured "
        "context checkpoint summary that another LLM will use to continue the work.\n"
        + STRUCTURE_HINT
    )


def _summarize_span(
    messages: list[dict[str, Any]],
    summarize: SummarizeFn,
    *,
    depth: int,
    previous: str | None = None,
) -> tuple[str, int]:
    """Return (summary, passes). Raises RuntimeError if every attempt fails."""
    if not messages:
        return previous or "", 0
    transcript = render_transcript(messages)
    try:
        text = (summarize(_prompt(transcript, previous)) or "").strip()
    except Exception as exc:
        text = ""
        log.info("compaction summary failed (depth %s): %s", depth, exc)
    if text:
        return text, 1
    if depth >= MAX_DEPTH or len(messages) < 2:
        raise RuntimeError(
            "chunked compaction recovery failed; try lowering the thinking level and retry"
        )
    left, right = _split(messages)
    left_sum, left_passes = _summarize_span(left, summarize, depth=depth + 1)
    right_sum, right_passes = _summarize_span(
        right, summarize, depth=depth + 1, previous=left_sum
    )
    return right_sum or left_sum, left_passes + right_passes + 1


def align_tool_tail_start(messages: list[dict[str, Any]], start: int) -> int:
    """Move a tail start back so it does not open on an orphan tool result.

    Compaction keeps a recent verbatim tail. If that tail begins on a ``tool``
    row, the matching assistant ``tool_calls`` were summarized away. Muse
    Glimmer then rejects the next request: ``tool message has no name and no
    matching tool_call_id``.
    """
    idx = max(0, min(int(start), len(messages)))
    while (
        idx > 0
        and idx < len(messages)
        and str(messages[idx].get("role") or "") in ("tool", "toolResult")
    ):
        idx -= 1
    return idx


def compact_messages(
    messages: list[dict[str, Any]],
    summarize: SummarizeFn,
    *,
    keep_recent: int = 6,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Replace the older span with a checkpoint. Recent messages stay verbatim."""
    if len(messages) <= keep_recent + 1:
        keep_recent = max(1, len(messages) // 2)
    start = align_tool_tail_start(messages, len(messages) - keep_recent)
    head = messages[:start]
    tail = messages[start:]
    if not head:
        raise RuntimeError("nothing to compact")
    summary, passes = _summarize_span(head, summarize, depth=0)
    checkpoint = [
        {
            "role": "user",
            "content": (
                "[compacted context]\n"
                + summary
                + "\n\nContinue the task from this checkpoint. Do not repeat it back."
            ),
        },
        {
            "role": "assistant",
            "content": "Understood. I will continue from the checkpoint.",
        },
    ]
    return checkpoint + tail, {
        "passes": passes,
        "chunked": passes > 1,
        "recovery": passes > 1,
    }
