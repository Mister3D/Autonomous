"""End-of-turn YES/NO check: did the assistant finish the user's objective?"""

from __future__ import annotations

import re
from typing import Any

GOAL_CHECK_MARK = "GOAL CHECK"
MAX_GOAL_CONTINUES = 4

GOAL_CHECK_PROMPT = (
    f"{GOAL_CHECK_MARK}\n"
    "The assistant just ended its turn with no tool calls.\n"
    "Is the user's objective fully reached?\n"
    "Answer with exactly one word: YES or NO.\n"
    "YES only if the user got what they asked for, including a plain "
    "question that was fully answered, or a correct stop after the user "
    "asked to stop.\n"
    "NO if work remains, the answer is incomplete, the assistant only "
    "described a plan, or it stopped early."
)

GOAL_CONTINUE_STEER = (
    "HOST — the user's objective is not finished. Continue the same task "
    "now. Use tools if work remains. Do not repeat the previous incomplete "
    "reply. When the objective is actually done, give the final answer."
)

_VERDICT = re.compile(r"\b(YES|NO|OUI|NON)\b", re.IGNORECASE)


def parse_goal_verdict(text: str) -> bool | None:
    """True = reached, False = not reached, None = unreadable (fail open)."""
    raw = (text or "").strip()
    if not raw:
        return None
    first = raw.splitlines()[0].strip().strip("`\"'* ")
    match = _VERDICT.search(first) or _VERDICT.search(raw)
    if match:
        return match.group(1).upper() in ("YES", "OUI")
    token = first.upper()
    if token in ("Y",):
        return True
    if token in ("N",):
        return False
    return None


def is_guard_token_reply(text: str) -> bool:
    blob = (text or "").upper()
    return "GUARD:STOP" in blob or "GUARD:CONTINUE" in blob


def is_goal_check_messages(messages: list[dict[str, Any]] | None) -> bool:
    if not messages:
        return False
    last = messages[-1] if isinstance(messages[-1], dict) else {}
    return GOAL_CHECK_MARK in str(last.get("content") or "")
