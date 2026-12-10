"""vm_terminal_exec refuses GUI drivers and still allows installs and checks."""

from __future__ import annotations

import pytest

from autonomous.services.agent_runtime.api import ApiResult, ToolApi
from autonomous.services.agent_runtime.catalog import load_catalogue
from autonomous.services.agent_runtime.tools import ToolRunner
from autonomous.services.errors import AutonomousError
from autonomous.services.gui_input import GUI_INPUT_REFUSAL, gui_input_refusal
from autonomous.services import bots as bots_svc
from autonomous.services import terminal as term_svc


REFUSED = [
    "xdotool click 1",
    "xdotool key ctrl+a",
    "xdotool type hello",
    "xdotool mousemove 10 10 click 1",
    "xdotool search --name Foo windowactivate",
    "/usr/bin/xdotool click 1",
    "DISPLAY=:1 xdotool key Return",
    "sudo xdotool click 1",
    "sudo -n xdotool click 1",
    "sudo -u autonomous xdotool click 1",
    "env DISPLAY=:1 xdotool click 1",
    "setsid xdotool click 1",
    "nohup xdotool click 1",
    "timeout 5 xdotool click 1",
    "timeout -k 2 5 xdotool click 1",
    "command xdotool click 1",
    "command -p xdotool click 1",
    "bash -lc 'xdotool click 1'",
    'bash -c "DISPLAY=:1 xdotool mousemove 1 1 click 1"',
    "sh -c 'ydotool click 1'",
    "ydotool click --repeat 1 1",
    "xte 'mousemove 1 1' 'mouseclick 1'",
    "echo ok && xdotool click 1",
    "xdotool click 1 | tee /tmp/out",
    "echo $(xdotool getmouselocation)",
    "eval 'xdotool key a'",
    """python3 -c 'import os; os.system("xdotool click 1")'""",
    """python3 -c 'import subprocess; subprocess.check_call(["xdotool", "click", "1"])'""",
    """perl -e 'system("xte mousemove 1 1")'""",
    r"find . -exec xdotool click 1 \;",
    "echo 1 | xargs xdotool",
    "bash <<EOF\nxdotool click 1\nEOF",
    "$(command -v xdotool) click 1",
    "nice -n 5 xdotool click 1",
    "stdbuf -oL xdotool click 1",
    "Xdotool click 1",
    ">/dev/null xdotool click 1",
    r"\xdotool click 1",
    "sudo -n env DISPLAY=:1 timeout 2 xdotool click 1",
    "{ xdotool click 1; }",
    'bash -c "$(which xdotool) click 1"',
    "busybox sh -c 'xdotool click 1'",
    "bash -s <<< 'xdotool click 1'",
    "python3 - <<'PY'\nimport os\nos.system('xdotool click 1')\nPY",
    "apt-get install xdotool",
    "apt install -y xdotool",
    "sudo apt-get install -y xdotool",
    "sudo apt-get install -y xdotool ydotool xautomation",
    "sudo apt-get install -y curl xdotool",
    "apt-get -y install xvkbd",
    "apt-get install xdotool:amd64",
    "apt-get install xdotool=1:3",
    "DEBIAN_FRONTEND=noninteractive apt-get install -y xdotool",
    "dnf install -y ydotool",
    "yum install xte",
    "pacman -S xdotool",
    "pacman -Syu xvkbd",
    "pip install xdotool",
    "pip3 install --user ydotool",
    "python3 -m pip install xdotool",
    "command -v xdotool || sudo apt-get install -y xdotool",
    "bash -lc 'sudo apt-get install -y xdotool'",
]

ALLOWED = [
    "sudo apt-get update",
    "sudo apt-get install -y curl",
    "sudo apt-get install -y libreoffice",
    "apt-get remove xdotool",
    "apt search xdotool",
    "apt-cache search xdotool",
    "dnf search xdotool",
    "pacman -Ss xdotool",
    "pip show xdotool",
    "command -v xdotool",
    "command -V xdotool",
    "which xdotool",
    "type xdotool",
    "dpkg -l xdotool",
    "dpkg -s xdotool",
    "ps aux | grep xdotool",
    "ps aux | grep -E 'xdotool|ydotool'",
    "pgrep -a xdotool",
    "pidof xdotool",
    "killall xdotool",
    "pkill -f xdotool",
    "echo xdotool",
    'echo "do not use xdotool"',
    "DISPLAY=:1 setsid libreoffice --calc",
    "wmctrl -a Calculator",
    "date",
    "uname -a",
    """python3 -c 'print("xdotool")'""",
    """python3 -c 'print("xdotool click 1")'""",
    "bash -lc 'sudo apt-get install -y curl'",
    "echo $(command -v xdotool)",
    "cat <<EOF\nxdotool click 1\nEOF",
    "ls /usr/bin/xdotool",
    "grep xdotool notes.txt",
    "echo $((1+2))",
    "true",
    "sleep 1",
]


