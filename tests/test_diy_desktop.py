"""Refuse DIY Tk/Qt/pygame mini-apps that stand in for packaged desktop tools."""

from __future__ import annotations

import pytest

from autonomous.services.diy_desktop import (
    DIY_DESKTOP_REFUSAL,
    diy_desktop_refusal,
    diy_desktop_refusal_for_content,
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


@pytest.mark.parametrize(
    "blob",
    [
        TK_APP,
        PYGAME_APP,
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


def test_files_write_ordinary_script_ok(home):
    bots_svc.create_bot("diy-ok", home=home)
    entry = files_svc.write_text("diy-ok", "math.py", OK_SCRIPT, home=home)
    assert entry.get("path") == "math.py" or "math.py" in str(entry)
