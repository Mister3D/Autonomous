"""In-process agent runtime: no Pi process, tool catalogue, one scripted turn."""

from __future__ import annotations

import threading

from autonomous.services import bots as bots_svc
from autonomous.services.agent_runtime.catalog import load_catalogue
from autonomous.services.agent_runtime.llm import Completion
from autonomous.services.agent_runtime.goal_check import (
    GOAL_CHECK_MARK,
    parse_goal_verdict,
)
from autonomous.services.agent_runtime.loop import AgentRuntime, merge_steers
from autonomous.services.agent_runtime.tools import ToolRunner, known_tool_names
from autonomous.services.agent_runtime.vision import (
    TOOL_RESULT_OMIT,
    cap_tool_results,
)
from autonomous.services.agent_runtime.web_search import search_web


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


def test_catalogue_covers_registered_executors():
    names = set(load_catalogue())
    assert "vm_terminal_exec" in names
    assert "batch_sequential" in names
    assert "vault_type" in names
    assert "browser_frames_snapshot" in names
    assert "web_search" in known_tool_names()
    missing = sorted(
        name
        for name in known_tool_names()
        if not hasattr(ToolRunner, f"tool_{name}")
    )
    assert missing == []
    # Descriptions the prompt-architecture tests lock must survive the parser.
    assert "run one after another" in load_catalogue()["batch_sequential"]["description"]
    assert "FIRST OPEN ONLY" in load_catalogue()["browser_navigate"]["description"]
    # VM guidance is parsed from pi_extensions/vm.ts — no second copy in tools.py.
    catalogue = load_catalogue()
    assert "Name Box or keyboard jump before" in catalogue["vm_look"]["description"]
    assert "colour/shape is required" in catalogue["vm_look"]["description"]
    assert "not one ground per cell" in catalogue["vm_ground"]["description"]
    assert "Toolbar/palette" in catalogue["vm_ground"]["description"]
    assert "shell pointer" in catalogue["vm_drag"]["description"].lower()
    assert "not the shell" in catalogue["vm_terminal_exec"]["description"]
    assert "already-installed packaged app" in catalogue["vm_terminal_exec"]["description"]


def test_catalogue_reloads_when_extension_mtime_changes(tmp_path, monkeypatch):
    from autonomous.services.agent_runtime import catalog as cat

    ext = tmp_path / "pi_extensions"
    ext.mkdir()
    tool = ext / "demo.ts"
    tool.write_text(
        'pi.registerTool({\n'
        '  name: "demo_tool",\n'
        '  label: "Demo",\n'
        '  description: "first version of the demo tool",\n'
        "  parameters: Type.Object({}),\n"
        "});\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cat, "_EXT_DIR", ext)
    cat._load_catalogue_cached.cache_clear()
    assert cat.load_catalogue()["demo_tool"]["description"] == "first version of the demo tool"
    tool.write_text(
        'pi.registerTool({\n'
        '  name: "demo_tool",\n'
        '  label: "Demo",\n'
        '  description: "second version after edit",\n'
        "  parameters: Type.Object({}),\n"
        "});\n",
        encoding="utf-8",
    )
    assert cat.load_catalogue()["demo_tool"]["description"] == "second version after edit"


def test_web_search_without_ddgs_does_not_invent_hits(monkeypatch):
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.web_search._ddgs_class",
        lambda: None,
    )
    found = search_web("autonomous bot hub")
    assert found["ok"] is False
    assert "ddgs" in found["error"]


