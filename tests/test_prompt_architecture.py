"""Prompt architecture: system short / tools short / steers dynamic.

The frozen ``--append-system-prompt`` holds global rules only. A rule about
one capability is on that tool's description in ``pi_extensions/*.ts``.
Guidance that depends on the situation is a runtime steer.
"""

from __future__ import annotations

import re
from pathlib import Path

from autonomous.services import agent as agent_svc
from autonomous.services import bots as bots_svc
from autonomous.services import pi_rpc

EXT = Path(pi_rpc.__file__).resolve().parent.parent / "pi_extensions"


def ext(name: str) -> str:
    return (EXT / name).read_text(encoding="utf-8")


def flat(text: str) -> str:
    """Join the ``"…" +`` pieces of a description so a phrase can span lines."""
    return re.sub(r'"\s*\+?\s*\n\s*\+?\s*"', "", text)


# -- system: short, global, frozen ------------------------------------------


def test_append_stays_inside_the_static_budget(home):
    bots_svc.create_bot("lean", home=home)
    plain = pi_rpc.build_append_system_prompt("lean", home=home)
    manager = pi_rpc.build_append_system_prompt("lean", home=home, is_manager=True)
    assert pi_rpc._MANAGER_SYSTEM_HINT not in plain
    assert pi_rpc._MANAGER_SYSTEM_HINT in manager
    assert len(plain) < len(manager)
    # Budget is core + manager + timezone only — core memory rides on top.
    tz = pi_rpc._timezone_system_hint(home)
    static = "\n\n".join(
        [pi_rpc._CORE_SYSTEM_HINT, pi_rpc._MANAGER_SYSTEM_HINT, tz]
    )
    assert len(static) <= pi_rpc.APPEND_STATIC_BUDGET
    assert manager.startswith(static)


def test_append_is_frozen_text_with_no_clock(home):
    bots_svc.create_bot("still", home=home)
    first = pi_rpc.build_append_system_prompt("still", home=home)
    assert first == pi_rpc.build_append_system_prompt("still", home=home)
    assert first.startswith(pi_rpc._CORE_SYSTEM_HINT)
    # A timezone name, never a time of day or a UTC offset.
    assert "User timezone" in first
    assert not re.search(r"\b\d{1,2}:\d{2}\b", first)
    assert not re.search(r"UTC[+-]\d", first)


def test_core_keeps_the_global_rules():
    core = pi_rpc._CORE_SYSTEM_HINT
    assert "Act with tools" in core
    assert "GUI work" in core or "desktop and browser" in core
    assert "ONE private VM per bot" in core
    assert "no shell on the Autonomous host" in core
    assert "vm_terminal_exec" in core
    assert "~/files" in core and "private to this bot" in core
    assert "Never use the old name ~/shared" in core
    assert "never invent" in core
    assert "NEVER reveal vault secrets" in core
    assert "report_user_secret" in core
    assert "long-lived token" in core
    assert "temporary authentication codes" in core
    assert "same response" in core
    assert "batch_sequential" in core
    assert "fails twice" in core
    assert "user's language" in core
    assert "memory_*" in core and "notebook_*" in core


def test_core_does_not_carry_tool_procedures():
    core = pi_rpc._CORE_SYSTEM_HINT
    for wall in (
        "Name Box",
        "browser_snapshot",
        "browser_navigate",
        "vault_catalog",
        "reCAPTCHA",
        "DISPLAY=:1",
        "sudo",
        "schedule_create",
        "bot_tell",
        "files_share_image",
        "GUARD",
    ):
        assert wall not in core


# -- tools: the rule is on the tool that enforces it ------------------------


def test_extension_strings_are_joined_with_a_plus():
    # Pi's loader does not concatenate adjacent literals: a missing ``+`` is a
    # parse error and every bot answers « pi process ended ».
    for path in sorted(EXT.glob("*.ts")):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r'"[ \t]*\n[ \t]*"', text), path.name


