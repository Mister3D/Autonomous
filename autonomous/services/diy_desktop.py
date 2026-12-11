"""Refuse one-off scripted GUIs that stand in for a real desktop app.

When the task needs a calculator, drawing tool, spreadsheet, etc., the agent
must install/launch a packaged application — not invent a Tk/Qt/pygame
mini-app, and not drive that app's headless batch/script API from the shell
to fake a GUI result. Tool text already says so; this is the execution check
for shell and files_write.

Image *file* synthesis (PIL/cairo/Wand/ImageMagick/pixel scripts that write
a PNG/JPEG for the user) is allowed **until** a packaged desktop app is
already in play for the task (``desk_gui_active`` / a ``setsid`` GUI launch).
After that, the same synthesis is a DIY stand-in for the GUI and is refused.
Analysing desk screenshots to choose clicks remains a separate policy
(vm_look / vm_ground).
"""

from __future__ import annotations

import re

DIY_DESKTOP_REFUSAL = (
    "Refused: this writes or runs a one-off Tk/Qt/pygame/scripted-canvas "
    "mini-app that fakes a desktop tool, or drives a desktop app's headless "
    "batch/script API from the shell (e.g. gimp -b / Script-Fu) instead of "
    "the real GUI. "
    "Install and launch a real packaged app of that kind "
    "(apt/dnf/… then DISPLAY=:1 setsid … → wmctrl -a → maximize), then use "
    "vm_ground → vm_click / vm_drag / vm_type / vm_key. "
    "Generating an image *file* (PIL, cairo, ImageMagick, …) to share with "
    "the user is fine until a desktop app is already launched for this task — "
    "then stay in that GUI (or switch packaged apps once). Ordinary scripts, "
    "installs, and process checks are fine."
)

DIY_IMAGE_AFTER_GUI_REFUSAL = (
    "Refused: a packaged desktop app is already active for this task, so "
    "shell image-file synthesis (PIL / cairo / ImageMagick / Wand) would "
    "fake the GUI result. Stay in the open app with vm_ground → "
    "vm_click / vm_drag / vm_type / vm_key, or kill it and launch another "
    "packaged app of the same kind once. Do not write a PNG from Python to "
    "replace the desktop UI."
)

DESK_CAPTURE_SHELL_REFUSAL = (
    "Refused: a packaged desktop app is already active for this task, so "
    "shell desktop captures (scrot / gnome-screenshot) burn the tool budget "
    "and skip the chat path. Use vm_screenshot and paste the markdown into "
    "the assistant reply for the user-facing capture. Installs and "
    "process checks (command -v / which) are fine."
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

# Image-file synthesis that produces a drawing deliverable (allowed alone;
# refused once a desk GUI app is already active for the task).
# Import-only / version checks must not match — require a draw or save op.
_IMAGE_LIB = re.compile(
    r"(?:"
    r"from\s+PIL\b|import\s+PIL\b|ImageDraw\b|Image\.new\b|"
    r"import\s+cairo\b|from\s+cairo\b|"
    r"from\s+wand\.image\b|import\s+wand\b|"
    r"(?<![A-Za-z0-9_])(?:convert|magick)(?![A-Za-z0-9_])"
    r")",
    re.IGNORECASE,
)
_IMAGE_DRAW_OR_SAVE = re.compile(
    r"(?:"
    r"ImageDraw\.Draw\b|\.save\s*\(|\.polygon\b|\.ellipse\b|\.line\b|"
    r"\.rectangle\b|\.pieslice\b|\.arc\b|"
    r"write_to_png\b|ImageSurface\b|"
    r"-draw\b|-fill\b|xc:|canvas:"
    r")",
    re.IGNORECASE,
)

# Shell desktop captures — refuse once a GUI app is active (prefer vm_screenshot).
_SHELL_DESK_CAPTURE = re.compile(
    r"(?<![A-Za-z0-9_])(?:scrot|gnome-screenshot)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
# Process checks / package installs of those tools stay allowed.
_SHELL_DESK_CAPTURE_CHECK_OR_INSTALL = re.compile(
    r"(?is)^\s*(?:"
    r"(?:command\s+-v|which|type)\s+(?:scrot|gnome-screenshot)\s*"
    r"(?:(?:\|\||&&|;)\s*(?:sudo\s+)?(?:apt(?:-get)?|dnf|yum|pacman)\s+"
    r"install\b[^\n]*)?"
    r"|"
    r"(?:sudo\s+)?(?:apt(?:-get)?|dnf|yum|pacman)\s+install\b[^\n]*\b"
    r"(?:scrot|gnome-screenshot)\b[^\n]*"
    r")\s*$"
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
    )


def image_file_synth_text(text: str | None) -> bool:
    """True when ``text`` synthesises a drawn image file (PIL/cairo/IM/…)."""
    blob = text or ""
    if not blob.strip():
        return False
    return bool(_IMAGE_LIB.search(blob) and _IMAGE_DRAW_OR_SAVE.search(blob))


def desk_capture_shell_text(text: str | None) -> bool:
    """True when ``text`` invokes scrot/gnome-screenshot (not check/install)."""
    blob = (text or "").strip()
    if not blob or not _SHELL_DESK_CAPTURE.search(blob):
        return False
    if _SHELL_DESK_CAPTURE_CHECK_OR_INSTALL.match(blob):
        return False
    return True


def diy_desktop_refusal_for_content(
    content: str | None, *, desk_gui_active: bool = False
) -> str | None:
    """Error text when writing a DIY desktop mini-app via files_write."""
    if diy_desktop_text(content):
        return DIY_DESKTOP_REFUSAL
    if desk_gui_active and image_file_synth_text(content):
        return DIY_IMAGE_AFTER_GUI_REFUSAL
    return None


def diy_desktop_refusal(
    command: str | None, *, desk_gui_active: bool = False
) -> str | None:
    """Error text when a shell command embeds or runs a DIY desktop mini-app."""
    text = (command or "").strip()
    if not text:
        return None
    if diy_desktop_text(text):
        return DIY_DESKTOP_REFUSAL
    if desk_gui_active and image_file_synth_text(text):
        return DIY_IMAGE_AFTER_GUI_REFUSAL
    if desk_gui_active and desk_capture_shell_text(text):
        return DESK_CAPTURE_SHELL_REFUSAL
    return None
