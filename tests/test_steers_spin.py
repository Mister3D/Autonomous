"""Spin steers: look loops and pointer-synthesis shells, not echo batches."""

from __future__ import annotations

import pytest

from autonomous.services.agent.steers import (
    _approach_steer_for,
    _command_invokes_pointer_synth,
    spin_should_abort,
)


def _turn(state: dict) -> None:
    state["approach_steered_turn"] = False


def _call(state, tool, args=None, *, is_error=False, details=None, timed_out=False):
    return _approach_steer_for(
        state,
        tool,
        args or {},
        is_error=is_error,
        details={} if details is None else details,
        timed_out=timed_out,
    )


def _shell(state, command, *, code=0, is_error=False):
    details = {"error": True} if is_error else {"exit_code": code}
    return _call(
        state,
        "vm_terminal_exec",
        {"command": command},
        is_error=is_error,
        details=details,
    )


def _look(state, tool="vm_look"):
    return _call(state, tool, {}, details={"ok": True})


@pytest.mark.parametrize(
    "command",
    [
        "xdotool click 1",
        "Xdotool click 1",
        "/usr/bin/xdotool mousemove 1 2",
        "DISPLAY=:1 xdotool click 1",
        "sudo -n xdotool key ctrl+s",
        "sudo -u autonomous xdotool click 1",
        "env DISPLAY=:1 xdotool click 1",
        "bash -lc 'xdotool click 1'",
        "wmctrl -a Calc && xdotool click 1",
        "wmctrl -l",
        "wmctrl -r :ACTIVE: -e 0,10,10,200,200",
        "true && xdotool click 1",
        "echo hi; xte 'mousemove 1 2'",
        "echo $(xdotool getmouselocation)",
        "timeout 5 xdotool click 1",
        "timeout -k 2 5 xdotool click 1",
        "eval 'xdotool click 1'",
        "xte 'key Return'",
        "xdotool click 1 2>&1",
    ],
)
def test_pointer_invocation_is_detected(command):
    assert _command_invokes_pointer_synth(command)


@pytest.mark.parametrize(
    "command",
    [
        "echo 12",
        "echo xdotool",
        "echo 'xdotool click 1'",
        "echo '$(xdotool getmouselocation)'",
        "echo 1 # xdotool click 1",
        "apt-get install -y xdotool",
        "sudo apt-get install -y xdotool",
        "command -v xdotool",
        "grep xdotool /tmp/log",
        "bash -lc 'echo xdotool'",
        "python3 -c 'import os; os.system(\"xdotool click 1\")'",
        "wmctrl -a Calc",
        "wmctrl -i -a 0x0123456",
        "wmctrl -xa libreoffice-calc.LibreOffice",
        'bash -c "wmctrl -a Calc"',
        "DISPLAY=:1 wmctrl -a Drawing",
        "sudo wmctrl -a Calculator",
    ],
)
def test_mentioning_a_pointer_tool_is_not_an_invocation(command):
    assert not _command_invokes_pointer_synth(command)


def test_echo_250_does_not_steer_or_abort():
    state: dict = {}
    for n in range(1, 251):
        assert _shell(state, f"echo {n}", code=0) is None
        _turn(state)
    assert not spin_should_abort(state)
    assert int(state.get("spin_shell_total") or 0) == 0
    assert int(state.get("spin_look_total") or 0) == 0


def test_varying_successful_xdotool_steers_then_aborts():
    state: dict = {}
    seen: list[tuple[int, str]] = []
    for i in range(1, 41):
        text = _shell(state, f"xdotool mousemove {i} {i}", code=0)
        if text:
            seen.append((i, text))
        _turn(state)
    assert [n for n, _ in seen] == [4, 6]
    assert "shell use" in seen[0][1]
    assert "ran 4 times" in seen[0][1]
    assert "Do not ask permission" in seen[0][1]
    assert "has now run 6 times" in seen[1][1]
    assert "Do NOT call vm_terminal_exec" in seen[1][1]
    assert all("failed" not in text for _, text in seen)
    assert spin_should_abort(state)
    assert state["spin_shell_total"] == 40


