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
        "wmctrl -r :ACTIVE: -b add,fullscreen",
        "wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz",
        "wmctrl -i -r 0x0123456 -b add,fullscreen",
        "DISPLAY=:1 wmctrl -r Drawing -b add,fullscreen",
        "wmctrl -a Calc && wmctrl -r :ACTIVE: -b add,fullscreen",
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
    assert "Do NOT call pointer-injection shells" in seen[1][1]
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


def test_wmctrl_fullscreen_does_not_spin():
    from autonomous.services.agent.steers import command_is_window_focus_only

    fill = "wmctrl -r :ACTIVE: -b add,fullscreen"
    maxed = "wmctrl -r :ACTIVE: -b add,maximized_vert,maximized_horz"
    chain = "wmctrl -a Calc && wmctrl -r :ACTIVE: -b add,fullscreen"
    assert command_is_window_focus_only(fill)
    assert command_is_window_focus_only(maxed)
    assert command_is_window_focus_only(chain)
    state: dict = {}
    for i in range(20):
        assert _shell(state, fill, code=0) is None
        assert _shell(state, maxed, code=0) is None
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
    # Default: no setsid launches yet → hop wording still allowed.
    assert "switch once" in last.lower() or "packaged" in last.lower()
    last_l = last.lower()
    assert "different tool" not in last_l
    assert "shell" not in last_l
    assert "xdotool" not in last_l


def test_look_spin_last_blocks_hop_wording_after_two_launches():
    state: dict = {"gui_launch_count": 2, "spin_hop_gated": True}
    last = None
    for _ in range(6):
        last = _look(state)
        _turn(state)
    assert last
    assert "Do NOT call vm_look" in last
    low = last.lower()
    assert "menus" in low or "keyboard" in low or "chord" in low
    assert "do not launch" in low or "setsid" in low
    assert "switch once" not in low
    assert "another packaged" not in low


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


def test_desk_gui_keeps_ordinary_shells_free():
    """After a desktop app is up, apt/which/grep stay outside the shell soft-gate."""
    state: dict = {}
    assert _shell(state, "DISPLAY=:1 setsid mypaint &", code=0) is None
    assert state.get("desk_gui_active") is True
    _turn(state)
    for cmd in (
        "which gimp",
        "command -v kolourpaint",
        "apt search paint",
        "sudo apt-get update",
        "grep -n Color /usr/lib/app/gui.py | head",
        "echo probe",
    ):
        assert _shell(state, cmd, code=0) is None
        _turn(state)
    assert state.get("spin_shell_count", 0) == 0
    assert not state.get("spin_shell_gated")
    # Pointer injectors still soft-gate even with the desk active.
    last = None
    for i in range(6):
        last = _shell(state, f"xdotool mousemove {i} {i}", code=0)
        _turn(state)
    assert last and "has now run 6 times" in last
    assert state.get("spin_shell_gated") is True
    # Focus-only and ordinary search stay free under the latch.
    assert _shell(state, "wmctrl -a MyPaint", code=0) is None
    assert _shell(state, "which inkscape", code=0) is None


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


def test_ground_click_arms_click_verify_before_drag():
    from autonomous.services.agent.steers import note_click_verify_after_look

    state: dict = {}
    assert (
        _call(
            state,
            "vm_ground",
            {"instruction": "the ellipse tool on the toolbar"},
            details={"ok": True, "action": "click", "x": 20, "y": 80},
        )
        is None
    )
    assert state.get("pending_control_click")
    _turn(state)
    tip = _call(
        state, "vm_click", {"x": 20, "y": 80}, details={"ok": True}
    )
    assert tip and "confirm the UI mode" in tip
    assert state.get("spin_click_verify_pending") is True
    # Confirming look clears the latch.
    _turn(state)
    assert (
        note_click_verify_after_look(
            state,
            "vm_look",
            "Toolbar shows Ellipse tool selected and active.",
        )
        is None
    )
    assert not state.get("spin_click_verify_pending")


