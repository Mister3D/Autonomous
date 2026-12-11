"""Per-bot run budgets → continue card (never auto_approve)."""

from __future__ import annotations

from unittest.mock import patch

from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services import run_budgets as budget_svc


def test_create_bot_budgets(home, auth_client):
    bot = bots_svc.create_bot(
        "bud-a", auto_approve=True, max_tool_calls=5, max_wall_s=30, home=home
    )
    assert bot["max_tool_calls"] == 5
    assert bot["max_wall_s"] == 30
    assert bot["auto_approve"] is True

    r = auth_client.post(
        "/api/v1/bots",
        json={
            "name": "bud-api",
            "model": "test/model",
            "max_tool_calls": 10,
            "max_wall_s": 0,
        },
    )
    assert r.status_code == 201
    assert r.json["max_tool_calls"] == 10
    assert r.json["max_wall_s"] == 0


def test_tools_budget_trips_continue_card(home):
    bots_svc.create_bot("bud-tools", max_tool_calls=2, home=home)
    budget_svc.on_task_start("bud-tools", home=home)
    # Simulate 3 tool uses since floor 0.
    with patch("autonomous.services.run_budgets.MANAGER", create=True):
        with patch.object(budget_svc, "trip_budget", wraps=budget_svc.trip_budget) as _:
            assert budget_svc.check_over("bud-tools", action_count=2, home=home) is None
            assert budget_svc.check_over("bud-tools", action_count=3, home=home) == "tools"

    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=True
        ):
            assert budget_svc.trip_if_over("bud-tools", action_count=3, home=home) is True

    card = budget_svc.pending_card("bud-tools", home=home)
    assert card is not None
    assert card["meta"]["kind"] == "budget_continue"
    assert card["meta"]["state"] == "pending"
    assert bots_svc.get_bot("bud-tools", home=home)["status"] == "waiting"

    # auto_approve must NOT clear the card
    assert bots_svc.get_bot("bud-tools", home=home)["auto_approve"] is False
    still = budget_svc.pending_card("bud-tools", home=home)
    assert still is not None


def test_budget_continue_not_auto_approved(home):
    bots_svc.create_bot(
        "bud-aa", auto_approve=True, max_tool_calls=1, home=home
    )
    budget_svc.on_task_start("bud-aa", home=home)
    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=True
        ):
            budget_svc.trip_if_over("bud-aa", action_count=2, home=home)
    assert budget_svc.pending_card("bud-aa", home=home) is not None


def test_resolve_stop(home, auth_client):
    bots_svc.create_bot("bud-stop", max_tool_calls=1, home=home)
    budget_svc.on_task_start("bud-stop", home=home)
    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=True
        ):
            budget_svc.trip_if_over("bud-stop", action_count=2, home=home)

    r = auth_client.post(
        "/api/v1/bots/bud-stop/budget-continue/resolve",
        json={"action": "stop"},
    )
    assert r.status_code == 200
    assert r.json["action"] == "stop"
    assert budget_svc.pending_card("bud-stop", home=home) is None
    assert bots_svc.get_bot("bud-stop", home=home)["status"] == "idle"
    msgs = chat_svc.list_messages("bud-stop", home=home)
    assert any(
        (m.get("meta") or {}).get("state") == "stopped"
        for m in msgs
        if (m.get("meta") or {}).get("kind") == "budget_continue"
    )


def test_wall_timer_ignored_when_run_idle(home):
    bots_svc.create_bot("bud-idle-wall", max_wall_s=1, home=home)
    budget_svc.on_task_start("bud-idle-wall", home=home)
    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=False
        ):
            assert (
                budget_svc.trip_if_over(
                    "bud-idle-wall",
                    action_count=0,
                    home=home,
                    reason_hint="wall",
                )
                is False
            )
    assert budget_svc.pending_card("bud-idle-wall", home=home) is None


def test_on_task_end_dismisses_stale_card(home):
    bots_svc.create_bot("bud-done", max_tool_calls=1, home=home)
    budget_svc.on_task_start("bud-done", home=home)
    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=True
        ):
            budget_svc.trip_if_over("bud-done", action_count=2, home=home)
    assert budget_svc.pending_card("bud-done", home=home) is not None

    budget_svc.on_task_end("bud-done", home=home, budget_tripped=False)
    assert budget_svc.pending_card("bud-done", home=home) is None
    msgs = chat_svc.list_messages("bud-done", home=home)
    assert any(
        (m.get("meta") or {}).get("state") == "done"
        for m in msgs
        if (m.get("meta") or {}).get("kind") == "budget_continue"
    )

    # Real budget abort keeps the card for Continue / Stop.
    bots_svc.create_bot("bud-keep", max_tool_calls=1, home=home)
    budget_svc.on_task_start("bud-keep", home=home)
    with patch("autonomous.services.pi_rpc.MANAGER") as mgr:
        mgr.abort.return_value = None
        with patch(
            "autonomous.services.agent.slot.run_in_progress", return_value=True
        ):
            budget_svc.trip_if_over("bud-keep", action_count=2, home=home)
    budget_svc.on_task_end("bud-keep", home=home, budget_tripped=True)
    assert budget_svc.pending_card("bud-keep", home=home) is not None