def test_one_wave_of_xdotool_still_reaches_abort():
    state: dict = {}
    texts = []
    for _ in range(40):
        text = _shell(state, "xdotool click 1", code=0)
        if text:
            texts.append(text)
    assert len(texts) == 1
    assert "shell use" in texts[0]
    assert spin_should_abort(state)


def test_identical_failing_xdotool_steers_on_the_command_then_aborts():
    state: dict = {}
    steers: list[tuple[int, str]] = []
    for i in range(1, 41):
        text = _shell(state, "xdotool click 1", code=1)
        if text:
            steers.append((i, text))
        _turn(state)
    assert steers[0][0] == 2
    assert "failed 2 times" in steers[0][1]
    # Fail steers own turns 2 and 4; shell-spin last lands on 6 once approach
    # levels are exhausted for that identical command.
    assert any("shell use" in text and n == 6 for n, text in steers)
    assert spin_should_abort(state)


def test_blocked_xdotool_errors_still_count():
    state: dict = {}
    for i in range(40):
        _shell(
            state,
            f"xdotool mousemove {i} 0",
            is_error=True,
        )
        _turn(state)
    assert spin_should_abort(state)
    assert state["spin_shell_total"] == 40


def test_repeated_failing_apt_does_not_abort():
    state: dict = {}
    first = None
    for _ in range(45):
        text = _shell(state, "apt-get install -y gimp", code=100)
        if text and first is None:
            first = text
        _turn(state)
    assert first and "failed 2 times" in first
    assert not spin_should_abort(state)
    assert int(state.get("spin_shell_total") or 0) == 0


@pytest.mark.parametrize(
    "command",
    [
        "echo xdotool",
        "echo 'xdotool click 1'",
        "apt-get install -y xdotool",
        "command -v xdotool",
        "echo 1 # xdotool click 1",
    ],
)
def test_non_invocations_do_not_abort_when_repeated(command):
    state: dict = {}
    for _ in range(45):
        assert _shell(state, command, code=0) is None
        _turn(state)
    assert not spin_should_abort(state)
    assert int(state.get("spin_shell_total") or 0) == 0


def test_echo_between_xdotool_does_not_reset_the_shell_streak():
    state: dict = {}
    for i in range(3):
        assert _shell(state, f"xdotool mousemove {i} 1", code=0) is None
        _turn(state)
    assert _shell(state, "echo 4", code=0) is None
    _turn(state)
    text = _shell(state, "xdotool mousemove 8 1", code=0)
    assert text and "ran 4 times" in text
    assert state["spin_shell_count"] == 4


def test_wmctrl_activate_does_not_spin():
    state: dict = {}
    for i in range(45):
        assert _shell(state, f"wmctrl -a win{i}", code=0) is None
        _turn(state)
    assert not spin_should_abort(state)
    assert int(state.get("spin_shell_total") or 0) == 0


def test_look_spin_steer_names_pointer_tools_only():
    state: dict = {}
    switch = None
    for _ in range(4):
        switch = _look(state)
        _turn(state)
    assert switch
    for name in ("vm_key", "vm_type", "vm_drag", "vm_click"):
        assert name in switch
    assert "ONE screenshot" in switch
    assert "continue the task" in switch
    assert "menus or keyboard" in switch.lower() or "keyboard chord" in switch.lower()
    assert "do not launch another desktop app" in switch.lower()
    lowered = switch.lower()
    assert "different tool" not in lowered
    assert "shell" not in lowered
    assert "xdotool" not in lowered
    last = None
    for _ in range(2):
        last = _look(state)
        _turn(state)
    assert last
    assert "ONE screenshot" in last
    assert "vm_key" in last or "keyboard" in last.lower()
    assert "Do NOT call vm_look" in last
    assert "stay on the current app" in last.lower() or "verifying look" in last.lower()
    assert "hop once" in last.lower() or "unusable" in last.lower()
    last_l = last.lower()
    assert "different tool" not in last_l
    assert "shell" not in last_l
    assert "xdotool" not in last_l