def test_click_verify_miss_twice_steers_menus_not_re_ground():
    from autonomous.services.agent.steers import note_click_verify_after_look

    state: dict = {
        "spin_click_verify_pending": True,
        "click_verify_expect": "the rectangle tool on the toolbar",
        "click_verify_misses": 0,
    }
    miss = note_click_verify_after_look(
        state, "vm_look", "Pencil tool is selected. Blank canvas."
    )
    assert miss and "does not show the control" in miss
    assert state["click_verify_misses"] == 1
    assert state.get("spin_click_verify_pending") is True
    _turn(state)
    last = note_click_verify_after_look(
        state, "vm_look", "Still the Pencil tool. Nothing drawn."
    )
    assert last and "two verifying looks" in last
    assert "Do not re-ground" not in last or "Stop grounding" in last
    assert state.get("spin_click_verify_pending") is True
    # Menus/key clear the latch.
    _turn(state)
    assert _call(state, "vm_key", {"key": "Alt+T"}, details={"ok": True}) is None
    assert not state.get("spin_click_verify_pending")


def test_dialog_and_focus_grounds_skip_click_verify():
    state: dict = {}
    assert (
        _call(
            state,
            "vm_ground",
            {"instruction": "the No button"},
            details={"ok": True, "action": "click"},
        )
        is None
    )
    assert not state.get("pending_control_click")
    _turn(state)
    assert (
        _call(
            state,
            "vm_ground",
            {"instruction": "the Name Box"},
            details={"ok": True, "action": "click"},
        )
        is None
    )
    assert not state.get("pending_control_click")
    _turn(state)
    tip = _call(state, "vm_click", {"x": 1, "y": 1}, details={"ok": True})
    # No pending control → no verify tip / latch (may still click-spin later).
    assert tip is None or "confirm the UI mode" not in tip
    assert not state.get("spin_click_verify_pending")


def test_two_ground_strip_rejects_steer_menus():
    state: dict = {}
    first = _call(
        state,
        "vm_ground",
        {"instruction": "the ellipse tool on the toolbar"},
        details={"ok": False},
        is_error=True,
    )
    assert first is None or "same control family" not in first
    _turn(state)
    second = _call(
        state,
        "vm_ground",
        {"instruction": "ellipse tool on the toolbar again"},
        details={"ok": False},
        is_error=True,
    )
    assert second and "same control family" in second
    assert "Do NOT call vm_ground on that icon strip" in second
    assert state.get("ground_reject_count") == 2


def test_look_confirms_goal_and_verify_latch():
    from autonomous.services.agent.steers import (
        _look_confirms_goal,
        goal_look_mismatch,
        note_empty_surface_after_stroke,
    )

    assert _look_confirms_goal(
        "draw a blue circle", "a blue circle sits in the middle"
    )
    assert not _look_confirms_goal(
        "draw a blue circle", "some drawing on the canvas"
    )
    assert goal_look_mismatch(
        "draw a blue circle", "a red diagonal line across the canvas"
    )[0]

    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
        "chat_shot_verify_needed": True,
    }
    # Inconclusive look: no mismatch steer, verify stays.
    assert (
        note_empty_surface_after_stroke(
            state,
            "vm_look",
            "some drawing on the canvas",
            user_goal="draw a blue circle",
        )
        is None
    )
    assert state.get("chat_shot_verify_needed") is True

    # Positive confirm clears verify.
    assert (
        note_empty_surface_after_stroke(
            state,
            "vm_look",
            "a blue circle in the center",
            user_goal="draw a blue circle",
        )
        is None
    )
    assert "chat_shot_verify_needed" not in state

    # Mismatch sets incomplete + stroke gate.
    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
        "chat_shot_verify_needed": True,
    }
    steer = note_empty_surface_after_stroke(
        state,
        "vm_look",
        "a red diagonal line across the canvas",
        user_goal="draw a blue circle",
    )
    assert steer and "does not match" in steer
    assert state.get("desk_surface_incomplete") is True
    assert state.get("spin_stroke_gated") is True


