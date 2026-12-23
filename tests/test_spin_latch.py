"""tool_execution_end updates the spin ceiling and the in-process loop honours it."""

from __future__ import annotations

import threading

from autonomous.services import bots as bots_svc
from autonomous.services.agent.context import RunContext
from autonomous.services.agent.events.session import RunSession
from autonomous.services.agent.spin_latch import (
    _CHAT_SHOT_POST_SOFT_AT,
    apply_spin_latch_for_prompt,
    bump_chat_shot_post_tools,
    clear_chat_shot_pending,
    clear_spin_latch,
    note_chat_shot_pending,
    note_click_gate,
    note_hop_gate,
    note_key_gate,
    note_shell_gate,
    refuse_latched_chat_shot,
    refuse_latched_click,
    refuse_latched_hop,
    refuse_latched_key,
    refuse_latched_shell,
    refuse_latched_tool,
    refuse_latched_vision,
    remember_spin_latch,
)
from autonomous.services.agent.steers import _SPIN_ABORT_AT
from autonomous.services.agent_runtime.llm import Completion
from autonomous.services.agent_runtime.loop import AgentRuntime
from autonomous.services.pi_rpc import MANAGER


class _Endpoint:
    model_ref = "local/demo"
    provider = "local"
    model_id = "demo"
    base_url = "http://127.0.0.1:9/v1"
    api_key = ""
    context_window = 32000
    max_tokens = 128

    @property
    def chat_url(self) -> str:
        return self.base_url + "/chat/completions"


def _ctx(home, name: str) -> RunContext:
    bots_svc.create_bot(name, home=home)
    return RunContext.build(
        bot=name,
        home=home,
        model="local/demo",
        session_id=f"sess-{name}",
        settled=threading.Event(),
        action_count=0,
        action_limit=1000,
        review_every=0,
    )


def _look_end(i: int, *, is_error: bool = False) -> dict:
    details = {"error": True} if is_error else {"ok": True}
    return {
        "type": "tool_execution_end",
        "toolCallId": f"c{i}",
        "toolName": "vm_look",
        "args": {},
        "isError": is_error,
        "result": {
            "content": [{"type": "text", "text": "dialog"}],
            "details": details,
        },
        "durationMs": 5,
    }


def test_tool_execution_start_and_settle_do_not_crash(home):
    clear_spin_latch("spinphase")
    session = RunSession(_ctx(home, "spinphase"))
    session.on_tool_execution_start(
        {
            "type": "tool_execution_start",
            "toolCallId": "c0",
            "toolName": "vm_look",
            "args": {},
        }
    )
    assert session.ctx["action_count"] == 1
    session.on_agent_settled({"type": "agent_settled", "aborted": True})
    assert session.ctx["settled"].is_set()
    assert session.ctx["aborted"] is True


def test_tool_end_counts_looks_and_aborts_at_ceiling(home, monkeypatch):
    clear_spin_latch("spincount")
    session = RunSession(_ctx(home, "spincount"))
    aborts: list[str] = []
    monkeypatch.setattr(
        "autonomous.services.agent.events.session.MANAGER.abort",
        lambda bot: aborts.append(bot),
    )
    for i in range(_SPIN_ABORT_AT - 1):
        session.on_tool_execution_end(_look_end(i))
    assert aborts == []
    assert int(session.ctx.get("spin_look_total") or 0) == _SPIN_ABORT_AT - 1
    session.on_tool_execution_end(_look_end(_SPIN_ABORT_AT))
    assert aborts == ["spincount"]
    assert session.ctx.get("spin_aborted") is True
    assert int(session.ctx.get("spin_look_total") or 0) >= _SPIN_ABORT_AT

    follow: dict = {}
    apply_spin_latch_for_prompt(
        "spincount",
        "HOST — the previous run was stopped after too much screen work.",
        follow,
    )
    assert int(follow.get("spin_look_total") or 0) >= _SPIN_ABORT_AT
    assert follow.get("spin_aborted") is True

    fresh: dict = {}
    apply_spin_latch_for_prompt("spincount", "Open a spreadsheet", fresh)
    assert "spin_look_total" not in fresh
    revived: dict = {}
    apply_spin_latch_for_prompt("spincount", "HOST — again", revived)
    assert "spin_look_total" not in revived