def test_turn_streams_tools_and_settles_without_pi(home, monkeypatch):
    bots_svc.create_bot("ada", home=home)
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    calls = {"n": 0}

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, tools
        calls["n"] += 1
        on_text = kwargs.get("on_text")
        last = messages[-1] if messages else {}
        if GOAL_CHECK_MARK in str(last.get("content") or ""):
            return Completion(
                text="YES",
                stop_reason="stop",
                prompt_tokens=2,
                completion_tokens=1,
                model="demo",
            )
        if calls["n"] == 1:
            if on_text:
                on_text("Bonjour")
            return Completion(
                text="Bonjour",
                tool_calls=[
                    {
                        "id": "c1",
                        "name": "files_list",
                        "arguments": {"path": "."},
                    }
                ],
                stop_reason="toolUse",
                prompt_tokens=3,
                completion_tokens=2,
                model="demo",
            )
        if on_text:
            on_text("Fini")
        return Completion(
            text="Fini",
            stop_reason="stop",
            prompt_tokens=5,
            completion_tokens=1,
            model="demo",
        )

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    events: list[dict] = []
    settled = threading.Event()

    def emit(record: dict) -> None:
        events.append(record)
        if record.get("type") == "agent_settled":
            settled.set()

    runtime = AgentRuntime(
        "ada", session_id="sess-ada", model="local/demo", home=home, emit=emit
    )
    assert runtime.handle("get_state", {})["success"] is True
    ack = runtime.handle("prompt", {"message": "liste les fichiers"})
    assert ack["success"] is True
    assert settled.wait(8), [e.get("type") for e in events]
    kinds = [e.get("type") for e in events]
    assert "message_update" in kinds
    assert "tool_execution_start" in kinds
    assert "tool_execution_end" in kinds
    assert kinds[-1] == "agent_settled"
    assert calls["n"] == 3
    blob = " ".join(
        str((e.get("assistantMessageEvent") or {}).get("delta") or "")
        for e in events
    )
    assert "Bonjour" in blob and "Fini" in blob
    assert runtime.busy is False


def test_merge_steers_collapses_to_one_priority_ordered_message():
    look = (
        "APPROACH — screen reading (vm_look/vm_ground) ran 4 times without "
        "finishing the task.\nStop another vm_look or vm_ground."
    )
    hop = (
        "APPROACH — you already launched more than one desktop app for this task.\n"
        "Stop hopping. Kill overlapping windows of the same kind."
    )
    chat = (
        "HOST — you just captured a desktop screenshot for the user. Paste that "
        "image markdown into your assistant reply now."
    )
    key = (
        "APPROACH — keyboard chords (vm_key) ran 4 times without a pointer stroke "
        "or typed text.\nStop flooding vm_key."
    )
    merged = merge_steers([look, hop, chat, key, look])
    assert merged is not None
    assert merged.count("APPROACH — screen reading") == 1  # dedupe
    # chat-shot / hop before look / key
    assert merged.index("captured a desktop screenshot") < merged.index("Stop hopping")
    assert merged.index("Stop hopping") < merged.index("screen reading")
    assert merged.index("screen reading") < merged.index("keyboard chords")
    assert merge_steers([]) is None
    assert merge_steers(["  ", ""]) is None
    assert merge_steers([look]) == look


def test_cap_tool_results_omits_older_and_truncates_long():
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(15):
        msgs.append(
            {
                "role": "tool",
                "tool_call_id": f"c{i}",
                "content": f"output-{i} " + ("x" * 100),
            }
        )
    capped = cap_tool_results(msgs, keep=3, max_chars=80)
    tool_bodies = [m["content"] for m in capped if m.get("role") == "tool"]
    assert len(tool_bodies) == 15
    assert tool_bodies[0] == TOOL_RESULT_OMIT
    assert tool_bodies[-4] == TOOL_RESULT_OMIT
    assert tool_bodies[-3].startswith("output-12")
    assert "truncated" in tool_bodies[-1]
    # Session-shaped list content is rewritten the same way.
    listed = cap_tool_results(
        [
            {
                "role": "tool",
                "tool_call_id": "old",
                "content": [{"type": "text", "text": "ancient"}],
            },
            {
                "role": "tool",
                "tool_call_id": "new",
                "content": [{"type": "text", "text": "fresh"}],
            },
        ],
        keep=1,
        max_chars=1000,
    )
    assert listed[0]["content"] == [{"type": "text", "text": TOOL_RESULT_OMIT}]
    assert listed[1]["content"] == [{"type": "text", "text": "fresh"}]


