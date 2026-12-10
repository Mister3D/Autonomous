"""Load tool name + description + JSON schema from the tool catalogue sources.

The ``pi_extensions/*.ts`` files are no longer executed. They remain the
locked description text (tests and the model see the same sentences). Execute
functions live in Python.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

_EXT_DIR = Path(__file__).resolve().parent.parent.parent / "pi_extensions"

_STRING = re.compile(r'"((?:\\.|[^"\\])*)"', re.S)


def _unescape(text: str) -> str:
    return (
        text.replace(r"\n", "\n")
        .replace(r"\t", "\t")
        .replace(r"\"", '"')
        .replace(r"\\", "\\")
    )


def _concat_strings(blob: str) -> str:
    return "".join(_unescape(m.group(1)) for m in _STRING.finditer(blob))


def _brace_span(text: str, open_at: int) -> str:
    depth = 0
    for i in range(open_at, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_at : i + 1]
    return text[open_at:]


def _schema_from_type(blob: str) -> dict[str, Any]:
    """Best-effort TypeBox → JSON Schema. Unknown shapes become free objects."""
    raw = blob.strip()
    optional = False
    if raw.startswith("Type.Optional"):
        optional = True
        inner = raw[len("Type.Optional") :].strip()
        if inner.startswith("(") and inner.endswith(")"):
            inner = inner[1:-1].strip()
        schema = _schema_from_type(inner)
        schema["_optional"] = True
        return schema
    desc = ""
    mdesc = re.search(r"description:\s*((?:\"(?:\\.|[^\"\\])*\"\s*\+?\s*)+)", raw, re.S)
    if mdesc:
        desc = _concat_strings(mdesc.group(1)).strip()
    if raw.startswith("Type.String"):
        schema: dict[str, Any] = {"type": "string"}
    elif raw.startswith("Type.Number") or raw.startswith("Type.Integer"):
        schema = {"type": "number"}
    elif raw.startswith("Type.Boolean"):
        schema = {"type": "boolean"}
    elif raw.startswith("Type.Array"):
        schema = {"type": "array", "items": {"type": "string"}}
        if "Type.Object" in raw:
            schema["items"] = {"type": "object", "additionalProperties": True}
    elif raw.startswith("Type.Object"):
        brace = raw.find("{")
        body = _brace_span(raw, brace)[1:-1] if brace >= 0 else ""
        props: dict[str, Any] = {}
        required: list[str] = []
        for prop_m in re.finditer(
            r"(?:^|,)\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(Type\.[A-Za-z]+)",
            body,
        ):
            key = prop_m.group(1)
            start = prop_m.start(2)
            # Take the type expression up to the next top-level comma.
            depth = 0
            end = start
            for i, ch in enumerate(body[start:], start):
                if ch in "({":
                    depth += 1
                elif ch in ")}":
                    depth -= 1
                elif ch == "," and depth == 0:
                    end = i
                    break
            else:
                end = len(body)
            child = _schema_from_type(body[start:end].strip().rstrip(","))
            is_opt = bool(child.pop("_optional", False))
            props[key] = child
            if not is_opt:
                required.append(key)
        schema = {
            "type": "object",
            "properties": props,
            "additionalProperties": True,
        }
        if required:
            schema["required"] = required
    else:
        schema = {"type": "object", "additionalProperties": True}
    if desc and "description" not in schema:
        schema["description"] = desc
    if optional:
        schema["_optional"] = True
    return schema


def _parse_file(text: str) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    for match in re.finditer(r"name:\s*\"([a-zA-Z0-9_]+)\"", text):
        name = match.group(1)
        window = text[match.end() : match.end() + 8000]
        desc_m = re.search(
            r"description:\s*((?:\"(?:\\.|[^\"\\])*\"\s*\+?\s*)+)",
            window,
            re.S,
        )
        description = _concat_strings(desc_m.group(1)).strip() if desc_m else name
        label_m = re.search(r"label:\s*\"((?:\\.|[^\"\\])*)\"", window)
        label = _unescape(label_m.group(1)) if label_m else name
        params: dict[str, Any] = {
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        }
        param_m = re.search(r"parameters:\s*Type\.Object\s*\(", window)
        if param_m:
            brace = window.find("{", param_m.end() - 1)
            if brace >= 0:
                parsed = _schema_from_type("Type.Object" + _brace_span(window, brace))
                parsed.pop("_optional", None)
                if parsed.get("type") == "object":
                    params = parsed
                    params.setdefault("additionalProperties", True)
        tools.append(
            {
                "name": name,
                "label": label,
                "description": description,
                "parameters": params,
            }
        )
    return tools


def _catalogue_stamp() -> tuple[tuple[str, int, int], ...]:
    """Mtimes of extension sources — busts the cache when ``*.ts`` change."""
    if not _EXT_DIR.is_dir():
        return ()
    stamp: list[tuple[str, int, int]] = []
    for path in sorted(_EXT_DIR.glob("*.ts")):
        try:
            st = path.stat()
        except OSError:
            continue
        stamp.append((path.name, int(st.st_mtime_ns), int(st.st_size)))
    return tuple(stamp)


@lru_cache(maxsize=4)
def _load_catalogue_cached(
    stamp: tuple[tuple[str, int, int], ...],
) -> dict[str, dict[str, Any]]:
    del stamp  # key only — always read current files
    found: dict[str, dict[str, Any]] = {}
    if not _EXT_DIR.is_dir():
        return found
    for path in sorted(_EXT_DIR.glob("*.ts")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for tool in _parse_file(text):
            found[tool["name"]] = tool
    return found


def load_catalogue() -> dict[str, dict[str, Any]]:
    """Tool name → description/schema from ``pi_extensions/*.ts``.

    Re-reads when any extension file changes (mtime/size). Without that, a
    long-lived ``serve --dev`` kept stale tool text after editing ``*.ts``.
    """
    return _load_catalogue_cached(_catalogue_stamp())


def openai_tools(extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """OpenAI chat-completions tool list (catalogue + first-party extras)."""
    out: list[dict[str, Any]] = []
    for tool in load_catalogue().values():
        out.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                },
            }
        )
    for tool in extra or []:
        out.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool["description"],
                    "parameters": tool["parameters"],
                },
            }
        )
    return out