def test_desk_setup_look_clears_key_click_gates():
    """Splash / New dialog must not soft-gate keys that confirm the dialog."""
    from autonomous.services.agent.steers import (
        note_desk_setup_after_look,
        _note_key_spin,
    )

    state = {
        "desk_gui_active": True,
        "spin_key_gated": True,
        "spin_key_count": 6,
        "spin_click_gated": True,
        "spin_click_count": 6,
        "spin_stroke_gated": True,
        "approach_sent": {},
    }
    steer = note_desk_setup_after_look(
        state,
        "vm_look",
        "GIMP splash screen is visible; no image document is open yet.",
    )
    assert steer and "not ready to draw" in steer
    assert state.get("desk_setup_open") is True
    assert state.get("spin_key_gated") is False
    assert state.get("spin_click_gated") is False
    assert "spin_stroke_gated" not in state
    # Further keys do not re-arm the flood gate while setup is open.
    assert _note_key_spin(state, state["approach_sent"]) is None
    assert state.get("spin_key_count") == 0

    # Modal New dialog likewise.
    state2 = {
        "desk_gui_active": True,
        "spin_key_gated": True,
        "approach_sent": {},
    }
    steer2 = note_desk_setup_after_look(
        state2,
        "vm_look",
        'A modal dialog titled "Create a New Image" is open; OK button visible.',
    )
    assert steer2 and ("dialog" in steer2.lower() or "Ctrl+N" in steer2)
    assert state2.get("desk_setup_open") is True
    assert state2.get("spin_key_gated") is False

    # Canvas ready clears the latch.
    state3 = {
        "desk_gui_active": True,
        "desk_setup_open": True,
        "approach_sent": {"spin:desk_setup": 1},
    }
    assert (
        note_desk_setup_after_look(
            state3,
            "vm_look",
            "Untitled image 800x600 canvas is open with a white background.",
        )
        is None
    )
    assert "desk_setup_open" not in state3


def test_desk_colour_dialog_triage():
    """FG picker → set+OK; filter dialogs → Cancel then swatches."""
    from autonomous.services.agent.steers import note_desk_setup_after_look

    picker = {
        "desk_gui_active": True,
        "approach_sent": {},
    }
    steer = note_desk_setup_after_look(
        picker,
        "vm_look",
        'A "Change Foreground Color" dialog is open with RGB sliders.',
    )
    assert steer and "colour dialog" in steer.lower()
    assert "do not Escape" in steer
    assert picker["approach_sent"].get("spin:desk_colour_picker") == 1

    filt = {
        "desk_gui_active": True,
        "approach_sent": {},
    }
    steer_f = note_desk_setup_after_look(
        filt,
        "vm_look",
        "A Color Balance dialog is open over the canvas.",
    )
    assert steer_f and "filter dialog" in steer_f.lower()
    assert "Cancel" in steer_f
    assert "FG/BG" in steer_f
    assert filt["approach_sent"].get("spin:desk_colour_filter") == 1

    # Generic clipboard dialog still dismisses.
    other = {
        "desk_gui_active": True,
        "approach_sent": {},
    }
    steer_o = note_desk_setup_after_look(
        other,
        "vm_look",
        "A modal dialog is open asking about the clipboard.",
    )
    assert steer_o and "Dismiss" in steer_o


def test_desk_script_console_steer():
    """Script-Fu / Python-Fu console → Escape then pointer draw."""
    from autonomous.services.agent.steers import note_desk_setup_after_look

    state = {
        "desk_gui_active": True,
        "approach_sent": {},
    }
    steer = note_desk_setup_after_look(
        state,
        "vm_look",
        "The Script-Fu Console window is open with a text entry field focused.",
    )
    assert steer and "Script-Fu" in steer
    assert "Escape" in steer
    assert "Free Select" in steer
    assert state.get("spin_stroke_gated") is True
    assert state["approach_sent"].get("spin:desk_script_console") == 1