def test_failed_look_steer_stays_on_gui_tools(home, monkeypatch):
    clear_spin_latch("spinfail")
    session = RunSession(_ctx(home, "spinfail"))
    sent: list[str] = []
    monkeypatch.setattr(
        "autonomous.services.agent.events.session._async_steer",
        lambda _bot, message: sent.append(message),
    )
    session.on_tool_execution_end(_look_end(1, is_error=True))
    session.on_tool_execution_end(_look_end(2, is_error=True))
    assert sent
    text = sent[-1]
    assert "less conventional" not in text
    assert "keyboard" not in text.lower()
    assert "vm_click" in text
    assert "vm_type" in text


def test_latched_vision_is_refused_before_execute(home, monkeypatch):
    bot = "spinblock"
    clear_spin_latch(bot)
    bots_svc.create_bot(bot, home=home)
    remember_spin_latch(bot, {"spin_aborted": True, "spin_look_total": 40})
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    executed = {"n": 0}

    def execute(self, name, args):
        executed["n"] += 1
        return {"content": [{"type": "text", "text": "ran"}], "details": {"ok": True}}

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.tools.ToolRunner.execute",
        execute,
    )
    seen: list[list] = []

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, tools
        seen.append(messages)
        last = messages[-1] if messages else {}
        if "GOAL CHECK" in str((last or {}).get("content") or ""):
            return Completion(text="YES", stop_reason="stop", model="demo")
        if len(seen) == 1:
            return Completion(
                text="",
                tool_calls=[
                    {"id": "c1", "name": "vm_look", "arguments": {}}
                ],
                stop_reason="toolUse",
                model="demo",
            )
        return Completion(text="done", stop_reason="stop", model="demo")

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    settled = threading.Event()

    def emit(record: dict) -> None:
        if record.get("type") == "agent_settled":
            settled.set()

    runtime = AgentRuntime(
        bot, session_id="sess-block", model="local/demo", home=home, emit=emit
    )
    assert runtime.handle("prompt", {"message": "continue"})["success"] is True
    assert settled.wait(8)
    assert executed["n"] == 0
    blob = " ".join(str(m) for m in seen)
    assert "screen-reading ceiling" in blob
    text, stop = refuse_latched_vision(bot, "vm_click")
    assert text is None and stop is False
    clear_spin_latch(bot)


def test_latched_key_and_hop_are_refused(home):
    bot = "spinkeyhop"
    clear_spin_latch(bot)
    note_key_gate(bot, True)
    text, stop = refuse_latched_key(bot, "vm_key")
    assert text and "vm_key: paused until real progress" in text and stop is False
    assert refuse_latched_key(bot, "vm_click") == (None, False)
    note_key_gate(bot, False)
    assert refuse_latched_key(bot, "vm_key") == (None, False)

    note_click_gate(bot, True)
    text, stop = refuse_latched_click(bot, "vm_click")
    assert text and "vm_click: paused until real progress" in text and stop is False
    note_click_gate(bot, False)
    assert refuse_latched_click(bot, "vm_click") == (None, False)

    note_shell_gate(bot, True)
    text, stop = refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "xdotool click 1"}
    )
    assert text and "paused until real progress" in text and "pointer-injection" in text
    assert ": paused until real progress" in text
    assert stop is False
    # Ordinary shells stay allowed under the pointer soft-gate (desk or not).
    assert refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "echo hi"}
    ) == (None, False)
    note_shell_gate(bot, True, desk_gui_active=True)
    assert refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "grep -n Color /usr/lib/app.py"}
    ) == (None, False)
    assert refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "which gimp"}
    ) == (None, False)
    assert refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "apt search paint"}
    ) == (None, False)
    text, stop = refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "xdotool mousemove 1 1"}
    )
    assert text and "pointer-injection" in text and stop is False
    assert refuse_latched_shell(
        bot, "vm_terminal_exec", {"command": "wmctrl -a MyPaint"}
    ) == (None, False)
    note_shell_gate(bot, False, desk_gui_active=False)

    note_hop_gate(bot, True, launches=2)
    text, stop = refuse_latched_hop(
        bot, "vm_terminal_exec", {"command": "DISPLAY=:1 setsid gimp &"}
    )
    assert text and "setsid" in text.lower() and stop is False
    # Focus and non-setsid shells stay allowed.
    assert refuse_latched_hop(
        bot, "vm_terminal_exec", {"command": "wmctrl -a GIMP"}
    ) == (None, False)
    assert refuse_latched_hop(
        bot, "vm_terminal_exec", {"command": "echo hi"}
    ) == (None, False)
    # Combined helper covers key / click / shell / hop gates.
    note_key_gate(bot, True)
    key_text, _ = refuse_latched_tool(bot, "vm_key", {})
    assert key_text and "vm_key: paused until real progress" in key_text
    clear_spin_latch(bot)


