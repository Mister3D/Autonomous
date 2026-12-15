"""Settings KV: dotted product keys win over Marshmallow attr-name ghosts."""

from __future__ import annotations

import json

from autonomous.db import get_db
from autonomous.models.schemas import SettingsSchema
from autonomous.services import settings as settings_svc


def test_schema_dump_prefers_dotted_over_attr_ghost():
    # Simulate a dirty get_all payload before ensure_defaults purge.
    raw = {
        "bots.default_model": "provider/new-model",
        "bots_default_model": "provider/stale-attr",
        "guard.review_every": 250,
        "guard_review_every": 70,
        "locale": "fr",
    }
    dumped = SettingsSchema().dump(raw)
    assert dumped["bots.default_model"] == "provider/new-model"
    assert dumped["guard.review_every"] == 250
    assert "bots_default_model" not in dumped
    assert "guard_review_every" not in dumped


def test_ensure_defaults_purges_attr_aliases(home):
    with get_db(home) as conn:
        conn.execute(
            "INSERT INTO settings(key, value_json) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            ("bots_default_model", json.dumps("provider/ghost")),
        )
        conn.execute(
            "INSERT INTO settings(key, value_json) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            ("guard_review_every", json.dumps(70)),
        )
    settings_svc.ensure_defaults(home)
    all_keys = set(settings_svc.get_all(home=home))
    assert "bots_default_model" not in all_keys
    assert "guard_review_every" not in all_keys


def test_set_many_normalizes_attr_alias(home):
    out = settings_svc.set_many(
        {"bots_default_model": "provider/from-attr"},
        home=home,
    )
    assert out["bots.default_model"] == "provider/from-attr"
    assert "bots_default_model" not in out
    with get_db(home) as conn:
        rows = {
            r["key"]: json.loads(r["value_json"])
            for r in conn.execute("SELECT key, value_json FROM settings").fetchall()
        }
    assert rows.get("bots.default_model") == "provider/from-attr"
    assert "bots_default_model" not in rows
