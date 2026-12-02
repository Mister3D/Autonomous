"""Agent runtime package: phases, reconcile, guard persistence."""

from __future__ import annotations

from autonomous.services import agent as agent_svc
from autonomous.services import bots as bots_svc
from autonomous.services.agent.guard.phase import GuardPhase, RunPhase
from autonomous.services.agent.guard.persist import (
    clear_guard_phase,
    load_guard_phase,
    save_guard_phase,
)


def test_public_exports():
    assert agent_svc.RunPhase is RunPhase
    assert agent_svc.GuardPhase is GuardPhase
    assert callable(agent_svc.reconcile_bot)
    assert callable(agent_svc.PiAgent().start_run)


def test_guard_phase_persist_roundtrip(home):
    bots_svc.create_bot("gatebot", home=home)
    save_guard_phase(
        "gatebot",
        GuardPhase.AWAITING_TOKEN,
        home=home,
        count=100,
        limit=1000,
        review_every=100,
    )
    data = load_guard_phase("gatebot", home=home)
    assert data is not None
    assert data["phase"] == GuardPhase.AWAITING_TOKEN.value
    assert data["count"] == 100
    clear_guard_phase("gatebot", home=home)
    assert load_guard_phase("gatebot", home=home) is None


def test_reconcile_live_slot(home):
    import threading

    bots_svc.create_bot("livepkg", home=home)
    bots_svc.patch_bot("livepkg", {"status": "busy"}, home=home)
    settled = threading.Event()
    assert agent_svc._register_run("livepkg", settled)
    try:
        out = agent_svc.reconcile_bot("livepkg", home=home, force_cleanup=True)
        assert out["action"] == "live"
    finally:
        settled.set()
        agent_svc.clear_active_run("livepkg")