def test_steers_merge_into_one_user_message_before_complete(home, monkeypatch):
    bots_svc.create_bot("steerbot", home=home)
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    seen: list[list[dict]] = []

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, tools, kwargs
        last = messages[-1] if messages else {}
        if GOAL_CHECK_MARK in str(last.get("content") or ""):
            return Completion(
                text="YES",
                stop_reason="stop",
                prompt_tokens=1,
                completion_tokens=1,
                model="demo",
            )
        seen.append(list(messages))
        return Completion(
            text="ok",
            stop_reason="stop",
            prompt_tokens=1,
            completion_tokens=1,
            model="demo",
        )

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    events: list[dict] = []
    settled = threading.Event()

    def emit(record: dict) -> None:
        events.append(record)
        if record.get("type") == "agent_settled":
            settled.set()

    runtime = AgentRuntime(
        "steerbot",
        session_id="sess-steer",
        model="local/demo",
        home=home,
        emit=emit,
    )
    runtime.handle(
        "steer",
        {
            "message": (
                "APPROACH — screen reading (vm_look) ran 4 times without "
                "finishing the task."
            )
        },
    )
    runtime.handle(
        "steer",
        {
            "message": (
                "HOST — you just captured a desktop screenshot for the user. "
                "Paste that image markdown into your assistant reply now."
            )
        },
    )
    runtime.handle("prompt", {"message": "continue"})
    assert settled.wait(8), [e.get("type") for e in events]
    assert seen, "provider was not called"
    users = [m for m in seen[0] if m.get("role") == "user"]
    # prompt + one merged steer (not two separate steers)
    assert len(users) == 2
    assert "captured a desktop screenshot" in str(users[1].get("content") or "")
    assert "screen reading" in str(users[1].get("content") or "")


def test_parse_goal_verdict_yes_no_only():
    assert parse_goal_verdict("YES") is True
    assert parse_goal_verdict("oui") is True
    assert parse_goal_verdict("NO") is False
    assert parse_goal_verdict("Non.") is False
    assert parse_goal_verdict("Answer: NO") is False
    assert parse_goal_verdict("maybe later") is None
    assert parse_goal_verdict("") is None


def test_goal_check_no_continues_the_same_turn(home, monkeypatch):
    bots_svc.create_bot("goalbot", home=home)
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    calls = {"n": 0, "checks": 0}

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, tools, kwargs
        calls["n"] += 1
        last = messages[-1] if messages else {}
        last_text = str(last.get("content") or "")
        if GOAL_CHECK_MARK in last_text:
            calls["checks"] += 1
            verdict = "NO" if calls["checks"] == 1 else "YES"
            return Completion(
                text=verdict,
                stop_reason="stop",
                prompt_tokens=2,
                completion_tokens=1,
                model="demo",
            )
        if "objective is not finished" in last_text:
            return Completion(
                text="Voici la liste complète.",
                stop_reason="stop",
                prompt_tokens=4,
                completion_tokens=3,
                model="demo",
            )
        return Completion(
            text="Je commence.",
            stop_reason="stop",
            prompt_tokens=3,
            completion_tokens=2,
            model="demo",
        )

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    events: list[dict] = []
    settled = threading.Event()

    def emit(record: dict) -> None:
        events.append(record)
        if record.get("type") == "agent_settled":
            settled.set()

    runtime = AgentRuntime(
        "goalbot",
        session_id="sess-goal",
        model="local/demo",
        home=home,
        emit=emit,
    )
    ack = runtime.handle("prompt", {"message": "liste les fichiers"})
    assert ack["success"] is True
    assert settled.wait(8), [e.get("type") for e in events]
    texts = []
    for event in events:
        if event.get("type") != "message_end":
            continue
        content = (event.get("message") or {}).get("content") or []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
    assert "Je commence." in texts
    assert "Voici la liste complète." in texts
    assert "YES" not in texts and "NO" not in texts
    assert calls["checks"] == 2
    assert runtime.busy is False


def test_provider_tool_messages_always_carry_a_name(home):
    bots_svc.create_bot("toolname", home=home)
    runtime = AgentRuntime(
        "toolname",
        session_id="sess-toolname",
        model="local/demo",
        home=home,
        emit=lambda _record: None,
    )
    runtime.store.append(
        {
            "role": "user",
            "content": "[compacted context]\nContinue.",
        }
    )
    runtime.store.append(
        {"role": "assistant", "content": "Understood. I will continue from the checkpoint."}
    )
    runtime.store.append(
        {
            "role": "tool",
            "tool_call_id": "call_orphan",
            "name": "vm_type",
            "content": "typed",
        }
    )
    runtime.store.append(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_live",
                    "type": "function",
                    "function": {"name": "vm_key", "arguments": "{}"},
                }
            ],
        }
    )
    runtime.store.append(
        {
            "role": "tool",
            "tool_call_id": "call_live",
            "content": "pressed",
        }
    )
    sent = runtime._provider_messages()
    tools = [msg for msg in sent if msg.get("role") == "tool"]
    assert tools[0]["name"] == "vm_type"
    assert tools[0]["tool_call_id"] == "call_orphan"
    assert tools[1]["name"] == "vm_key"
    assert tools[1]["tool_call_id"] == "call_live"
    orphan_at = next(
        i for i, msg in enumerate(sent) if msg.get("tool_call_id") == "call_orphan"
    )
    paired = sent[orphan_at - 1]
    assert paired["role"] == "assistant"
    assert paired["tool_calls"][0]["id"] == "call_orphan"
    assert paired["tool_calls"][0]["function"]["name"] == "vm_type"


