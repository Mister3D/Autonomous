"""Post-tools stall watch must not abort a blocking human wait."""

from __future__ import annotations

import threading
import time

from autonomous.services import bots as bots_svc
from autonomous.services import clarifies as clarify_svc
from autonomous.services.agent.events.session import stall_watch_should_abort
from autonomous.services.agent.slot import (
    _ACTIVE_LOCK,
    _ACTIVE_RUNS,
    _LAST_PROGRESS,
    _PROGRESS_LOCK,
    clear_active_run,
)


def _mark_live(bot: str) -> threading.Event:
    settled = threading.Event()
    with _ACTIVE_LOCK:
        _ACTIVE_RUNS[bot] = settled
    with _PROGRESS_LOCK:
        _LAST_PROGRESS[bot] = time.monotonic() - 120.0
    return settled


def test_stall_watch_skips_pending_clarify(home):
    bots_svc.create_bot("waitbot", home=home, model="test/m")
    clarify_svc.create_request(
        "waitbot",
        prompt="Quelle URL ?",
        title="URL",
        choices=["a.example", "b.example"],
        home=home,
    )
    settled = _mark_live("waitbot")
    try:
        assert (
            stall_watch_should_abort(
                "waitbot", settled, tools_in_flight=0, home=home
            )
            is False
        )
    finally:
        clear_active_run("waitbot")


def test_stall_watch_skips_tool_in_flight(home):
    bots_svc.create_bot("toolbot", home=home, model="test/m")
    settled = _mark_live("toolbot")
    try:
        assert (
            stall_watch_should_abort(
                "toolbot", settled, tools_in_flight=1, home=home
            )
            is False
        )
    finally:
        clear_active_run("toolbot")


def test_stall_watch_skips_running_compaction(home):
    from autonomous.services import chat as chat_svc

    bots_svc.create_bot("compactbot", home=home, model="test/m")
    chat_svc.create_message(
        "compactbot",
        "L'agent résume la conversation…",
        role="system",
        meta={"kind": "compaction", "status": "running", "reason": "threshold"},
        home=home,
    )
    settled = _mark_live("compactbot")
    try:
        assert (
            stall_watch_should_abort(
                "compactbot", settled, tools_in_flight=0, home=home
            )
            is False
        )
        assert (
            stall_watch_should_abort(
                "compactbot",
                settled,
                tools_in_flight=0,
                compacting=True,
                home=home,
            )
            is False
        )
    finally:
        clear_active_run("compactbot")


def test_stall_watch_skips_running_llm_turn(home):
    from autonomous.services import chat as chat_svc

    bots_svc.create_bot("thinkbot", home=home, model="test/m")
    chat_svc.create_message(
        "thinkbot",
        "LLM turn",
        role="system",
        meta={"kind": "llm_turn", "status": "running"},
        home=home,
    )
    settled = _mark_live("thinkbot")
    try:
        assert (
            stall_watch_should_abort(
                "thinkbot", settled, tools_in_flight=0, home=home
            )
            is False
        )
    finally:
        clear_active_run("thinkbot")


def test_stall_watch_aborts_true_silence_after_tools(home):
    bots_svc.create_bot("stallbot", home=home, model="test/m")
    settled = _mark_live("stallbot")
    try:
        assert (
            stall_watch_should_abort(
                "stallbot", settled, tools_in_flight=0, home=home
            )
            is True
        )
    finally:
        clear_active_run("stallbot")


def test_clarify_answer_resumes_after_idle(home, monkeypatch):
    bots_svc.create_bot("idlewait", home=home, model="test/m")
    req = clarify_svc.create_request(
        "idlewait",
        prompt="Go?",
        title="Go",
        choices=["yes", "no"],
        home=home,
    )
    bots_svc.patch_bot("idlewait", {"status": "idle"}, home=home)
    called = {}

    def fake_mark(bot, home=None):
        called["bot"] = bot

    monkeypatch.setattr(
        "autonomous.services.chat.mark_interrupted_after_wait", fake_mark
    )
    clarify_svc.resolve_request(req["id"], choice="yes", home=home)
    assert called.get("bot") == "idlewait"
