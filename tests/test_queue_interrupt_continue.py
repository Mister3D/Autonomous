"""Composer interrupt + continuity HOST wrap on drain."""

from __future__ import annotations

from autonomous.services import chat as chat_svc
from autonomous.services.agent.slot import (
    consume_queue_continue,
    mark_queue_continue,
    mark_user_queue_interrupt,
)
from autonomous.services.chat import (
    _QUEUE_CONTINUE_HOST,
    _QUEUE_STOP_HOST,
    _looks_like_stop_instruction,
)


def test_looks_like_stop_instruction():
    assert _looks_like_stop_instruction("stop")
    assert _looks_like_stop_instruction("Arrête tout")
    assert _looks_like_stop_instruction("annule")
    assert not _looks_like_stop_instruction("continue avec le tome 3")
    assert not _looks_like_stop_instruction("ne t'arrête pas")


def test_assistant_interrupt_not_retryable_infra(home):
    from autonomous.services.chat import _assistant_failure_is_user_stop

    msg = {
        "role": "assistant",
        "content": "⚠️ Traitement stoppé pour traiter une nouvelle consigne.",
        "meta": {"kind": "user_queue_interrupt", "aborted": True},
    }
    assert _assistant_failure_is_user_stop(msg) is True


def test_drain_wraps_continue_host(home, monkeypatch):
    from autonomous.services import bots as bots_svc

    bots_svc.create_bot("qbot", model="test/provider:fixture", home=home)
    bots_svc.patch_bot("qbot", {"status": "idle"}, home=home)
    mark_queue_continue("qbot")
    chat_svc.create_message(
        "qbot",
        "ajoute le tome 2 aussi",
        role="user",
        meta={"queued": True},
        home=home,
    )
    started: list[str] = []

    def _fake_start(bot, content, stored, *, home=None, message_id=None):
        started.append(content)
        return "ok"

    monkeypatch.setattr(chat_svc, "_start_agent_for_user_message", _fake_start)
    assert chat_svc.drain_queued_user_messages("qbot", home=home) is True
    assert started
    assert started[0].startswith(_QUEUE_CONTINUE_HOST)
    assert "tome 2" in started[0]
    assert consume_queue_continue("qbot") is False


def test_drain_wraps_stop_host(home, monkeypatch):
    from autonomous.services import bots as bots_svc

    bots_svc.create_bot("sbot", model="test/provider:fixture", home=home)
    bots_svc.patch_bot("sbot", {"status": "idle"}, home=home)
    mark_queue_continue("sbot")
    chat_svc.create_message(
        "sbot",
        "stop",
        role="user",
        meta={"queued": True},
        home=home,
    )
    started: list[str] = []

    def _fake_start(bot, content, stored, *, home=None, message_id=None):
        started.append(content)
        return "ok"

    monkeypatch.setattr(chat_svc, "_start_agent_for_user_message", _fake_start)
    assert chat_svc.drain_queued_user_messages("sbot", home=home) is True
    assert started
    assert started[0].startswith(_QUEUE_STOP_HOST)


def test_mark_user_queue_interrupt_roundtrip():
    from autonomous.services.agent.slot import (
        consume_user_queue_interrupt,
        peek_user_queue_interrupt,
    )

    mark_user_queue_interrupt("xbot")
    assert peek_user_queue_interrupt("xbot") is True
    assert consume_user_queue_interrupt("xbot") is True
    assert peek_user_queue_interrupt("xbot") is False
