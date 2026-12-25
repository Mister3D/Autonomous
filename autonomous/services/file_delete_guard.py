"""Stop the bot treating ~/files, ~/workspace, and ~/shared as separate copies.

Those three paths are the same private folder. A command that lists both and
then ``rm`` one « duplicate » deletes the real files. Ordinary deletes of a
single path stay allowed. The human Terminal tab is a different PTY.
"""

from __future__ import annotations

import re

ALIAS_REFUSAL = (
    "Refused: ~/files, ~/workspace, and ~/shared are the same folder. "
    "A path under one name is not a duplicate of the same path under another. "
    "Do not rm, mv, or rmdir one alias to clean the other — that deletes the "
    "real files. Use a single path and continue."
)

ALIAS_NOTE = (
    "\nNOTE: ~/files, ~/workspace, and ~/shared are the same folder. "
    "Identical listings are not two copies. Do not delete one path as a "
    "duplicate of the other."
)

_ALIAS_PATH = re.compile(
    r"(?:^|[\s;|&='\"`(])"
    r"(?:/home/autonomous/|~/|\$HOME/)?"
    r"(files|workspace|shared)"
    r"(/[^\s;|&<>\"']*)?",
    re.IGNORECASE,
)
_MUTATE = re.compile(
    r"(?:^|[\s;|&])(?:sudo\s+|busybox\s+)?"
    r"(?:rm|unlink|rmdir|shred|mv|cp)\b",
    re.IGNORECASE,
)
_GLOB_TAIL = re.compile(r"/[^/]*[*?\[][^/]*$")


def alias_mentions(command: str) -> list[tuple[str, str]]:
    """``(alias, relative path)`` pairs mentioned in ``command``."""
    found: list[tuple[str, str]] = []
    for match in _ALIAS_PATH.finditer(command or ""):
        alias = match.group(1).lower()
        rel = _normalize_rel(match.group(2) or "")
        found.append((alias, rel))
    return found


def same_path_under_two_aliases(command: str) -> bool:
    """True when the same relative path appears under two alias names."""
    by_rel: dict[str, set[str]] = {}
    for alias, rel in alias_mentions(command):
        by_rel.setdefault(rel, set()).add(alias)
    return any(len(aliases) > 1 for aliases in by_rel.values())


def command_mutates_bot_files(command: str) -> bool:
    return bool(_MUTATE.search(command or ""))


def alias_duplicate_refusal(command: str) -> str | None:
    """Refuse a mutate that treats two aliases of one path as two copies."""
    if not command_mutates_bot_files(command):
        return None
    if not same_path_under_two_aliases(command):
        return None
    return ALIAS_REFUSAL


def alias_folder_note(command: str) -> str:
    """Host note after a command that named the same path under two aliases."""
    if same_path_under_two_aliases(command):
        return ALIAS_NOTE
    return ""


def _normalize_rel(raw: str) -> str:
    text = (raw or "").strip().rstrip(".,;:")
    if text.startswith("/"):
        text = text[1:]
    text = _GLOB_TAIL.sub("", "/" + text if text else "")
    text = text.lstrip("/")
    parts = [p for p in text.split("/") if p and p != "."]
    return "/".join(parts)
