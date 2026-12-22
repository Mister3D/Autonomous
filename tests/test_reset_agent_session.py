"""Reset agent JSONL without wiping the chat thread."""

from autonomous.db import get_db
from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services.agent_runtime.session_store import SessionStore


def test_reset_agent_session_keeps_chat_and_seeds(home):
    bots_svc.create_bot("warez", label="Warez", home=home, model="test/m")
    chat_svc.create_message(
        "warez", "Télécharge Studio Danse en PDF", role="user", home=home
    )
    chat_svc.create_message(
        "warez",
        "PDF 01 et 02 OK. Manquent 05 et À Cheval.",
        role="assistant",
        home=home,
    )
    row = bots_svc.get_bot("warez", home=home)
    old_id = row["pi_session_id"]
    store = SessionStore("warez", old_id, home=home)
    store.replace_messages(
        [{"role": "user", "content": "x" * 5000}, {"role": "assistant", "content": "y"}]
    )
    assert store.path.is_file()

    out = chat_svc.reset_agent_session("warez", home=home)
    assert out["ok"] is True
    assert out["seeded"] is True
    assert out["pi_session_id"] != old_id

    with get_db(home) as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE bot = ?", ("warez",)
        ).fetchone()[0]
    # 2 chat + 1 session_reset notice
    assert n == 3

    bak = store.path.with_name(store.path.name + ".bak")
    assert bak.is_file()
    new_store = SessionStore("warez", out["pi_session_id"], home=home)
    assert any(
        "restored session checkpoint" in (m.get("content") or "")
        for m in new_store.messages
    )
    assert any("Studio Danse" in (m.get("content") or "") for m in new_store.messages)


def test_session_reset_api(auth_client, home):
    bots_svc.create_bot("sbot", home=home, model="test/m")
    chat_svc.create_message("sbot", "hello", role="user", home=home)
    r = auth_client.post("/api/v1/bots/sbot/session/reset")
    assert r.status_code == 200
    data = r.get_json()
    assert data["ok"] is True
    assert data["seeded"] is True
    with get_db(home) as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE bot = ?", ("sbot",)
        ).fetchone()[0]
    assert n == 2
