"""Bot auto_approve: desk Allow, vault access, ask_approval Accept."""

from __future__ import annotations

from unittest.mock import patch

from autonomous.services import approvals as approval_svc
from autonomous.services import bots as bots_svc
from autonomous.services import desk as desk_svc
from autonomous.services import vault as vault_svc


def test_create_and_patch_auto_approve(home, auth_client):
    bot = bots_svc.create_bot("aa-off", home=home)
    assert bot["auto_approve"] is False

    on = bots_svc.create_bot("aa-on", auto_approve=True, home=home)
    assert on["auto_approve"] is True

    r = auth_client.post(
        "/api/v1/bots",
        json={"name": "aa-api", "model": "test/model", "auto_approve": True},
    )
    assert r.status_code == 201
    assert r.json["auto_approve"] is True

    r2 = auth_client.patch(
        "/api/v1/bots/aa-api",
        json={"auto_approve": False},
    )
    assert r2.status_code == 200
    assert r2.json["auto_approve"] is False


def test_desk_request_auto_creates(home):
    bots_svc.create_bot("aa-desk", auto_approve=True, home=home)
    with patch("autonomous.services.desk.create") as mock_create:
        mock_create.return_value = {"id": "job-1", "state": "running"}
        posted = desk_svc.request_authorization(
            "aa-desk", reason="need vm", home=home
        )
        assert posted["ok"] is True
        assert posted["state"] == "pending"
        mock_create.assert_called_once()
        kwargs = mock_create.call_args.kwargs
        assert kwargs.get("internet") is True


def test_desk_create_approves_request_before_vm_job(home):
    """Allow / create: card → Bureau autorisé, then the create job starts."""
    from autonomous.services import chat as chat_svc

    bots_svc.create_bot("ord-desk", home=home)
    desk_svc.request_authorization("ord-desk", reason="need vm", home=home)
    pending = [
        m
        for m in chat_svc.list_messages("ord-desk", home=home)
        if (m.get("meta") or {}).get("kind") == "desk_request"
        and (m.get("meta") or {}).get("state") == "pending"
    ]
    assert len(pending) == 1

    with patch("threading.Thread"):
        job = desk_svc.create("ord-desk", internet=True, home=home)
    assert job.get("id")

    msgs = [
        m
        for m in chat_svc.list_messages("ord-desk", home=home)
        if (m.get("meta") or {}).get("kind") == "desk_request"
    ]
    assert msgs
    assert (msgs[-1].get("meta") or {}).get("state") == "approved"
    assert "Bureau autorisé" in (msgs[-1].get("content") or "")


def test_desk_request_no_auto_when_flag_off(home):
    bots_svc.create_bot("aa-desk-off", home=home)
    with patch("autonomous.services.desk.create") as mock_create:
        desk_svc.request_authorization("aa-desk-off", home=home)
        mock_create.assert_not_called()


def test_approval_auto_accepts(home):
    bots_svc.create_bot("aa-appr", auto_approve=True, home=home)
    req = approval_svc.create_request(
        "aa-appr",
        prompt="Lancer la commande ?",
        title="OK",
        home=home,
    )
    assert req["state"] == "approved"
    assert req["result"].get("approved") is True


def test_vault_access_auto_grants(home):
    bots_svc.create_bot("aa-vault", auto_approve=True, home=home)
    entry = vault_svc.create_entry(
        label="Shared", kind="secret", secret="top", home=home
    )
    req = vault_svc.create_request(
        "aa-vault",
        kind="access",
        entry_id=entry["id"],
        reason="Need key",
        home=home,
    )
    assert req["state"] == "approved"
    assert vault_svc.bot_has_grant("aa-vault", entry["id"], home=home)


def test_vault_credential_stays_pending(home):
    bots_svc.create_bot("aa-cred", auto_approve=True, home=home)
    req = vault_svc.create_request(
        "aa-cred",
        kind="secret",
        label="API",
        home=home,
    )
    assert req["state"] == "pending"