def test_looks_between_xdotool_do_not_reset_the_shell_streak():
    state: dict = {}
    for i in range(3):
        assert _shell(state, f"xdotool mousemove {i} 4", code=0) is None
        _turn(state)
    for _ in range(3):
        _look(state)
        _turn(state)
    text = _shell(state, "xte 'mousemove 1 2'", code=0)
    assert text and "shell use" in text
    assert state["spin_shell_count"] == 4
    assert state["spin_look_count"] == 3


def test_xdotool_between_looks_does_not_reset_the_look_streak():
    state: dict = {}
    for _ in range(3):
        assert _look(state) is None
        _turn(state)
    assert _shell(state, "xdotool click 1", is_error=True) is None
    _turn(state)
    text = _look(state)
    assert text and "screen reading" in text
    assert state["spin_look_count"] == 4
    assert state["spin_shell_total"] == 1


def test_echo_between_looks_does_not_abort_early():
    state: dict = {}
    for i in range(39):
        _look(state)
        _shell(state, f"echo {i}", code=0)
        _turn(state)
        assert not spin_should_abort(state)
        assert state["spin_look_count"] == i + 1
    _look(state)
    assert spin_should_abort(state)
    assert int(state.get("spin_shell_total") or 0) == 0


def test_alternating_look_and_xdotool_share_the_abort_ceiling():
    state: dict = {}
    for i in range(19):
        _look(state)
        _shell(state, f"xdotool mousemove {i} 0", code=0)
        _turn(state)
        assert not spin_should_abort(state)
    _look(state)
    _shell(state, "xdotool click 1", code=0)
    assert spin_should_abort(state)
    assert state["spin_look_total"] == 20
    assert state["spin_shell_total"] == 20


def test_look_only_still_aborts_at_forty():
    state: dict = {}
    for _ in range(39):
        _look(state, "vm_ground")
        _turn(state)
    assert not spin_should_abort(state)
    _look(state, "vm_ground")
    assert spin_should_abort(state)


def test_vm_click_clears_shell_streak_but_not_look_streak():
    state: dict = {}
    for i in range(3):
        _shell(state, f"xdotool mousemove {i} 1", code=0)
        _turn(state)
    assert _call(state, "vm_click", {"x": 1, "y": 1}, details={"ok": True}) is None
    _turn(state)
    for i in range(3):
        assert _shell(state, f"xdotool mousemove {i} 2", code=0) is None
        _turn(state)
    assert state["spin_shell_count"] == 3
    assert state["spin_shell_total"] == 6
    assert not spin_should_abort(state)

    for _ in range(3):
        _look(state)
        _turn(state)
    assert _call(state, "vm_click", {"x": 2, "y": 2}, details={"ok": True}) is None
    _turn(state)
    text = _look(state)
    assert text and "screen reading" in text
    assert state["spin_look_count"] == 4


def test_typing_clears_streaks_but_not_abort_totals():
    state: dict = {}
    for _ in range(10):
        _look(state)
    for i in range(10):
        _shell(state, f"xdotool click {i}", code=0)
    assert _call(state, "vm_type", {"text": "12"}, details={"ok": True}) is None
    assert state["spin_look_count"] == 0
    assert state["spin_shell_count"] == 0
    assert state["spin_look_total"] == 10
    assert state["spin_shell_total"] == 10
    assert not spin_should_abort(state)
    _shell(state, "xdotool click 1", code=0)
    for _ in range(29):
        _shell(state, "xdotool key Return", code=0)
    assert state["spin_shell_total"] == 40
    assert spin_should_abort(state)


