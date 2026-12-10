"""Refuse one-off scripted GUIs that stand in for a real desktop app.

When the task needs a calculator, drawing tool, spreadsheet, etc., the agent
must install/launch a packaged application — not invent a Tk/Qt/pygame
mini-app, not synthesize the deliverable with PIL/pixel scripts, and not
drive that app's headless batch/script API from the shell to fake a GUI
result. Tool text already says so; this is the execution check for shell
and files_write.
"""

from __future__ import annotations

import re

DIY_DESKTOP_REFUSAL = (
    "Refused: this writes or runs a one-off Tk/Qt/pygame/scripted-canvas "
    "mini-app, synthesizes the desktop deliverable with a pixel/image "
    "script (PIL/ImageDraw, cairo, Wand, raw pixel loops, …), or drives a "
    "desktop app's headless batch/script API from the shell "
    "(e.g. gimp -b / Script-Fu) instead of the real GUI. "
    "Install and launch a real packaged app of that kind "
    "(apt/dnf/… then DISPLAY=:1 setsid …), then use "
    "vm_ground → vm_click / vm_drag / vm_type / vm_key. "
    "Ordinary scripts, installs, and process checks are fine."
)

# Strong signals that the payload is a DIY desktop stand-in, not a library note.
_TK = re.compile(
    r"(?:from\s+tkinter|import\s+tkinter)\b.*?"
    r"(?:\b(?:Canvas|Tk|mainloop)\b|create_(?:oval|arc|line|rectangle|polygon)\b)",
    re.IGNORECASE | re.DOTALL,
)
_PYGAME = re.compile(
    r"(?:import\s+pygame|from\s+pygame\b).*?"
    r"(?:display\.set_mode|pygame\.display)",
    re.IGNORECASE | re.DOTALL,
)
_QT = re.compile(
    r"(?:from\s+Py(?:Qt[56]|Side[26])|import\s+Py(?:Qt[56]|Side[26])).*?"
    r"(?:QApplication|QMainWindow|QWidget|QPainter|QGraphicsView)",
    re.IGNORECASE | re.DOTALL,
)
_GTK = re.compile(
    r"(?:import\s+gi\b|from\s+gi\.repository).*?"
    r"(?:Gtk\.(?:Window|Application)|Gdk)",
    re.IGNORECASE | re.DOTALL,
)
# Headless / batch APIs that bypass the desktop UI the agent should drive.
# Keep libreoffice --headless alone: PDF/export benches use it legitimately.
_HEADLESS_APP = re.compile(
    r"(?<![A-Za-z0-9_])(?:gimp|inkscape)(?![A-Za-z0-9_])"
    r"[^\n;|&]{0,160}?"
    r"(?:(?<![A-Za-z0-9_])(?:-b|--batch(?:-interpreter)?|--export-(?:filename|type|png|pdf)|--export-file)(?![A-Za-z0-9_])|"
    r"script-fu)",
    re.IGNORECASE,
)
# Script-Fu / PDB payloads written to disk then fed to gimp -b (heredoc or files).
_SCRIPT_FU = re.compile(
    r"(?:gimp-(?:image-new|layer-new|ellipse-select|ellipse-fill|"
    r"edit-fill|file-png-save|drawable-edit)|"
    r"script-fu-|plug-in-script-fu)",
    re.IGNORECASE,
)
# Pixel / image synthesis that produces the GUI deliverable outside the desk.
# Import alone is fine (version check); drawing + save is the bypass.
# Import of ImageDraw alone is fine (probe); Draw()/Image.new + shape/save is not.
_PIL_DRAW = re.compile(
    r"(?:from\s+PIL\s+import\b|import\s+PIL\b|from\s+pillow\b|import\s+pillow\b).*?"
    r"(?:ImageDraw\.Draw\b|Image\.new\b|\.ellipse\b|\.polygon\b|\.line\b|"
    r"\.rectangle\b|\.arc\b|\.pieslice\b|\.chord\b|\.point\b)",
    re.IGNORECASE | re.DOTALL,
)
_PIL_SAVE_DRAW = re.compile(
    r"(?:ImageDraw\.Draw\b|\bImage\.new\b).*?"
    r"(?:\.save\b|\.ellipse\b|\.polygon\b|\.rectangle\b|\.line\b|\.arc\b)",
    re.IGNORECASE | re.DOTALL,
)
_CAIRO = re.compile(
    r"(?:import\s+cairo\b|from\s+cairo\b|import\s+cairocffi\b).*?"
    r"(?:\.arc\b|\.stroke\b|\.fill\b|ImageSurface|PDFSurface|\.write_to_png\b)",
    re.IGNORECASE | re.DOTALL,
)
_WAND = re.compile(
    r"(?:from\s+wand(?:\.image)?\s+import\b|import\s+wand\b).*?"
    r"(?:Image\(|\.draw\b|Drawing\()",
    re.IGNORECASE | re.DOTALL,
)
# ImageMagick shape synthesis (not a generic convert of an existing file alone).
_IMAGEMAGICK_SHAPE = re.compile(
    r"(?<![A-Za-z0-9_])(?:convert|magick)(?![A-Za-z0-9_])"
    r"[^\n]{0,200}?"
    r"(?:-draw\b|-fill\b.*?(?:circle|ellipse|rectangle)|(?:circle|ellipse|rectangle)\s+\d)",
    re.IGNORECASE,
)
# Raw pixel loops that stamp a PNG/JPEG deliverable.
_PIXEL_LOOP = re.compile(
    r"(?:putpixel|\.load\(\)|Image\.frombytes|tobytes\(\)|"
    r"numpy\.zeros\s*\([^)]*(?:uint8|dtype).*?\).*?"
    r"(?:imwrite|\.save\b|imageio|cv2\.imwrite))",
    re.IGNORECASE | re.DOTALL,
)


def diy_desktop_text(text: str | None) -> bool:
    """True when ``text`` looks like a DIY desktop GUI stand-in."""
    blob = text or ""
    if not blob.strip():
        return False
    return bool(
        _TK.search(blob)
        or _PYGAME.search(blob)
        or _QT.search(blob)
        or _GTK.search(blob)
        or _HEADLESS_APP.search(blob)
        or _SCRIPT_FU.search(blob)
        or _PIL_DRAW.search(blob)
        or _PIL_SAVE_DRAW.search(blob)
        or _CAIRO.search(blob)
        or _WAND.search(blob)
        or _IMAGEMAGICK_SHAPE.search(blob)
        or _PIXEL_LOOP.search(blob)
    )


def diy_desktop_refusal_for_content(content: str | None) -> str | None:
    """Error text when writing a DIY desktop mini-app via files_write."""
    if diy_desktop_text(content):
        return DIY_DESKTOP_REFUSAL
    return None


def diy_desktop_refusal(command: str | None) -> str | None:
    """Error text when a shell command embeds or runs a DIY desktop mini-app."""
    text = (command or "").strip()
    if not text:
        return None
    if diy_desktop_text(text):
        return DIY_DESKTOP_REFUSAL
    return None