def test_batch_policy_is_on_batch_sequential():
    text = flat(ext("batch.ts"))
    assert "run one after another" in text
    assert "starts at the same time" in text
    assert "does not let a later call read an earlier result" in text
    assert "does NOT mean one tool call per model turn" in text
    assert "LARGE batch" in text
    assert "GUARD review" in text
    assert "Never call this alone" in text
    assert any(path.name == "batch.ts" for path in pi_rpc._PI_EXTENSIONS)


def test_vault_procedure_is_on_the_vault_tools():
    text = flat(ext("vault.ts"))
    assert "FIRST step whenever a site or service needs credentials" in text
    assert "never invent an account or e-mail" in text
    assert "LOGIN: vault_catalog → request_vault_access" in text
    assert "never invent a password or key" in text
    assert "secret=true is required" in text
    assert "do not ask for them again" in text
    assert "approval on another device" in text
    # Temporary codes are shown, not reported.
    assert "is NOT this case" in text


def test_desktop_policy_is_on_the_vm_tools():
    text = flat(ext("vm.ts"))
    assert "One VM per bot" in text
    assert "passwordless sudo" in text
    assert "DISPLAY=:1 setsid" in text
    assert "maximized_vert,maximized_horz" in text
    assert "not fullscreen/F11" in text
    assert "Always maximize desktop app windows" in text
    assert "small window hurts" in text
    assert "never xdotool" in text
    assert "The server refuses" in text
    assert "ydotool" in text
    assert "xte" in text
    assert "Name Box" in text
    assert "Name Box or keyboard jump BEFORE" in text
    assert "not one ground per cell" in text
    assert "never a shell pointer" in text
    assert "Canvas and drawing" in text
    assert "not the shell" in text
    assert "do not vm_look the grid" in text
    assert "real packaged application" in text
    assert "mini-app that fakes that tool" in text
    assert "another packaged app of the same kind" in text
    assert "Prefer vm_screenshot" in text
    assert "PIL" in text and "pixel loops" in text
    assert "call vm_look (ask colour, shape" in text or "colour/shape" in text
    assert "Toolbar/palette" in text
    assert "menus or keyboard" in text or "menus/keyboard" in text or "vm_key chords" in text
    assert "Ctrl+N" in text and "Alt+F" in text
    assert "already-installed packaged app" in text
    assert "terminal emulator" in text
    assert "hop apps repeatedly" in text or "at most one switch" in text
    # Hop budget wording: after two launches, menus/chords only (no 3rd setsid).
    assert "after two" in text.lower() or "at most two" in text.lower()
    assert "menus/chords only" in text
    for banned in ("B6", "D5", "F9", "paint", "Paint"):
        assert banned not in text
    assert "paste that markdown into your assistant reply" in text
    assert "You never see the pixels" in text
    assert "Never repeat the same action more than twice" in text
    assert "ONLY shell" in text
    files = flat(ext("files.ts"))
    assert "mini-app that fakes a desktop tool" in files


def test_challenge_policy_is_generic_and_on_the_tools():
    """No vendor or widget recipe. The agent chooses the gesture."""
    shell = flat(ext("vm.ts"))
    frames = flat(ext("browser.ts"))
    blob = shell + "\n" + frames
    for banned in (
        "reCAPTCHA",
        "Turnstile",
        "slide-to-verify",
        "SLIDE-TO-VERIFY",
        "SLIDER WIDGET",
    ):
        assert banned not in blob
    assert "on-page challenges" in shell
    assert "never claim it cannot be done after only curl / CLI" in shell
    assert "You choose the gesture" in frames
    assert "access is denied" in frames


def test_browser_policy_is_on_the_browser_tools():
    text = flat(ext("browser.ts"))
    assert "FIRST OPEN ONLY" in text
    assert "code=invented_url" in text
    assert "never run bot-chrome" in text
    assert "BLOCKING OVERLAY" in text
    assert "At most ONCE per site" in text


def test_files_and_schedule_policy_is_on_their_tools():
    files = flat(ext("files.ts"))
    assert "private ~/files" in files
    assert "never invent an image URL" in files
    events = flat(ext("events.ts"))
    assert "Self-relaunch" in events
    assert "do not ask permission" in events
    assert "an echo or a comment in the shell is not a schedule" in events
    approval = flat(ext("approval.ts"))
    assert "Do NOT ask for ordinary work inside your own VM" in approval