def test_bare_vm_key_does_not_clear_the_look_streak():
    """Escape/Return between looks must not reset vision spin (dialog thrash)."""
    state: dict = {}
    for _ in range(3):
        assert _look(state) is None
        _turn(state)
    assert _call(state, "vm_key", {"key": "Escape"}, details={"ok": True}) is None
    _turn(state)
    text = _look(state)
    assert text and "screen reading" in text
    assert state["spin_look_count"] == 4
    # After desk GUI is active, bare keys must not wash a shell soft-gate;
    # typed text still clears it.
    for i in range(3):
        _shell(state, f"xdotool mousemove {i} 9", code=0)
        _turn(state)
    assert _call(state, "vm_key", {"key": "Return"}, details={"ok": True}) is None
    assert state["spin_shell_count"] == 3
    assert _call(state, "vm_type", {"text": "ok"}, details={"ok": True}) is None
    assert state["spin_shell_count"] == 0


def test_last_look_spin_gates_further_vision_until_progress():
    state: dict = {}
    last = None
    for _ in range(6):
        last = _look(state)
        _turn(state)
    assert last and "has now run" in last
    assert state.get("spin_vision_gated") is True
    assert _call(state, "vm_type", {"text": "x"}, details={"ok": True}) is None
    assert state.get("spin_vision_gated") is False


def test_screenshot_does_not_clear_the_shell_streak():
    state: dict = {}
    for i in range(3):
        _shell(state, f"xdotool mousemove {i} 3", code=0)
        _turn(state)
    assert _call(state, "vm_screenshot", {}, details={"ok": True}) is None
    _turn(state)
    text = _shell(state, "xdotool mousemove 9 3", code=0)
    assert text and "ran 4 times" in text


def _stroke(x=100, y=100, x2=200, y2=220):
    """A drag that clears soft-gates (travel ≥ min, unique fingerprint)."""
    return {"x": x, "y": y, "x2": x2, "y2": y2}


def test_second_setsid_launch_steers_against_app_hop():
    state: dict = {}
    assert (
        _shell(state, "DISPLAY=:1 setsid drawing & sleep 2", code=0) is None
    )
    _turn(state)
    text = _shell(state, "DISPLAY=:1 setsid gimp & sleep 2", code=0)
    assert text and "Stop hopping" in text
    assert state["gui_launch_count"] == 2
    assert state.get("spin_hop_gated") is True
    _turn(state)
    # A real stroke clears the hop counter; a 1px jitter must not.
    assert _call(state, "vm_drag", {"x": 1, "y": 1, "x2": 2, "y2": 2}, details={"ok": True}) is None
    assert state.get("spin_hop_gated") is True
    assert _call(state, "vm_drag", _stroke(), details={"ok": True}) is None
    assert state.get("gui_launch_count") == 0
    assert state.get("spin_hop_gated") is False


def test_vm_key_flood_steers_and_soft_gates_without_pointer_progress():
    state: dict = {}
    switch = None
    for i in range(4):
        switch = _call(
            state, "vm_key", {"key": "Alt+F"}, details={"ok": True}
        )
        _turn(state)
    assert switch and "keyboard chords" in switch
    assert "wmctrl -a" in switch
    assert state["spin_key_count"] == 4
    last = None
    for _ in range(2):
        last = _call(state, "vm_key", {"key": "Down"}, details={"ok": True})
        _turn(state)
    assert last and "Do NOT call vm_key" in last
    assert state.get("spin_key_gated") is True
    # Looks, toolbar clicks, and micro-drags must not clear the keyboard soft-gate.
    assert _look(state) is None
    assert state.get("spin_key_gated") is True
    assert _call(state, "vm_click", {"x": 1, "y": 1}, details={"ok": True}) is None
    assert state.get("spin_key_gated") is True
    assert _call(
        state, "vm_drag", {"x": 1, "y": 1, "x2": 2, "y2": 2}, details={"ok": True}
    ) is None
    assert state.get("spin_key_gated") is True
    assert _call(state, "vm_drag", _stroke(), details={"ok": True}) is None
    assert state.get("spin_key_gated") is False
    assert state.get("spin_key_count") == 0