def test_compaction_tail_does_not_start_on_a_tool_result():
    from autonomous.services.agent_runtime.compact import compact_messages
    from autonomous.services.agent_runtime.loop import _split_recent

    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_keep",
                    "type": "function",
                    "function": {"name": "files_list", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_keep", "name": "files_list", "content": "ok"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "next"},
    ]
    compacted, _details = compact_messages(
        messages, lambda _prompt: "summary", keep_recent=3
    )
    assert compacted[2]["role"] != "tool"
    assert compacted[2]["tool_calls"][0]["id"] == "call_keep"
    from autonomous.services.llm_heavy_gate import estimate_tokens

    keep_tokens = sum(estimate_tokens(msg) for msg in messages[-3:])
    head, tail = _split_recent(messages, keep_tokens=keep_tokens)
    assert tail[0]["role"] != "tool"
    assert tail[0]["tool_calls"][0]["id"] == "call_keep"
    assert head


def test_overflow_error_reports_the_real_context_window():
    from autonomous.services.agent_runtime.loop import _overflow_context_window

    err = (
        "request exceeds the context window: prompt (273343 tokens) "
        "leaves no room to answer in the context (262144); "
        "requests are never truncated"
    )
    assert _overflow_context_window(err) == 262144
    assert _overflow_context_window("tool message has no name") is None


def test_overflow_compacts_and_retries_the_same_turn(home, monkeypatch):
    bots_svc.create_bot("overflow", home=home)
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.resolve_endpoint",
        lambda ref: _Endpoint(),
    )
    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.budgets",
        lambda: (1024, 40),
    )
    calls = {"complete": 0, "summarize": 0}

    def fake_stream(endpoint, messages, tools, **kwargs):
        del endpoint, kwargs
        blob = " ".join(str(m.get("content") or "") for m in messages)
        if tools is None and "durable conversation checkpoints" in blob:
            calls["summarize"] += 1
            return Completion(
                text="## Goal\nContinue.",
                stop_reason="stop",
                prompt_tokens=8,
                completion_tokens=4,
                model="demo",
            )
        last = messages[-1] if messages else {}
        if GOAL_CHECK_MARK in str(last.get("content") or ""):
            return Completion(
                text="YES",
                stop_reason="stop",
                prompt_tokens=1,
                completion_tokens=1,
                model="demo",
            )
        calls["complete"] += 1
        if calls["complete"] == 1:
            return Completion(
                text="",
                stop_reason="error",
                error=(
                    "request exceeds the context window: prompt (273343 tokens) "
                    "leaves no room to answer in the context (262144); "
                    "requests are never truncated"
                ),
                model="demo",
            )
        return Completion(
            text="Reprise après résumé.",
            stop_reason="stop",
            prompt_tokens=10,
            completion_tokens=4,
            model="demo",
        )

    monkeypatch.setattr(
        "autonomous.services.agent_runtime.loop.llm_mod.stream_chat",
        fake_stream,
    )
    events: list[dict] = []
    settled = threading.Event()

    def emit(record: dict) -> None:
        events.append(record)
        if record.get("type") == "agent_settled":
            settled.set()

    runtime = AgentRuntime(
        "overflow",
        session_id="sess-overflow",
        model="local/demo",
        home=home,
        emit=emit,
    )
    for i in range(8):
        runtime.store.append({"role": "user", "content": f"étape {i} " + ("x" * 80)})
        runtime.store.append({"role": "assistant", "content": f"ok {i} " + ("y" * 80)})
    runtime.handle("prompt", {"message": "continue"})
    assert settled.wait(8), [e.get("type") for e in events]
    assert calls["complete"] == 2
    assert calls["summarize"] >= 1
    errors = [
        (e.get("message") or {}).get("errorMessage")
        for e in events
        if e.get("type") == "message_end"
    ]
    assert not any(errors)
    texts = []
    for event in events:
        if event.get("type") != "message_end":
            continue
        for block in (event.get("message") or {}).get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
    assert "Reprise après résumé." in texts
    assert runtime.store.messages[0]["content"].startswith("[compacted context]")