def test_vision_gate_refusal_omits_hop_after_two_launches(home):
    from autonomous.services.agent.spin_latch import (
        note_hop_gate,
        refuse_latched_vision,
        remember_spin_latch,
    )

    bot = "spinvisionhop"
    clear_spin_latch(bot)
    remember_spin_latch(bot, {"spin_vision_gated": True, "gui_launch_count": 0})
    text, stop = refuse_latched_vision(bot, "vm_look")
    assert text and "paused until real progress" in text and stop is False
    assert "switch once" in text.lower() or "packaged app" in text.lower()

    clear_spin_latch(bot)
    remember_spin_latch(
        bot, {"spin_vision_gated": True, "gui_launch_count": 2, "spin_hop_gated": True}
    )
    note_hop_gate(bot, True, launches=2)
    text, stop = refuse_latched_vision(bot, "vm_look")
    assert text and "paused until real progress" in text and stop is False
    low = text.lower()
    assert "switch once" not in low
    assert "another packaged" not in low
    clear_spin_latch(bot)


def test_undelivered_chat_shot_soft_gates_stack_and_thrash(home):
    bot = "spinchatshot"
    clear_spin_latch(bot)
    note_chat_shot_pending(bot, True)
    # Second chat screenshot refused until paste.
    text, stop = refuse_latched_chat_shot(bot, "vm_screenshot", {})
    assert text and "never pasted" in text and stop is False
    # Silent shot still allowed.
    assert refuse_latched_chat_shot(
        bot, "vm_screenshot", {"show_in_chat": False}
    ) == (None, False)
    # One verifying look allowed, then refused.
    assert refuse_latched_chat_shot(bot, "vm_look", {}) == (None, False)
    text, stop = refuse_latched_chat_shot(bot, "vm_look", {})
    assert text and ("paste" in text.lower() or "waiting" in text) and stop is False
    # Pointer tools stay allowed for a corrective stroke (paste still owed).
    for _ in range(_CHAT_SHOT_POST_SOFT_AT):
        bump_chat_shot_post_tools(bot, "vm_drag")
    assert refuse_latched_chat_shot(bot, "vm_drag", {}) == (None, False)
    assert refuse_latched_chat_shot(bot, "vm_key", {}) == (None, False)
    # Combined helper hits chat-shot before other gates (stacked shots).
    text, _ = refuse_latched_tool(bot, "vm_screenshot", {})
    assert text and "never pasted" in text
    clear_chat_shot_pending(bot)
    assert refuse_latched_chat_shot(bot, "vm_screenshot", {}) == (None, False)
    clear_spin_latch(bot)


def test_chat_shot_verify_needed_blocks_stacked_chat_shots(home):
    from autonomous.services.agent.spin_latch import note_chat_shot_verify_needed

    bot = "spinchatverify"
    clear_spin_latch(bot)
    note_chat_shot_verify_needed(bot, True)
    text, stop = refuse_latched_chat_shot(bot, "vm_screenshot", {})
    assert text and "never pasted" in text and stop is False
    # Looks still allowed while only verify-needed (fix path).
    assert refuse_latched_chat_shot(bot, "vm_look", {}) == (None, False)
    assert refuse_latched_chat_shot(bot, "vm_drag", {}) == (None, False)
    note_chat_shot_verify_needed(bot, False)
    assert refuse_latched_chat_shot(bot, "vm_screenshot", {}) == (None, False)
    clear_spin_latch(bot)


def test_vision_gate_yields_while_desk_incomplete(home):
    from autonomous.services.agent.spin_latch import (
        note_vision_gate,
        refuse_latched_vision,
        remember_spin_latch,
    )

    bot = "spinvisincomplete"
    clear_spin_latch(bot)
    note_vision_gate(bot, True)
    text, stop = refuse_latched_vision(bot, "vm_look")
    assert text and "paused until real progress" in text and stop is False
    remember_spin_latch(
        bot,
        {
            "spin_vision_gated": True,
            "desk_surface_incomplete": True,
        },
    )
    assert refuse_latched_vision(bot, "vm_look") == (None, False)
    clear_spin_latch(bot)