def test_micro_and_duplicate_drags_do_not_wash_look_or_key_gates():
    state: dict = {}
    last = None
    for _ in range(6):
        last = _look(state)
        _turn(state)
    assert last and "has now run" in last
    assert state.get("spin_vision_gated") is True
    # Micro-drag: no clear.
    assert _call(
        state, "vm_drag", {"x": 10, "y": 10, "x2": 20, "y2": 15}, details={"ok": True}
    ) is None
    assert state.get("spin_vision_gated") is True
    assert state["spin_look_count"] == 6
    # First real stroke clears the streak but keeps the soft-gate until verify.
    assert _call(state, "vm_drag", _stroke(400, 300, 700, 560), details={"ok": True}) is None
    assert state.get("spin_vision_gated") is True
    assert state.get("spin_vision_verify_pending") is True
    assert state["spin_look_count"] == 0
    # Verifying look reopens the gate.
    assert _look(state) is None
    assert state.get("spin_vision_gated") is False
    assert state.get("spin_vision_verify_pending") is False
    # Re-arm the look gate.
    for _ in range(6):
        last = _look(state)
        _turn(state)
    assert state.get("spin_vision_gated") is True
    # Same stroke again must not wash the gate (048-style repeat drag).
    assert _call(state, "vm_drag", _stroke(400, 300, 700, 560), details={"ok": True}) is None
    assert state.get("spin_vision_gated") is True
    assert state["spin_look_count"] == 6
    assert not state.get("spin_vision_verify_pending")
    # A different path clears the streak and arms verify — not a full wash.
    assert _call(state, "vm_drag", _stroke(450, 300, 700, 480), details={"ok": True}) is None
    assert state.get("spin_vision_gated") is True
    assert state.get("spin_vision_verify_pending") is True
    assert state["spin_look_count"] == 0
    assert _look(state) is None
    assert state.get("spin_vision_gated") is False


def test_vm_click_flood_steers_and_soft_gates_without_pointer_progress():
    state: dict = {}
    switch = None
    for i in range(4):
        switch = _call(
            state, "vm_click", {"x": i, "y": i}, details={"ok": True}
        )
        _turn(state)
    assert switch and "pointer clicks" in switch
    assert state["spin_click_count"] == 4
    last = None
    for i in range(2):
        last = _call(
            state, "vm_click", {"x": 10 + i, "y": 10}, details={"ok": True}
        )
        _turn(state)
    assert last and "Do NOT call vm_click" in last
    assert state.get("spin_click_gated") is True
    # Micro-drag does not reopen clicks; a real stroke does.
    assert _call(
        state, "vm_drag", {"x": 1, "y": 1, "x2": 2, "y2": 2}, details={"ok": True}
    ) is None
    assert state.get("spin_click_gated") is True
    assert _call(state, "vm_drag", _stroke(), details={"ok": True}) is None
    assert state.get("spin_click_gated") is False
    assert state.get("spin_click_count") == 0


def test_shell_pointer_last_steer_soft_gates_until_progress():
    state: dict = {}
    last = None
    for i in range(6):
        last = _shell(state, f"xdotool mousemove {i} {i}", code=0)
        _turn(state)
    assert last and "has now run 6 times" in last
    assert state.get("spin_shell_gated") is True
    assert _call(state, "vm_type", {"text": "ok"}, details={"ok": True}) is None
    assert state.get("spin_shell_gated") is False
    assert state.get("spin_shell_count") == 0