@pytest.mark.parametrize("command", REFUSED)
def test_gui_drivers_are_refused(command):
    assert gui_input_refusal(command) == GUI_INPUT_REFUSAL


@pytest.mark.parametrize("command", ALLOWED)
def test_installs_and_process_checks_are_allowed(command):
    assert gui_input_refusal(command) is None


def test_refusal_names_the_gui_tools():
    text = GUI_INPUT_REFUSAL
    for name in ("vm_ground", "vm_click", "vm_drag", "vm_type", "vm_key"):
        assert name in text


def test_catalogue_states_the_server_refusal():
    desc = load_catalogue()["vm_terminal_exec"]["description"]
    assert "never xdotool" in desc
    assert "The server refuses" in desc
    assert "ydotool" in desc
    assert "xte" in desc
    param = load_catalogue()["vm_terminal_exec"]["parameters"]["properties"]["command"]
    assert "xvkbd are refused" in param["description"]
    assert "apt/pip installs" in param["description"]


def test_tool_refuses_without_calling_the_api():
    api = ToolApi(base="http://127.0.0.1:9", token="t", bot="b")

    def boom(*_a, **_k):
        raise AssertionError("terminal API should not be called")

    api.call = boom  # type: ignore[method-assign]
    out = ToolRunner(api).tool_vm_terminal_exec(
        {"command": "DISPLAY=:1 xdotool mousemove 10 10 click 1"}
    )
    text = out["content"][0]["text"]
    assert out["details"]["error"] is True
    assert out["details"]["code"] == "gui_input_refused"
    assert "vm_ground" in text
    assert "vm_click" in text


def test_tool_still_runs_an_unrelated_install():
    api = ToolApi(base="http://127.0.0.1:9", token="t", bot="b")
    seen: dict = {}

    def fake(_method, _path, body=None, timeout=None):
        del timeout
        seen["body"] = body
        return ApiResult(True, 200, {"output": "ok", "exit_code": 0, "id": 1})

    api.call = fake  # type: ignore[method-assign]
    out = ToolRunner(api).tool_vm_terminal_exec(
        {"command": "sudo apt-get install -y curl"}
    )
    assert seen["body"]["command"] == "sudo apt-get install -y curl"
    assert not out["details"].get("error")
    assert "exit_code=0" in out["content"][0]["text"]


def test_exec_refuses_xdotool_before_the_desk_wakes(home, monkeypatch):
    from autonomous.services import desk as desk_svc

    bots_svc.create_bot("GuiRefuse", slug="guirefuse", home=home)
    called: list[str] = []

    def boom(*_a, **_k):
        called.append("wake")
        raise AssertionError("desk should not wake")

    monkeypatch.setattr(desk_svc, "ensure_awake_for_tool", boom)
    with pytest.raises(AutonomousError) as exc:
        term_svc.exec_command("guirefuse", "xdotool click 1", home=home)
    assert exc.value.code == "gui_input_refused"
    assert "vm_ground" in exc.value.message
    assert called == []


def test_exec_refuses_installing_xdotool_before_the_desk_wakes(home, monkeypatch):
    from autonomous.services import desk as desk_svc

    bots_svc.create_bot("GuiApt", slug="guiapt", home=home)
    called: list[str] = []

    def boom(*_a, **_k):
        called.append("wake")
        raise AssertionError("desk should not wake")

    monkeypatch.setattr(desk_svc, "ensure_awake_for_tool", boom)
    with pytest.raises(AutonomousError) as exc:
        term_svc.exec_command(
            "guiapt", "sudo apt-get install -y xdotool", home=home
        )
    assert exc.value.code == "gui_input_refused"
    assert called == []


def test_exec_unrelated_install_still_reaches_the_desk(home):
    bots_svc.create_bot("GuiCurl", slug="guicurl", home=home)
    with pytest.raises(AutonomousError) as exc:
        term_svc.exec_command("guicurl", "sudo apt-get install -y curl", home=home)
    assert exc.value.code == "no_capability"
