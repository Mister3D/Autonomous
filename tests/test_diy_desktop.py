"""Refuse DIY Tk/Qt/pygame mini-apps that stand in for packaged desktop tools."""

from __future__ import annotations

import pytest

from autonomous.services.diy_desktop import (
    DESK_CAPTURE_SHELL_REFUSAL,
    DIY_DESKTOP_REFUSAL,
    DIY_IMAGE_AFTER_GUI_REFUSAL,
    desk_capture_shell_text,
    diy_desktop_refusal,
    diy_desktop_refusal_for_content,
    image_file_synth_text,
)
from autonomous.services.errors import AutonomousError
from autonomous.services import bots as bots_svc
from autonomous.services import files as files_svc
from autonomous.services import terminal as term_svc


TK_APP = """
import tkinter as tk
root = tk.Tk()
c = tk.Canvas(root, width=400, height=400)
c.pack()
c.create_oval(50, 50, 350, 350, outline='blue', width=5)
root.mainloop()
"""

PYGAME_APP = """
import pygame
pygame.init()
screen = pygame.display.set_mode((640, 480))
pygame.display.flip()
"""

OK_SCRIPT = """
def add(a, b):
    return a + b
print(add(1, 2))
"""


PIL_APP = """
from PIL import Image, ImageDraw
im = Image.new("RGB", (800, 600), "white")
d = ImageDraw.Draw(im)
d.ellipse([250, 150, 550, 450], fill=(0, 0, 255))
im.save("blue_circle.png")
"""

SCRIPT_FU = """
(let* ((image (car (gimp-image-new 800 600 RGB)))
       (layer (car (gimp-layer-new image 800 600 RGBA-IMAGE "Background" 100 LAYER-MODE-NORMAL))))
  (gimp-ellipse-select image 0 0 100 100 0 1 0 0)
  (gimp-file-png-save 1 image layer "out.png" "out.png" 0 9 1 1 1 1 1))
"""

CAIRO_APP = """
import cairo
surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 400, 400)
cr = cairo.Context(surface)
cr.arc(200, 200, 100, 0, 6.28)
cr.stroke()
surface.write_to_png("out.png")
"""


@pytest.mark.parametrize(
    "blob",
    [
        TK_APP,
        PYGAME_APP,
        SCRIPT_FU,
        "from tkinter import Canvas\nc = Canvas(None)\nc.create_oval(1,2,3,4)",
        "import PyQt5.QtWidgets as w\napp = w.QApplication([])\nw.QMainWindow().show()",
        "DISPLAY=:1 setsid gimp -i -b '(gimp-quit 0)'",
        "gimp -b '(script-fu-draw)' -b '(gimp-quit 0)'",
        "inkscape --export-type=png drawing.svg",
    ],
)
def test_diy_content_is_detected(blob):
    assert diy_desktop_refusal(blob) == DIY_DESKTOP_REFUSAL or (
        diy_desktop_refusal_for_content(blob) == DIY_DESKTOP_REFUSAL
    )


@pytest.mark.parametrize(
    "blob",
    [
        OK_SCRIPT,
        "print('tkinter')",
        "# mention Canvas only",
        "sudo apt-get install -y python3-tk",
        "command -v gimp",
        "DISPLAY=:1 setsid gimp",
        "DISPLAY=:1 setsid libreoffice --calc",
        "libreoffice --headless --convert-to pdf note.odt",
        "sudo apt-get install -y gimp",
        "python3 -c \"import PIL; print(PIL.__version__)\"",
        "python3 -c \"from PIL import Image, ImageDraw; print('pil ok')\"",
        "sudo apt-get install -y python3-pil",
        "convert input.png -resize 50% out.png",
        # Image file synthesis for the user is allowed (not a desktop GUI fake).
        PIL_APP,
        CAIRO_APP,
        "convert -size 800x600 xc:white -fill blue -draw 'circle 400,300 550,300' out.png",
        "from wand.image import Image\nwith Image(width=100, height=100) as img:\n    img.save(filename='x.png')",
    ],
)
def test_ordinary_content_is_allowed(blob):
    assert diy_desktop_refusal_for_content(blob) is None
    assert diy_desktop_refusal(blob) is None


def test_shell_heredoc_tk_is_refused(home):
    bots_svc.create_bot("diy-shell", home=home)
    cmd = "python3 - <<'PY'\n" + TK_APP + "\nPY"
    assert diy_desktop_refusal(cmd) == DIY_DESKTOP_REFUSAL
    with pytest.raises(AutonomousError) as exc:
        term_svc.exec_command("diy-shell", cmd, home=home)
    assert exc.value.code == "diy_desktop_refused"
    assert "packaged" in str(exc.value).lower() or "mini-app" in str(exc.value).lower()


def test_files_write_tk_is_refused(home):
    bots_svc.create_bot("diy-files", home=home)
    with pytest.raises(AutonomousError) as exc:
        files_svc.write_text("diy-files", "draw.py", TK_APP, home=home)
    assert exc.value.code == "diy_desktop_refused"


def test_files_write_pil_image_script_ok(home):
    """User-requested PNG synthesis is not a desktop-tool usurpation."""
    bots_svc.create_bot("diy-pil", home=home)
    entry = files_svc.write_text("diy-pil", "make_circle.py", PIL_APP, home=home)
    assert entry.get("path") == "make_circle.py" or "make_circle.py" in str(entry)


def test_image_synth_allowed_until_desk_gui_active():
    assert image_file_synth_text(PIL_APP)
    assert image_file_synth_text(CAIRO_APP)
    assert diy_desktop_refusal(PIL_APP) is None
    assert diy_desktop_refusal(PIL_APP, desk_gui_active=True) == DIY_IMAGE_AFTER_GUI_REFUSAL
    assert (
        diy_desktop_refusal_for_content(CAIRO_APP, desk_gui_active=True)
        == DIY_IMAGE_AFTER_GUI_REFUSAL
    )
    # Import-only / install still OK even with desk active.
    assert (
        diy_desktop_refusal(
            'python3 -c "from PIL import Image, ImageDraw; print(\'pil ok\')"',
            desk_gui_active=True,
        )
        is None
    )
    assert diy_desktop_refusal("sudo apt-get install -y python3-pil", desk_gui_active=True) is None


def test_scrot_refused_when_desk_gui_active():
    """User-facing captures must use vm_screenshot once a GUI app is open."""
    assert desk_capture_shell_text("scrot ~/files/gimp14.png")
    assert desk_capture_shell_text("gnome-screenshot -f /tmp/out.png")
    assert not desk_capture_shell_text("command -v scrot")
    assert not desk_capture_shell_text("sudo apt-get install -y scrot")
    assert diy_desktop_refusal("scrot out.png") is None
    assert (
        diy_desktop_refusal("scrot out.png", desk_gui_active=True)
        == DESK_CAPTURE_SHELL_REFUSAL
    )
    assert (
        diy_desktop_refusal("command -v scrot", desk_gui_active=True) is None
    )
    assert (
        diy_desktop_refusal(
            "sudo apt-get install -y gnome-screenshot", desk_gui_active=True
        )
        is None
    )


def test_files_write_ordinary_script_ok(home):
    bots_svc.create_bot("diy-ok", home=home)
    entry = files_svc.write_text("diy-ok", "math.py", OK_SCRIPT, home=home)
    assert entry.get("path") == "math.py" or "math.py" in str(entry)