def test_desk_gui_shell_flood_soft_gates_ordinary_commands():
    """After a desktop app is up, greps/source dives share the shell soft-gate."""
    state: dict = {}
    assert _shell(state, "DISPLAY=:1 setsid mypaint &", code=0) is None
    assert state.get("desk_gui_active") is True
    _turn(state)
    switch = None
    for i in range(4):
        switch = _shell(state, f"grep -n Color /usr/lib/app/gui{i}.py | head", code=0)
        _turn(state)
    assert switch and "shell use" in switch
    assert state["spin_shell_count"] == 4
    last = None
    for i in range(2):
        last = _shell(state, f"sed -n '{i},10p' /usr/lib/app/gui.py", code=0)
        _turn(state)
    assert last and "Do NOT call vm_terminal_exec" in last
    assert state.get("spin_shell_gated") is True
    # Toolbar click must not wash the desk-shell gate.
    assert _call(state, "vm_click", {"x": 1, "y": 1}, details={"ok": True}) is None
    assert state.get("spin_shell_gated") is True
    # Focus-only stays uncounted / allowed at the latch layer.
    assert _shell(state, "wmctrl -a MyPaint", code=0) is None
    assert state.get("spin_shell_count") == 6
    assert _call(state, "vm_drag", _stroke(), details={"ok": True}) is None
    assert state.get("spin_shell_gated") is False
    assert state.get("spin_shell_count") == 0


def test_echo_batch_without_desk_gui_is_not_shell_spin():
    state: dict = {}
    for i in range(8):
        assert _shell(state, f"echo {i}", code=0) is None
        _turn(state)
    assert state.get("spin_shell_count", 0) == 0
    assert not state.get("spin_shell_gated")


def test_failed_vm_key_counts_toward_key_spin():
    state: dict = {}
    for _ in range(3):
        # Fail-streak may steer early; key flood still increments.
        _call(
            state,
            "vm_key",
            {"key": "Alt+F"},
            details={"ok": False},
            is_error=True,
        )
        _turn(state)
    text = _call(
        state,
        "vm_key",
        {"key": "Alt+F"},
        details={"ok": False},
        is_error=True,
    )
    assert text and "keyboard chords" in text
    assert state["spin_key_count"] == 4


def test_gui_app_discovery_detected():
    from autonomous.services.agent.steers import (
        command_is_gui_app_discovery,
        gui_app_discovery_refusal,
    )

    assert command_is_gui_app_discovery("which gimp")
    assert command_is_gui_app_discovery("command -v drawing")
    assert command_is_gui_app_discovery("apt search paint")
    assert command_is_gui_app_discovery(
        "find /usr/bin -name '*paint*' 2>/dev/null | head"
    )
    assert command_is_gui_app_discovery(
        "grep -R Ellipse /usr/share/applications | head"
    )
    assert not command_is_gui_app_discovery("wmctrl -a Drawing")
    assert not command_is_gui_app_discovery("wmctrl -l")
    assert not command_is_gui_app_discovery("pgrep -a drawing")
    assert not command_is_gui_app_discovery("echo hello")
    assert gui_app_discovery_refusal("which gimp", desk_gui_active=False) is None
    text = gui_app_discovery_refusal("which gimp", desk_gui_active=True)
    assert text and "discover GUI apps" in text


def test_pre_stroke_steer_after_many_tools_without_drag():
    state: dict = {}
    assert _shell(state, "DISPLAY=:1 setsid drawing &", code=0) is None
    _turn(state)
    text = None
    # Mix clicks (not look-spin) so the pre-stroke counter can reach 12
    # without the look soft-gate swallowing the path.
    for i in range(14):
        text = _call(
            state, "vm_click", {"x": i, "y": i}, details={"ok": True}
        )
        _turn(state)
        if text and "before a real stroke" in text:
            break
    assert text and "before a real stroke" in text
    assert "shape tool" in text or "ellipse" in text
    assert state.get("spin_pre_stroke_tools", 0) >= 12
    # A real stroke clears the pre-stroke counter.
    assert _call(state, "vm_drag", _stroke(), details={"ok": True}) is None
    assert state.get("spin_had_stroke") is True
    assert state.get("spin_pre_stroke_tools") == 0
