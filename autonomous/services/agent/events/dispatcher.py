"""Pi RPC event dispatch table.

Handlers live on the live run (``lifecycle.PiAgent`` closures today). This
module documents the event surface and provides a tiny dispatcher so new
handlers can register without growing another ``if/elif`` chain.
"""

from __future__ import annotations

from typing import Any, Callable

EventHandler = Callable[[dict[str, Any]], None]

# Pi event ``type`` values Autonomous handles on a live run.
PI_EVENT_TYPES = frozenset(
    {
        "compaction_start",
        "compaction_end",
        "message_update",
        "tool_execution_start",
        "tool_execution_end",
        "agent_settled",
        "message_end",
        "auto_retry_end",
    }
)


def dispatch(
    record: dict[str, Any],
    handlers: dict[str, EventHandler],
    *,
    default: EventHandler | None = None,
) -> bool:
    """Call the handler for ``record['type']``. Returns True if handled."""
    rtype = str(record.get("type") or "")
    handler = handlers.get(rtype) or default
    if handler is None:
        return False
    handler(record)
    return True
