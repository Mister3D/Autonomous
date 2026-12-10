"""In-process agent runtime: no Pi process, tool catalogue, one scripted turn."""

from __future__ import annotations

import threading

from autonomous.services import bots as bots_svc
from autonomous.services.agent_runtime.catalog import load_catalogue
from autonomous.services.agent_runtime.llm import Completion
from autonomous.services.agent_runtime.loop import AgentRuntime
from autonomous.services.agent_runtime.tools import ToolRunner, known_tool_names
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
    assert "real packaged application" in catalogue["vm_terminal_exec"]["description"]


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
        del endpoint, messages, tools
        calls["n"] += 1
        on_text = kwargs.get("on_text")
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
    assert calls["n"] == 2
    blob = " ".join(
        str((e.get("assistantMessageEvent") or {}).get("delta") or "")
        for e in events
    )
    assert "Bonjour" in blob and "Fini" in blob
    assert runtime.busy is False
