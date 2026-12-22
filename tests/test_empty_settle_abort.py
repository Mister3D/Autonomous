"""Empty settle after aborted LLM must set a closing error for a chat bubble."""

from __future__ import annotations

from autonomous.services.agent.lifecycle import (
    _EMPTY_ABORT_CLOSING,
    _USER_QUEUE_INTERRUPT_CLOSING,
    _ensure_empty_settle_error,
)


def test_empty_settle_sets_error_after_llm_abort():
    state = {
        "content": "",
        "assistant_replied": False,
        "llm_abort_count": 2,
        "last_llm_abort_error": "This operation was aborted",
        "error": None,
        "aborted": False,
    }
    assert _ensure_empty_settle_error(state) is True
    assert state["error"] == _EMPTY_ABORT_CLOSING
    assert state["aborted"] is True
    assert state["empty_settle_abort_detail"] == "This operation was aborted"


def test_empty_settle_user_queue_interrupt_wording():
    state = {
        "content": "",
        "assistant_replied": False,
        "llm_abort_count": 0,
        "error": None,
        "aborted": False,
    }
    assert (
        _ensure_empty_settle_error(state, user_queue_interrupt=True) is True
    )
    assert state["error"] == _USER_QUEUE_INTERRUPT_CLOSING
    assert state["user_queue_interrupt"] is True
    assert state["aborted"] is True


def test_empty_settle_keeps_existing_error():
    state = {
        "content": "",
        "assistant_replied": False,
        "error": "Pi RPC timeout on prompt",
        "llm_abort_count": 1,
    }
    assert _ensure_empty_settle_error(state) is True
    assert state["error"] == "Pi RPC timeout on prompt"


def test_empty_settle_skips_when_assistant_replied():
    state = {
        "content": "Voici la réponse",
        "assistant_replied": True,
        "llm_abort_count": 3,
        "error": None,
    }
    assert _ensure_empty_settle_error(state) is False
    assert state["error"] is None


def test_empty_settle_skips_without_abort_signal():
    state = {
        "content": "",
        "assistant_replied": False,
        "error": None,
        "aborted": False,
        "llm_abort_count": 0,
    }
    assert _ensure_empty_settle_error(state) is False
