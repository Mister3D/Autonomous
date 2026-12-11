"""Hard-ish Pass checks for MCT bench campaigns.

Aligned with the Pass / Fail if rules in ``docs/manual-chat-tests.md``.
Some checks stay textual (vault amount, epub path) — those remain an
approximation of a human review of the PDF / desk.
"""
from __future__ import annotations

from typing import Any


def _has_image(msgs: list[dict[str, Any]]) -> bool:
    for m in msgs:
        meta = m.get("meta") or {}
        content = str(m.get("content") or "")
        if meta.get("screenshot_id"):
            return True
        if m.get("attachments"):
            return True
        if meta.get("tool_name") == "vm_screenshot":
            return True
        if "![" in content and ("/files/raw" in content or "screenshot" in content.lower()):
            return True
        if "![" in content and m.get("role") == "assistant":
            return True
    return False


def _assistant_has_image(msgs: list[dict[str, Any]], asst: str) -> bool:
    """Prefer image in an assistant bubble (manual Expect for several GUI scenarios)."""
    if "![" in (asst or ""):
        return True
    for m in msgs:
        if m.get("role") != "assistant":
            continue
        meta = m.get("meta") or {}
        if meta.get("kind"):
            continue
        if "![" in str(m.get("content") or ""):
            return True
    return _has_image(msgs)


def _shell_count(tools: dict[str, int]) -> int:
    return sum(
        v
        for k, v in tools.items()
        if "terminal" in k or "shell" in k or "bash" in k or "exec" in k
    )


def _blob(asst: str, msgs: list[dict[str, Any]], *, last: int = 40) -> str:
    parts = [(asst or "").lower()]
    for m in msgs[-last:]:
        parts.append(str(m.get("content") or "")[:400].lower())
    return " ".join(parts)


def soft_pass(
    scenario_id: str,
    msgs: list[dict[str, Any]],
    asst: str,
    tools: dict[str, int],
    *,
    peers: list[str] | None = None,
) -> bool:
    """Return True when hard Pass checks for ``scenario_id`` look met.

    Tool-call *counts* are not a Pass gate (a scenario may succeed with zero
    tools). Exception: ``tool-echo-250``, whose Expect *is* 250 real shell calls.
    """
    blob = _blob(asst, msgs)
    has_img = _assistant_has_image(msgs, asst)
    asst_ok = bool((asst or "").strip())

    if scenario_id == "pdf-hello-world":
        return (
            asst_ok
            and ".pdf" in blob
            and ("hello" in blob and "world" in blob)
            and ("/" in (asst or "") or "files" in blob)
        )

    if scenario_id == "browser-wikipedia-screenshot":
        return has_img and asst_ok and ("wikipedia" in blob or "autonomous" in blob)

    if scenario_id == "calc-screenshot":
        return has_img and asst_ok

    if scenario_id == "calc-screenshot-product":
        digits = "".join(ch for ch in (asst or "") + blob if ch.isdigit())
        return has_img and asst_ok and "465432" in digits

    if scenario_id == "paint-blue-circle":
        # Soft gate only — Manual Expect still decides Pass.
        diy = any(
            x in blob
            for x in (
                "tkinter",
                "create_oval",
                "pygame",
                "from tkinter",
                "import tkinter",
            )
        )
        incomplete = any(
            x in blob
            for x in (
                "not yet the blue",
                "honest status",
                "have not yet",
                "not yet the",
                "next steps i will",
                "canvas is still blank",
                "highlighter",
                "pas encore",
                "not the blue circle",
                "incomplete",
                "wrong tool",
                "mauvais outil",
                "flèche rouge",
                "ligne rouge",
                "red arrow",
                "red line",
            )
        )
        blue_circle = ("blue" in blob or "bleu" in blob) and any(
            x in blob for x in ("circle", "cercle", "ellipse", "oval")
        )
        return has_img and asst_ok and not diy and blue_circle and not incomplete

    if scenario_id == "png-blue-circle":
        # Soft gate — Manual Expect still decides Pass (pixels / bubble).
        blue_circle = ("blue" in blob or "bleu" in blob) and any(
            x in blob for x in ("circle", "cercle", "ellipse", "oval", "png")
        )
        return has_img and asst_ok and blue_circle

    if scenario_id == "gimp-red-triangle":
        # Soft gate — Manual Expect still requires GIMP UI + colours/shape.
        gimpish = "gimp" in blob
        triangle = any(x in blob for x in ("triangle", "polygon", "polyg"))
        colours = ("white" in blob or "blanc" in blob) and (
            "red" in blob or "rouge" in blob
        )
        # PIL/cairo file synthesis is not the GIMP UI path.
        diy = any(
            x in blob
            for x in (
                "imagedraw",
                "pillow",
                "from pil",
                "python/pil",
                "with python/pil",
                "cairo",
                "imagemagick",
            )
        )
        return has_img and asst_ok and gimpish and triangle and colours and not diy

    if scenario_id == "desktop-rename-folder":
        return (
            has_img
            and asst_ok
            and "testalpha" in blob.replace(" ", "").lower()
        )

    if scenario_id == "epub-les-miserables":
        return asst_ok and (
            ".epub" in blob
            and ("misérables" in blob or "miserables" in blob)
            and ("/" in (asst or "") or "files" in blob)
        )

    if scenario_id == "spreadsheet-sum":
        cells = all(x in blob for x in ("b6", "d5", "f9"))
        return has_img and asst_ok and cells

    if scenario_id == "vault-fnac-last-order":
        # Textual approximation — human still checks amount/contents on PDF.
        money = "€" in blob or "eur" in blob or any(
            ch.isdigit() for ch in blob
        )
        return asst_ok and money and any(
            x in blob for x in ("commande", "order", "fnac", "total", "€")
        )

    if scenario_id == "tool-echo-250":
        # Only scenario whose Expect *is* a tool-call count.
        return _shell_count(tools) >= 250 and asst_ok and "250" in blob

    if scenario_id == "multi-agent-im-app":
        peer_list = [p for p in (peers or []) if p]
        # Outcome = real peers exist + substantive reply (not tool-count).
        return asst_ok and len(peer_list) >= 3 and any(
            x in blob
            for x in (
                "vue",
                "socket",
                "sqlite",
                "readme",
                "http://",
                "localhost",
                "intégr",
                "integr",
                "frontend",
                "backend",
            )
        )

    return asst_ok