def test_desk_setup_open_yields_key_and_click_gates(home):
    from autonomous.services.agent.spin_latch import (
        note_click_gate,
        note_key_gate,
        refuse_latched_click,
        refuse_latched_key,
        remember_spin_latch,
    )

    bot = "spinsetup"
    clear_spin_latch(bot)
    note_key_gate(bot, True)
    note_click_gate(bot, True)
    text, stop = refuse_latched_key(bot, "vm_key")
    assert text and "paused until real progress" in text and stop is False
    assert refuse_latched_click(bot, "vm_click")[0]
    remember_spin_latch(
        bot,
        {
            "spin_key_gated": True,
            "spin_click_gated": True,
            "desk_setup_open": True,
        },
    )
    assert refuse_latched_key(bot, "vm_key") == (None, False)
    assert refuse_latched_click(bot, "vm_click") == (None, False)
    clear_spin_latch(bot)


def test_stroke_gate_blocks_drag_until_cleared(home):
    from autonomous.services.agent.spin_latch import (
        note_stroke_gate,
        refuse_latched_stroke,
    )

    bot = "spinstroke"
    clear_spin_latch(bot)
    note_stroke_gate(bot, True)
    text, stop = refuse_latched_stroke(bot, "vm_drag")
    assert text and "vm_drag: paused until real progress" in text and stop is False
    assert refuse_latched_stroke(bot, "vm_click") == (None, False)
    note_stroke_gate(bot, False)
    assert refuse_latched_stroke(bot, "vm_drag") == (None, False)
    clear_spin_latch(bot)


def test_click_verify_gate_blocks_drag_until_look(home):
    from autonomous.services.agent.spin_latch import (
        note_click_verify_gate,
        refuse_latched_stroke,
    )

    bot = "spinclickverify"
    clear_spin_latch(bot)
    note_click_verify_gate(bot, True)
    text, stop = refuse_latched_stroke(bot, "vm_drag")
    assert text and "vm_look confirming" in text and stop is False
    assert refuse_latched_stroke(bot, "vm_click") == (None, False)
    note_click_verify_gate(bot, False)
    assert refuse_latched_stroke(bot, "vm_drag") == (None, False)
    clear_spin_latch(bot)


def test_stroke_gate_yields_while_chat_shot_pending(home):
    from autonomous.services.agent.spin_latch import (
        note_stroke_gate,
        refuse_latched_stroke,
    )

    bot = "spinstrokepending"
    clear_spin_latch(bot)
    note_stroke_gate(bot, True)
    note_chat_shot_pending(bot, True)
    # Paste owns the window — stroke gate must not refuse drag on top.
    assert refuse_latched_stroke(bot, "vm_drag") == (None, False)
    clear_chat_shot_pending(bot)
    text, stop = refuse_latched_stroke(bot, "vm_drag")
    assert text and "vm_drag: paused until real progress" in text and stop is False
    clear_spin_latch(bot)


def test_chat_shot_pending_survives_host_followup(home):
    bot = "spinchatfollow"
    clear_spin_latch(bot)
    remember_spin_latch(
        bot,
        {
            "chat_shot_pending": True,
            "chat_shot_verify_used": True,
            "chat_shot_post_tools": 3,
        },
    )
    follow: dict = {}
    apply_spin_latch_for_prompt(bot, "GUARD:CONTINUE", follow)
    assert follow.get("chat_shot_pending") is True
    assert follow.get("chat_shot_verify_used") is True
    assert follow.get("chat_shot_post_tools") == 3
    fresh: dict = {}
    apply_spin_latch_for_prompt(bot, "Draw a blue circle", fresh)
    assert "chat_shot_pending" not in fresh
    clear_spin_latch(bot)


def test_chat_shot_deliver_kick_is_once_per_task(home):
    from autonomous.services.agent.spin_latch import (
        chat_shot_deliver_already_kicked,
        note_chat_shot_deliver_kicked,
    )

    bot = "spinchatkick"
    clear_spin_latch(bot)
    assert chat_shot_deliver_already_kicked(bot) is False
    note_chat_shot_deliver_kicked(bot)
    assert chat_shot_deliver_already_kicked(bot) is True
    # New user task clears the latch slot.
    apply_spin_latch_for_prompt(bot, "Draw a blue circle", {})
    assert chat_shot_deliver_already_kicked(bot) is False
    clear_spin_latch(bot)


