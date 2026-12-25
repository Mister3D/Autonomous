"""Mid-run assistant text + tool calls must not persist as chat bubbles."""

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


def test_message_end_with_tools_drops_intermediate_bubble(home):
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
    assert assistants == []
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


def test_stream_then_toolcall_start_drops_status_bubble(home):
    """Runtime streams text, then tools start — the status sentence must go."""
    session = _session(home, name="middup")
    session.on_message_update(
        {
            "type": "message_update",
            "assistantMessageEvent": {
                "type": "text_delta",
                "delta": "Je trace le triangle…",
            },
        }
    )
    assert session.ctx.get("msg_id")
    session.on_message_update(
        {
            "type": "message_update",
            "assistantMessageEvent": {
                "type": "toolcall_start",
                "toolCall": {"id": "c1", "name": "vm_click"},
            },
        }
    )
    assert session.ctx.get("msg_id") is None
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "toolUse",
                "content": [
                    {"type": "text", "text": "Je trace le triangle…"},
                    {
                        "type": "toolCall",
                        "id": "c1",
                        "name": "vm_click",
                        "arguments": {},
                    },
                ],
            },
        }
    )
    assistants = [
        m
        for m in chat_svc.list_messages("middup", home=home)
        if m.get("role") == "assistant"
    ]
    assert assistants == []


def test_guard_continue_status_survives_following_tools(home):
    session = _session(home, name="midguard")
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "toolUse",
                "content": [
                    {
                        "type": "text",
                        "text": "GUARD:CONTINUE\n\nJe reprends le téléchargement.",
                    },
                    {
                        "type": "toolCall",
                        "id": "c3",
                        "name": "vm_terminal_exec",
                        "arguments": {"command": "ls"},
                    },
                ],
            },
        }
    )
    assistants = [
        m
        for m in chat_svc.list_messages("midguard", home=home)
        if m.get("role") == "assistant"
    ]
    assert len(assistants) == 1
    assert "téléchargement" in (assistants[0].get("content") or "")


def test_show_in_chat_screenshot_waits_for_llm_reply_bubble(home):
    """Host queues markdown but does not open an image-only bubble mid-tool."""
    from autonomous.services.agent.spin_latch import clear_spin_latch

    bot = "shotbubble"
    clear_spin_latch(bot)
    session = _session(home, name=bot)
    md = "![Desktop](/api/v1/bots/shotbubble/files/raw?path=.autonomous/screenshots/a.png)"
    session.on_tool_execution_end(
        {
            "type": "tool_execution_end",
            "toolCallId": "shot1",
            "toolName": "vm_screenshot",
            "args": {"show_in_chat": True},
            "isError": False,
            "result": {
                "content": [{"type": "text", "text": f"Paste this markdown:\n{md}\n"}],
                "details": {"ok": True, "screenshot_id": "a", "markdown": md},
            },
            "durationMs": 5,
        }
    )
    # Queued for the real reply — no early empty assistant bubble.
    assert md in (session.ctx.get("pending_images_md") or [])
    assert session.ctx.get("last_chat_shot_md") == md
    assert session.ctx.get("chat_shot_pending") is True
    assert not session.ctx.get("msg_id")
    assert md not in (session.ctx.get("content") or "")
    # Final LLM reply: text then flush merges the capture into the same bubble.
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "stop",
                "content": [{"type": "text", "text": "Voici le résultat."}],
            },
        }
    )
    session.on_agent_settled({"type": "agent_settled", "aborted": False})
    msgs = chat_svc.list_messages(bot, home=home)
    assistants = [m for m in msgs if m.get("role") == "assistant"]
    assert len(assistants) == 1
    body = assistants[0].get("content") or ""
    assert "Voici le résultat." in body
    assert md in body
    clear_spin_latch(bot)


def test_tmp_image_markdown_is_repaired_to_share_url(home):
    """Model inventing /tmp/… must not leave a broken <img> in the bubble."""
    from autonomous.services.agent.spin_latch import clear_spin_latch

    bot = "shotrepair"
    clear_spin_latch(bot)
    session = _session(home, name=bot)
    md = (
        "![Capture](/api/v1/bots/shotrepair/files/raw?"
        "path=.autonomous/screenshots/real.png)"
    )
    session.on_tool_execution_end(
        {
            "type": "tool_execution_end",
            "toolCallId": "shot2",
            "toolName": "vm_screenshot",
            "args": {"show_in_chat": True},
            "isError": False,
            "result": {
                "content": [{"type": "text", "text": f"Paste this markdown:\n{md}\n"}],
                "details": {"ok": True, "screenshot_id": "real", "markdown": md},
            },
            "durationMs": 5,
        }
    )
    session.on_message_end(
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "stop",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "![GIMP triangle](/tmp/autonomous-capture/"
                            "a951e3f7-621c-4b8d-b0a8-d365f89792c5.png)\n\n"
                            "Plan: filled white with a red border."
                        ),
                    }
                ],
            },
        }
    )
    session.on_agent_settled({"type": "agent_settled", "aborted": False})
    msgs = chat_svc.list_messages(bot, home=home)
    assistants = [m for m in msgs if m.get("role") == "assistant"]
    assert assistants
    last = assistants[-1].get("content") or ""
    assert "/tmp/autonomous-capture/" not in last
    assert md in last or ".autonomous/screenshots/real.png" in last
    assert "Plan: filled white" in last
    clear_spin_latch(bot)
