"""Mid-run assistant text + tool calls must persist as a real bubble."""

from __future__ import annotations

import threading

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services.agent.context import RunContext
from autonomous.services.agent.events.session import RunSession


def _session(home, name: str = "midbubble") -> RunSession:
    bots_svc.create_bot(name, home=home)
    ctx = RunContext.build(
        bot=name,
        home=home,
        model="test/provider:fixture",
        session_id="sess-mid",
        settled=threading.Event(),
        action_count=0,
        action_limit=1000,
        review_every=0,
    )
    ctx["assistant_replied"] = False
    return RunSession(ctx)


def test_message_end_with_tools_persists_intermediate_bubble(home):
    session = _session(home)
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "toolUse",
                "content": [
                    {"type": "text", "text": "Je cherche les BD Studio Danse…"},
                    {
                        "type": "toolCall",
                        "id": "call_1",
                        "name": "vm_terminal_exec",
                        "arguments": {"command": "ls"},
                    },
                ],
            },
        }
    )
    msgs = chat_svc.list_messages("midbubble", home=home)
    assistants = [m for m in msgs if m.get("role") == "assistant"]
    assert len(assistants) == 1
    assert "Studio Danse" in (assistants[0].get("content") or "")
    assert assistants[0].get("meta", {}).get("streaming") is not True
    assert session.ctx.get("assistant_replied") is False
    assert session.ctx.get("msg_id") is None


def test_message_end_tools_without_text_skips_bubble(home):
    session = _session(home, name="midempty")
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "toolUse",
                "content": [
                    {
                        "type": "toolCall",
                        "id": "call_2",
                        "name": "vm_wake",
                        "arguments": {},
                    },
                ],
            },
        }
    )
    msgs = chat_svc.list_messages("midempty", home=home)
    assistants = [m for m in msgs if m.get("role") == "assistant"]
    assert assistants == []
    assert session.ctx.get("assistant_replied") is False