def test_open_path_is_shape_mismatch_and_steers_fill_stroke():
    """Open/incomplete path vs shape goal → gate + Fill/Stroke Path steer."""
    from autonomous.services.agent.steers import (
        goal_look_mismatch,
        note_empty_surface_after_stroke,
    )

    look = (
        "GIMP Paths tool is active. The path is open, not a closed triangle. "
        "Paths panel shows Selection from Path, Fill Path, and Stroke Path. "
        "Foreground swatch is black."
    )
    assert goal_look_mismatch(
        "draw a white triangle with a red border", look
    ) == (True, "shape")
    # "no closed triangle" also mismatches.
    assert goal_look_mismatch(
        "white triangle red border",
        "There is no closed triangle path on the canvas.",
    )[0] is True

    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
        "approach_sent": {},
    }
    steer = note_empty_surface_after_stroke(
        state,
        "vm_look",
        look,
        user_goal="draw a white triangle with a red border",
    )
    assert steer and "Fill Path" in steer
    assert state.get("spin_stroke_gated") is True
    assert state.get("desk_surface_incomplete") is True


def test_closed_path_ready_steers_fill_stroke_not_more_drags():
    """Closed triangle path without colours → Fill/Stroke Path, not drag."""
    from autonomous.services.agent.steers import note_empty_surface_after_stroke

    look = (
        "Yes, there is a closed triangle path with three nodes on the canvas. "
        "Fill Path and Stroke Path buttons are visible in the Paths tool options. "
        "The canvas interior still looks blank white; foreground is black."
    )
    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
        "approach_sent": {},
    }
    steer = note_empty_surface_after_stroke(
        state,
        "vm_look",
        look,
        user_goal="draw a white triangle with a red border",
    )
    assert steer and "closed" in steer.lower()
    assert "Fill Path" in steer
    assert "Do NOT drag" in steer
    assert state.get("spin_stroke_gated") is True


def test_paintbrush_wrong_tool_for_filled_shape_goal():
    """Paintbrush + blank vs filled-shape goal → Free Select/fill steer."""
    from autonomous.services.agent.steers import note_empty_surface_after_stroke

    look = (
        "GIMP shows a blank white canvas. The Paintbrush tool is active. "
        "Tool Options heading: Paintbrush. Foreground is black."
    )
    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
        "approach_sent": {},
    }
    steer = note_empty_surface_after_stroke(
        state,
        "vm_look",
        look,
        user_goal="draw a white triangle with a red border",
    )
    assert steer and "Free Select" in steer
    assert "paintbrush" in steer.lower()
    assert "do not stop to ask" in steer.lower()


def test_selection_outline_is_not_empty_surface():
    """White canvas + marching ants / selection = WIP, not blank-gate."""
    from autonomous.services.agent.steers import (
        goal_look_mismatch,
        note_empty_surface_after_stroke,
    )

    look = (
        "GIMP shows a blank white canvas with a triangular selection outline "
        "(marching ants) on the left side. Free Select tool is active."
    )
    assert goal_look_mismatch(
        "draw a white triangle with a red border", look
    )[0] is False

    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
    }
    assert (
        note_empty_surface_after_stroke(
            state,
            "vm_look",
            look,
            user_goal="draw a white triangle with a red border",
        )
        is None
    )
    assert "desk_surface_incomplete" not in state
    assert "spin_stroke_gated" not in state

    # Truly empty (no selection) still gates.
    state = {
        "desk_gui_active": True,
        "spin_progress_drag": True,
    }
    steer = note_empty_surface_after_stroke(
        state,
        "vm_look",
        "the canvas is completely blank and empty with nothing drawn",
        user_goal="draw a white triangle with a red border",
    )
    assert steer and "empty" in steer.lower()
    assert state.get("spin_stroke_gated") is True
