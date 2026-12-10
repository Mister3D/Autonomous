"""Live stdout on the running vm_terminal_exec tool card."""

from __future__ import annotations

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services.agent.tools_ui import (
    _format_tool_card,
    patch_running_terminal_output,
)


def test_patch_running_terminal_output_updates_card(home):
    bots_svc.create_bot("Partbot", slug="partbot", home=home)
    content = _format_tool_card(
        "vm_terminal_exec",
        args={"command": "echo hi", "timeout": 30},
        status="running",
    )
    msg = chat_svc.create_message(
        "partbot",
        content,
        role="event",
        meta={
            "kind": "tool",
            "status": "running",
            "tool_name": "vm_terminal_exec",
            "args": {"command": "echo hi", "timeout": 30},
        },
        home=home,
    )
    assert patch_running_terminal_output("partbot", "line-one\nline-two", home=home)
    updated = next(m for m in chat_svc.list_messages("partbot", home=home) if m["id"] == msg["id"])
    assert updated["meta"]["status"] == "running"
    assert updated["meta"].get("partial") is True
    assert "line-two" in updated["content"]
    assert "---" in updated["content"]
    assert "status: running" in updated["content"]


def test_patch_skips_finished_terminal_cards(home):
    bots_svc.create_bot("Partbot2", slug="partbot2", home=home)
    chat_svc.create_message(
        "partbot2",
        _format_tool_card(
            "vm_terminal_exec",
            args={"command": "echo done"},
            status="done",
            result="done",
        ),
        role="event",
        meta={
            "kind": "tool",
            "status": "done",
            "tool_name": "vm_terminal_exec",
            "args": {"command": "echo done"},
        },
        home=home,
    )
    assert not patch_running_terminal_output("partbot2", "late", home=home)