# -- steers: sent when the situation calls for them -------------------------


def _fail(state, tool="browser_snapshot", args=None, **kw):
    kw.setdefault("is_error", False)
    kw.setdefault("details", {"error": True})
    return agent_svc._approach_steer_for(state, tool, args or {}, **kw)


def _new_turn(state):
    state["approach_steered_turn"] = False


def test_approach_steer_fires_on_the_second_failure_then_once_more():
    state: dict = {}
    assert _fail(state) is None
    steer = _fail(state)
    assert steer and "failed 2 times in a row" in steer
    assert "less conventional" in steer
    assert "Do not ask permission" in steer
    _new_turn(state)
    assert _fail(state) is None
    last = _fail(state)
    assert last and "ONE inventive attempt" in last
    _new_turn(state)
    assert _fail(state) is None
    assert _fail(state) is None


def test_approach_steer_resets_on_success():
    state: dict = {}
    assert _fail(state) is None
    assert _fail(state, details={"ok": True}) is None
    assert _fail(state) is None
    assert _fail(state) is not None


def test_approach_steer_is_sent_once_per_wave_of_tools():
    state: dict = {}
    sent = [_fail(state) for _ in range(5)]
    assert [bool(s) for s in sent] == [False, True, False, False, False]
    _new_turn(state)
    assert "ONE inventive attempt" in (_fail(state) or "")


def test_shell_exit_code_counts_only_for_the_same_command():
    state: dict = {}

    def run(command, code):
        return agent_svc._approach_steer_for(
            state,
            "vm_terminal_exec",
            {"command": command},
            is_error=False,
            details={"exit_code": code},
        )

    # Different commands that answer "no" are not a method being repeated.
    assert run("command -v gimp", 1) is None
    assert run("apt-get install -y gimp", 100) is None
    assert run("sudo apt-get install -y gimp", 0) is None
    # The same one failing again is.
    assert run("apt-get install -y gimp", 100) is not None


def test_human_decisions_are_not_a_method_to_switch():
    state: dict = {}
    for _ in range(4):
        assert _fail(state, tool="vm_request_desk") is None
        assert _fail(state, tool="request_vault_access") is None
        assert _fail(state, tool="ask_approval") is None


def test_onboarding_memory_propose_loop_steers_and_aborts(monkeypatch):
    monkeypatch.setattr(
        "autonomous.services.agent.steers._first_chat_onboarding_active",
        lambda: True,
    )

    def mem(state, key="preferred_name"):
        return agent_svc._approach_steer_for(
            state,
            "memory_propose",
            {"action": "set", "key": key, "value": "x", "tier": "core"},
            is_error=False,
            details={},
        )

    state: dict = {}
    assert mem(state, "preferred_language") is None
    steer = mem(state, "preferred_name")
    assert steer and "without ask_clarify" in steer
    assert state["onboarding_mem_streak"] == 2
    _new_turn(state)
    assert mem(state, "work_style") is None
    last = mem(state, "notify_preference")
    assert last and "stop the memory_propose loop" in last
    _new_turn(state)
    for key in (
        "preferred_language",
        "preferred_name",
        "work_style",
        "notify_preference",
    ):
        mem(state, key)
    assert agent_svc.onboarding_memory_should_abort(state)

    # ask_clarify resets the invent streak
    agent_svc._approach_steer_for(
        state, "ask_clarify", {"prompt": "Name?"}, is_error=False, details={}
    )
    assert state["onboarding_mem_streak"] == 0
    assert not agent_svc.onboarding_memory_should_abort(state)


def test_onboarding_memory_loop_inactive_outside_setup(monkeypatch):
    monkeypatch.setattr(
        "autonomous.services.agent.steers._first_chat_onboarding_active",
        lambda: False,
    )
    state: dict = {}
    for _ in range(10):
        assert (
            agent_svc._approach_steer_for(
                state,
                "memory_propose",
                {"action": "set", "key": "preferred_name", "value": "x"},
                is_error=False,
                details={},
            )
            is None
        )
    assert not agent_svc.onboarding_memory_should_abort(state)