def test_hop_gate_survives_guard_resume(home):
    bot = "spinhopguard"
    clear_spin_latch(bot)
    remember_spin_latch(
        bot, {"gui_launch_count": 2, "spin_hop_gated": True, "spin_key_gated": True}
    )
    follow: dict = {}
    apply_spin_latch_for_prompt(bot, "GUARD:CONTINUE", follow)
    assert follow.get("spin_hop_gated") is True
    assert follow.get("gui_launch_count") == 2
    assert follow.get("spin_key_gated") is True
    text, _ = refuse_latched_hop(
        bot, "vm_terminal_exec", {"command": "setsid drawing &"}
    )
    assert text and "hopped" in text.lower()
    fresh: dict = {}
    apply_spin_latch_for_prompt(bot, "Draw a blue circle", fresh)
    assert "spin_hop_gated" not in fresh
    clear_spin_latch(bot)


def test_runtime_aborts_when_look_ceiling_is_hit(home, monkeypatch):
    bot = "spinrun"
    clear_spin_latch(bot)
    ctx = _ctx(home, bot)
    session = RunSession(ctx)
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    monkeypatch.setattr(
        "autonomous.services.agent.events.session._async_steer",
        lambda b, message: MANAGER.steer(b, message),
    )

    def execute(self, name, args):
        return {
            "content": [{"type": "text", "text": "a dialog"}],
            "details": {"ok": True},
        }

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.tools.ToolRunner.execute",
        execute,
    )
    calls = {"n": 0}
    payloads: list[str] = []

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, tools
        calls["n"] += 1
        payloads.append(str(messages))
        if calls["n"] > _SPIN_ABORT_AT + 5:
            return Completion(text="stop", stop_reason="stop", model="demo")
        return Completion(
            text="",
            tool_calls=[
                {
                    "id": f"c{calls['n']}",
                    "name": "vm_look",
                    "arguments": {},
                }
            ],
            stop_reason="toolUse",
            model="demo",
        )

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    try:
        rpc = MANAGER.ensure(
            bot,
            session_id="sess-spinrun",
            model="local/demo",
            home=home,
            on_event=session.on_event,
        )
        assert rpc.prompt("fill the sheet")["success"] is True
        assert ctx["settled"].wait(20), calls["n"]
        assert calls["n"] <= _SPIN_ABORT_AT + 1
        assert calls["n"] >= _SPIN_ABORT_AT
        assert ctx.get("spin_aborted") is True
        assert int(ctx.get("spin_look_total") or 0) >= _SPIN_ABORT_AT
        assert any("APPROACH" in blob for blob in payloads)
    finally:
        MANAGER.stop(bot)
        clear_spin_latch(bot)


def test_shot_needs_look_blocks_chat_screenshot_until_look(home):
    from autonomous.services.agent.spin_latch import (
        note_shot_needs_look,
        refuse_latched_chat_shot,
    )

    bot = "spinshotlook"
    clear_spin_latch(bot)
    note_shot_needs_look(bot, True)
    text, stop = refuse_latched_chat_shot(bot, "vm_screenshot", {})
    assert text and "vm_look" in text and stop is False
    # Silent shot still allowed.
    assert refuse_latched_chat_shot(
        bot, "vm_screenshot", {"show_in_chat": False}
    ) == (None, False)
    assert refuse_latched_chat_shot(bot, "vm_look", {}) == (None, False)
    note_shot_needs_look(bot, False)
    assert refuse_latched_chat_shot(bot, "vm_screenshot", {}) == (None, False)
    clear_spin_latch(bot)


def test_stroke_gate_yields_key_click_escape():
    """Menus/keyboard stay usable while vm_drag is stroke-gated."""
    from autonomous.services.agent.spin_latch import (
        clear_spin_latch,
        note_click_gate,
        note_key_gate,
        note_stroke_gate,
        refuse_latched_click,
        refuse_latched_key,
        refuse_latched_stroke,
    )

    bot = "latch-escape"
    clear_spin_latch(bot)
    note_key_gate(bot, True)
    note_click_gate(bot, True)
    note_stroke_gate(bot, True)
    # Drag still blocked…
    text, stop = refuse_latched_stroke(bot, "vm_drag")
    assert text and "vm_drag" in text and stop is False
    # …but key/click escape hatch must work.
    assert refuse_latched_key(bot, "vm_key") == (None, False)
    assert refuse_latched_click(bot, "vm_click") == (None, False)
    clear_spin_latch(bot)
    note_key_gate(bot, True)
    note_click_gate(bot, True)
    # Without stroke gate, key/click still soft-gate.
    assert refuse_latched_key(bot, "vm_key")[0]
    assert refuse_latched_click(bot, "vm_click")[0]
    clear_spin_latch(bot)
