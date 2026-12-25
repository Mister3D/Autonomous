"""Chat / messages service — wires Pi agent for assistant replies."""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from autonomous.db import get_db
from autonomous.services import bots as bots_svc
from autonomous.services import settings as settings_svc
from autonomous.services.errors import AutonomousError
from autonomous.services.events import BUS
from autonomous.services.pi_rpc import MANAGER, new_session_id

log = logging.getLogger("autonomous.chat")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _decode(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "bot": row["bot"],
        "conversation_id": row["conversation_id"],
        "role": row["role"],
        "content": row["content"],
        "attachments": json.loads(row["attachments_json"] or "[]"),
        "meta": json.loads(row["meta_json"] or "{}"),
        "created_at": row["created_at"],
    }


def list_messages(
    bot: str,
    *,
    before: str | None = None,
    limit: int = 50,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    bots_svc.get_bot(bot, home=home)
    limit = max(1, min(limit, 200))
    with get_db(home) as conn:
        if before:
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE bot = ? AND conversation_id = 'main' AND created_at < ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (bot, before, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE bot = ? AND conversation_id = 'main'
                ORDER BY created_at DESC LIMIT ?
                """,
                (bot, limit),
            ).fetchall()
    messages = [_decode(r) for r in reversed(rows)]
    try:
        from autonomous.services import botmail as botmail_svc

        botmail_svc.strip_received_preamble(bot, messages, home=home)
        botmail_svc.stamp_outgoing_replies(bot, messages, home=home)
    except Exception:
        log.exception("botmail outgoing stamp failed for %s", bot)
    return messages


def bot_run_blocked(bot: str, *, home: Path | None = None) -> bool:
    """True when a new agent run must wait (busy, waiting for the user, desk creating)."""
    row = bots_svc.get_bot(bot, home=home)
    status = row.get("status") or "idle"
    if status in ("busy", "waiting"):
        return True
    desk = row.get("desk") if isinstance(row.get("desk"), dict) else None
    if desk and desk.get("state") == "creating":
        return True
    return False


def count_tools_since_last_user(bot: str, *, home: Path | None = None) -> int:
    """Tool cards since the last user / webhook / cron message (turn anchor).

    Desk/vault resume must NOT reset this — only a new ``role=user`` bubble does
    (composer, webhook, cron). A synthetic ``vm_wake`` card
    (``counts_as_action`` false) does not count.
    """
    bots_svc.get_bot(bot, home=home)
    with get_db(home) as conn:
        anchor = conn.execute(
            """
            SELECT created_at FROM messages
            WHERE bot = ? AND conversation_id = 'main' AND role = 'user'
            ORDER BY created_at DESC LIMIT 1
            """,
            (bot,),
        ).fetchone()
        since = anchor["created_at"] if anchor else "1970-01-01T00:00:00+00:00"
        row = conn.execute(
            """
            SELECT COUNT(*) AS c FROM messages
            WHERE bot = ? AND conversation_id = 'main' AND role = 'event'
              AND created_at > ?
              AND json_extract(meta_json, '$.kind') = 'tool'
              AND COALESCE(json_extract(meta_json, '$.counts_as_action'), 1) != 0
            """,
            (bot, since),
        ).fetchone()
    return int(row["c"] if row else 0)


def send_message(
    bot: str,
    content: str,
    *,
    attachments: list[str] | None = None,
    role: str = "user",
    home: Path | None = None,
    trigger_agent: bool = True,
    prompt: str | None = None,
    hold_until_idle: bool = False,
) -> dict[str, Any]:
    from autonomous.services import chat_attachments as attach_svc
    from autonomous.services.errors import ValidationError

    bots_svc.get_bot(bot, home=home)
    content = (content or "").strip()
    agent_prompt = (prompt or "").strip() or content
    stored: list = []
    if role == "user":
        # Known vault secrets must never reach the LLM — refuse before insert.
        # Check both the visible bubble and the optional agent prompt override.
        for blob in (content, agent_prompt):
            if not blob:
                continue
            try:
                from autonomous.services import vault as vault_svc

                if vault_svc.text_contains_vault_secret(blob, home=home):
                    raise ValidationError(
                        "Message refusé : divulgation d’un secret du coffre.",
                        code="secret_disclosure",
                    )
            except ValidationError:
                raise
            except Exception:
                pass
        stored = attach_svc.normalize_attachments(bot, attachments, home=home)
    elif attachments:
        stored = list(attachments)
    if not content and not stored:
        raise ValidationError("content or attachments required")
    if not content and stored:
        files = attach_svc.file_attachments(stored)
        images = attach_svc.image_attachments(stored)
        if files and not images:
            content = "(fichier)" if len(files) == 1 else f"({len(files)} fichiers)"
        elif images and not files:
            content = "(image)" if len(images) == 1 else f"({len(images)} images)"
        else:
            content = f"({len(stored)} pièces jointes)"

    msg_id = str(uuid.uuid4())
    now = _now()
    meta: dict[str, Any] = {}
    if role == "user" and agent_prompt and agent_prompt != content:
        # Keep a short bubble in the thread; run the longer prompt when drained.
        meta["agent_prompt"] = agent_prompt

    from autonomous.services.agent import run_in_progress

    row = bots_svc.get_bot(bot, home=home)
    status = str(row.get("status") or "")
    blocked = role == "user" and trigger_agent and bot_run_blocked(bot, home=home)
    slot_held = role == "user" and trigger_agent and run_in_progress(bot)
    already_queued = False
    if role == "user" and trigger_agent:
        already_queued = bool(list_queued_user_messages(bot, home=home))
    # Stamp queued on INSERT when we already know the bubble will wait.
    # While a human-response card is pending (status=waiting), keep the agent
    # blocked on that card and park composer messages in the FIFO queue.
    pre_queue = bool(
        role == "user"
        and trigger_agent
        and (blocked or slot_held or already_queued)
    )
    if pre_queue:
        meta["queued"] = True
        # Onboarding follow-up: keep the row for the drain, but do not show
        # the queue chrome (Send now stops the turn still running).
        if hold_until_idle:
            meta["hold"] = True

    with get_db(home) as conn:
        conn.execute(
            """
            INSERT INTO messages(
              id, bot, conversation_id, role, content,
              attachments_json, meta_json, created_at
            ) VALUES (?, ?, 'main', ?, ?, ?, ?, ?)
            """,
            (msg_id, bot, role, content, json.dumps(stored), json.dumps(meta), now),
        )
    message = {
        "id": msg_id,
        "bot": bot,
        "conversation_id": "main",
        "role": role,
        "content": content,
        "attachments": stored,
        "meta": meta,
        "created_at": now,
    }
    # Defer ``message.created`` until queue/start is decided so SSE never paints
    # a normal blue bubble that later flips to « En file ».
    defer_created = bool(role == "user" and trigger_agent)
    created_published = False

    def _publish_created(msg: dict[str, Any]) -> dict[str, Any]:
        nonlocal created_published
        if created_published:
            return msg
        BUS.publish("message.created", {"message": msg}, bot=bot)
        created_published = True
        try:
            from autonomous.services import search as search_svc

            search_svc.index_message(msg, home=home)
        except Exception:
            pass
        return msg

    def _finish(msg: dict[str, Any]) -> dict[str, Any]:
        if defer_created:
            return _publish_created(msg)
        return msg

    if not defer_created:
        _publish_created(message)

    if role == "user" and trigger_agent:
        from autonomous.services import botmail as botmail_svc

        routed = botmail_svc.maybe_route_from_composer(
            bot, content, message_id=msg_id, home=home
        )
        if routed is not None:
            if routed.get("skip_agent"):
                if meta.get("queued"):
                    clear_meta = dict(meta)
                    clear_meta.pop("queued", None)
                    return _finish(
                        update_message(
                            bot, msg_id, content, home=home, meta=clear_meta
                        )
                    )
                return _finish(message)
            # Dit/Demande : l’agent local rédige le message peer (pas de bypass).
            agent_prompt = str(routed.get("agent_prompt") or agent_prompt)
            # Keep route_intent fields if we later stamp queued=True.
            meta = dict(meta)
            meta.update(
                {
                    "kind": "botmail",
                    "mail_kind": "route_intent",
                    "mode": routed.get("mode"),
                    "to_bot": routed.get("to_bot"),
                    "link_bot": routed.get("to_bot"),
                    "agent_prompt": agent_prompt,
                }
            )
            if pre_queue:
                meta["queued"] = True
            message["meta"] = meta

        # Agent already working → FIFO queue from the composer (still no mid-run
        # steer). Parking aborts the live turn so the queued bubble drains next
        # with a continuity HOST note (unless the text looks like a stop).
        if blocked:
            # Busy, waiting for a card, or desk creating: never cancel the card
            # and never start a second agent turn from the composer.
            if hold_until_idle:
                meta["hold"] = True
            return _finish(
                _park_queued(bot, msg_id, content, meta, message, home=home)
            )

        # Status can still say idle for a moment after a run has claimed the slot.
        if slot_held:
            if hold_until_idle:
                meta["hold"] = True
            return _finish(
                _park_queued(bot, msg_id, content, meta, message, home=home)
            )

        started = _start_agent_for_user_message(
            bot, agent_prompt, stored, home=home, message_id=msg_id
        )
        if started == "busy":
            if hold_until_idle:
                meta["hold"] = True
            # Race: start_run said busy — park + interrupt like _park_queued.
            return _finish(
                _park_queued(bot, msg_id, content, meta, message, home=home)
            )
        return _finish(message)
    return message


def _mark_queued(
    bot: str,
    msg_id: str,
    content: str,
    meta: dict[str, Any],
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    queued_meta = dict(meta)
    queued_meta["queued"] = True
    return update_message(bot, msg_id, content, home=home, meta=queued_meta)


def _park_queued(
    bot: str,
    msg_id: str,
    content: str,
    meta: dict[str, Any],
    message: dict[str, Any],
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    """Keep or stamp ``meta.queued`` (composer FIFO).

    When a live run is in progress, abort it so this message can drain next
    (continuity HOST note on drain — see ``drain_queued_user_messages``).
    """
    if meta.get("queued"):
        if meta.get("mail_kind") == "route_intent":
            out = update_message(bot, msg_id, content, home=home, meta=meta)
        else:
            message["meta"] = meta
            out = message
    else:
        out = _mark_queued(bot, msg_id, content, meta, home=home)
    # Park while the agent is live → interrupt the current turn (idempotent flag).
    try:
        from autonomous.services.agent.slot import (
            mark_user_queue_interrupt,
            run_in_progress,
        )
        from autonomous.services.pi_rpc import MANAGER

        if run_in_progress(bot):
            mark_user_queue_interrupt(bot)
            MANAGER.abort(bot)
    except Exception:
        log.exception("queue-interrupt abort failed for %s", bot)
    return out


def _start_agent_for_user_message(
    bot: str,
    content: str,
    stored: list,
    *,
    home: Path | None = None,
    message_id: str | None = None,
) -> str:
    from autonomous.services import chat_attachments as attach_svc
    from autonomous.services import reactions as reactions_svc

    reactions_svc.set_turn_message(bot, message_id)

    backend = str(settings_svc.get("agent_backend", home=home, default="pi") or "pi")
    if backend == "null" and settings_svc.get(
        "ack_unwired_agent", home=home, default=False
    ):
        send_message(
            bot,
            "Agent not wired.",
            role="system",
            home=home,
            trigger_agent=False,
        )
        return ""
    if backend == "null":
        return ""
    from autonomous.services.agent import get_agent

    prompt = attach_svc.prompt_with_files(
        content, stored, bot=bot, home=home
    )
    prompt, images = attach_svc.apply_vision_budget(
        bot, prompt, stored, home=home
    )
    return str(
        get_agent(backend, home=home).start_run(
            bot, prompt, home=home, images=images
        )
        or ""
    )


def list_queued_user_messages(
    bot: str, *, home: Path | None = None
) -> list[dict[str, Any]]:
    """User bubbles still marked ``meta.queued`` (oldest first, stable by id)."""
    bots_svc.get_bot(bot, home=home)
    with get_db(home) as conn:
        rows = conn.execute(
            """
            SELECT * FROM messages
            WHERE bot = ? AND conversation_id = 'main' AND role = 'user'
              AND json_extract(meta_json, '$.queued') = 1
            ORDER BY created_at ASC, id ASC
            """,
            (bot,),
        ).fetchall()
    return [_decode(r) for r in rows]


def clear_queued_flags(
    bot: str,
    message_ids: list[str],
    *,
    home: Path | None = None,
) -> int:
    """Drop ``queued`` on the given user messages so they display as normal."""
    n = 0
    wanted = {str(i) for i in message_ids if i}
    if not wanted:
        return 0
    for msg in list_messages(bot, limit=200, home=home):
        if msg["id"] not in wanted:
            continue
        meta = dict(msg.get("meta") or {})
        if not meta.pop("queued", None):
            continue
        update_message(
            bot,
            msg["id"],
            msg.get("content") or "",
            home=home,
            meta=meta,
        )
        n += 1
    return n


_STOP_LIKE_RE = re.compile(
    r"(?is)^\s*(?:stop|arr[êe]te(?:r|z)?|stoppe(?:r|z)?|annule(?:r|z)?|"
    r"cancel|halt|cesse(?:r|z)?)\b"
)
_QUEUE_CONTINUE_HOST = (
    "HOST — Prior work was paused so this new user message could be handled now. "
    "Unless the user clearly asks to stop or cancel that earlier task, continue it "
    "and incorporate this new information.\n\n"
)
_QUEUE_STOP_HOST = (
    "HOST — Prior work was paused because of this new user message. "
    "The user is asking to stop or cancel — do not continue the earlier task; "
    "acknowledge briefly and idle.\n\n"
)


def _looks_like_stop_instruction(text: str) -> bool:
    return bool(_STOP_LIKE_RE.match(str(text or "").strip()))


def drain_queued_user_messages(bot: str, *, home: Path | None = None) -> bool:
    """Start the oldest queued user message if the bot is idle. Returns True if started."""
    if bot_run_blocked(bot, home=home):
        return False
    queued = list_queued_user_messages(bot, home=home)
    if not queued:
        return False
    target = queued[0]
    meta = dict(target.get("meta") or {})
    meta.pop("queued", None)
    meta.pop("hold", None)
    agent_text = (meta.get("agent_prompt") or target.get("content") or "").strip()
    user_visible = (target.get("content") or "").strip()
    try:
        from autonomous.services.agent.slot import consume_queue_continue

        if consume_queue_continue(bot):
            body = agent_text or user_visible
            if _looks_like_stop_instruction(user_visible):
                agent_text = _QUEUE_STOP_HOST + body
            else:
                agent_text = _QUEUE_CONTINUE_HOST + body
            meta["agent_prompt"] = agent_text
            meta["queue_continue"] = True
    except Exception:
        log.exception("queue-continue wrap failed for %s", bot)
    # Stamp as "sent now" so the bubble lands after the previous turn in the UI.
    update_message(
        bot,
        target["id"],
        target["content"],
        home=home,
        meta=meta,
        bump_created_at=True,
    )
    _start_agent_for_user_message(
        bot,
        agent_text or user_visible,
        target.get("attachments") or [],
        home=home,
        message_id=target["id"],
    )
    return True


def _scrub_outbound_content(role: str, content: str, *, home: Path | None = None) -> str:
    """Never let vault secrets appear in assistant/event/system bubbles."""
    if role == "user" or not content:
        return content
    try:
        from autonomous.services import vault as vault_svc

        return vault_svc.redact_secrets_in_text(content, home=home)
    except Exception:
        return content


def create_message(
    bot: str,
    content: str,
    *,
    role: str = "assistant",
    meta: dict[str, Any] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    msg_id = str(uuid.uuid4())
    now = _now()
    meta = dict(meta or {})
    content = _scrub_outbound_content(role, content, home=home)
    with get_db(home) as conn:
        conn.execute(
            """
            INSERT INTO messages(
              id, bot, conversation_id, role, content,
              attachments_json, meta_json, created_at
            ) VALUES (?, ?, 'main', ?, ?, '[]', ?, ?)
            """,
            (msg_id, bot, role, content, json.dumps(meta), now),
        )
    message = {
        "id": msg_id,
        "bot": bot,
        "conversation_id": "main",
        "role": role,
        "content": content,
        "attachments": [],
        "meta": meta,
        "created_at": now,
    }
    BUS.publish("message.created", {"message": message}, bot=bot)
    try:
        from autonomous.services import search as search_svc

        search_svc.index_message(message, home=home)
    except Exception:
        pass
    return message


def create_assistant_placeholder(bot: str, home: Path | None = None) -> dict[str, Any]:
    return create_message(
        bot, "", role="assistant", meta={"streaming": True}, home=home
    )


def find_streaming_assistant(
    bot: str, *, home: Path | None = None
) -> dict[str, Any] | None:
    """Latest assistant bubble still marked streaming (e.g. opened by files_share_image)."""
    bots_svc.get_bot(bot, home=home)
    with get_db(home) as conn:
        rows = conn.execute(
            """
            SELECT * FROM messages
            WHERE bot = ? AND conversation_id = 'main' AND role = 'assistant'
            ORDER BY created_at DESC LIMIT 8
            """,
            (bot,),
        ).fetchall()
    for row in rows:
        msg = _decode(row)
        if (msg.get("meta") or {}).get("streaming"):
            return msg
    return None


def append_attachments(
    bot: str,
    msg_id: str,
    attachments: list[Any],
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    """Append attachment entries to a message and broadcast ``message.updated``."""
    bots_svc.get_bot(bot, home=home)
    extra = [a for a in (attachments or []) if a is not None]
    with get_db(home) as conn:
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND bot = ?",
            (msg_id, bot),
        ).fetchone()
        if not row:
            raise AutonomousError("Message not found", code="not_found")
        current = json.loads(row["attachments_json"] or "[]")
        seen_paths = {
            str(a.get("path") or "")
            for a in current
            if isinstance(a, dict) and a.get("path")
        }
        for att in extra:
            if isinstance(att, dict):
                path = str(att.get("path") or "")
                if path and path in seen_paths:
                    continue
                if path:
                    seen_paths.add(path)
            current.append(att)
        conn.execute(
            "UPDATE messages SET attachments_json = ? WHERE id = ? AND bot = ?",
            (json.dumps(current), msg_id, bot),
        )
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND bot = ?",
            (msg_id, bot),
        ).fetchone()
    message = _decode(row)
    BUS.publish("message.updated", {"message": message}, bot=bot)
    return message


def finalize_streaming_assistants(bot: str, *, home: Path | None = None) -> int:
    """Clear streaming flag on any leftover assistant bubbles (end of run)."""
    n = 0
    with get_db(home) as conn:
        rows = conn.execute(
            """
            SELECT id, content, meta_json FROM messages
            WHERE bot = ? AND role = 'assistant'
            ORDER BY created_at DESC LIMIT 12
            """,
            (bot,),
        ).fetchall()
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        if not meta.get("streaming"):
            continue
        update_message(
            bot,
            row["id"],
            row["content"] or "",
            home=home,
            meta={**meta, "streaming": False},
        )
        n += 1
    return n


def update_message(
    bot: str,
    msg_id: str,
    content: str,
    *,
    home: Path | None = None,
    meta: dict[str, Any] | None = None,
    bump_created_at: bool = False,
) -> dict[str, Any]:
    meta = dict(meta or {})
    role = "assistant"
    try:
        with get_db(home) as conn:
            prev = conn.execute(
                "SELECT role FROM messages WHERE id = ? AND bot = ?",
                (msg_id, bot),
            ).fetchone()
        if prev:
            role = prev["role"] or "assistant"
    except Exception:
        pass
    content = _scrub_outbound_content(role, content, home=home)
    now = _now()
    with get_db(home) as conn:
        if bump_created_at:
            conn.execute(
                """
                UPDATE messages
                SET content = ?, meta_json = ?, created_at = ?
                WHERE id = ? AND bot = ?
                """,
                (content, json.dumps(meta), now, msg_id, bot),
            )
        else:
            conn.execute(
                """
                UPDATE messages
                SET content = ?, meta_json = ?
                WHERE id = ? AND bot = ?
                """,
                (content, json.dumps(meta), msg_id, bot),
            )
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND bot = ?", (msg_id, bot)
        ).fetchone()
    if not row:
        return {
            "id": msg_id,
            "bot": bot,
            "conversation_id": "main",
            "role": "assistant",
            "content": content,
            "attachments": [],
            "meta": meta,
            "created_at": now,
        }
    message = _decode(row)
    BUS.publish("message.updated", {"message": message}, bot=bot)
    try:
        from autonomous.services import search as search_svc

        search_svc.index_message(message, home=home)
    except Exception:
        pass
    return message


_BOT_FILES_RAW_MD = re.compile(
    r"!\[([^\]]*)\]\(/api/v1/bots/[^/\s\)]+/files/raw\?path=([^)]+)\)"
)


def rewrite_assistant_image_urls(bot: str, content: str) -> str:
    """Point pasted ``files/raw`` markdown at *this* bot.

    Models sometimes invent a wrong slug (``b123-b-paint``). Leaving that URL
    as-is 404s; the chat rewriter must also not nest the whole ``/api/...``
    string as ``path=`` under the current bot.
    """
    text = str(content or "")
    if "/files/raw?path=" not in text:
        return text

    def _fix(match: re.Match[str]) -> str:
        alt = match.group(1)
        raw_path = unquote(str(match.group(2) or "").strip())
        if (
            not raw_path
            or ".." in raw_path
            or raw_path.startswith("/api/")
            or raw_path.startswith("api/")
        ):
            return match.group(0)
        return (
            f"![{alt}](/api/v1/bots/{quote(bot, safe='')}/files/raw?"
            f"path={quote(raw_path, safe='/')})"
        )

    return _BOT_FILES_RAW_MD.sub(_fix, text)


def finalize_assistant(
    bot: str,
    msg_id: str,
    content: str,
    *,
    home: Path | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta = dict(meta or {})
    meta["streaming"] = False
    return update_message(
        bot,
        msg_id,
        rewrite_assistant_image_urls(bot, content),
        home=home,
        meta=meta,
    )


def discard_message(
    bot: str,
    msg_id: str,
    *,
    home: Path | None = None,
) -> bool:
    """Delete a message (e.g. empty assistant placeholder) and broadcast ``message.deleted``."""
    bots_svc.get_bot(bot, home=home)
    with get_db(home) as conn:
        cur = conn.execute(
            "DELETE FROM messages WHERE id = ? AND bot = ?",
            (msg_id, bot),
        )
        deleted = cur.rowcount > 0
    if deleted:
        BUS.publish("message.deleted", {"bot": bot, "id": msg_id}, bot=bot)
        try:
            from autonomous.services import search as search_svc

            search_svc.remove_message(msg_id, home=home)
        except Exception:
            pass
    return deleted


def delete_queued_message(
    bot: str,
    msg_id: str,
    *,
    home: Path | None = None,
) -> dict[str, Any]:
    """Remove a still-queued user/webhook bubble so it will never drain."""
    from autonomous.services.errors import NotFound, ValidationError

    bots_svc.get_bot(bot, home=home)
    with get_db(home) as conn:
        row = conn.execute(
            "SELECT id, meta_json FROM messages WHERE id = ? AND bot = ?",
            (msg_id, bot),
        ).fetchone()
    if not row:
        raise NotFound("Message not found", code="message_not_found")
    meta = json.loads(row["meta_json"] or "{}")
    if not meta.get("queued"):
        raise ValidationError(
            "Only queued messages can be cancelled.",
            code="not_queued",
        )
    if not discard_message(bot, msg_id, home=home):
        raise NotFound("Message not found", code="message_not_found")
    return {"ok": True, "message": "queued message deleted"}


def stop_run(bot: str, home: Path | None = None) -> None:
    bots_svc.get_bot(bot, home=home)
    from autonomous.services.agent import get_agent

    backend = str(settings_svc.get("agent_backend", home=home, default="pi") or "pi")
    get_agent(backend, home=home).stop_run(bot, home=home)
    # Finalize any dangling streaming assistant bubbles.
    with get_db(home) as conn:
        rows = conn.execute(
            """
            SELECT id, content, meta_json FROM messages
            WHERE bot = ? AND role = 'assistant'
            ORDER BY created_at DESC LIMIT 5
            """,
            (bot,),
        ).fetchall()
    for row in rows:
        meta = json.loads(row["meta_json"] or "{}")
        if meta.get("streaming"):
            finalize_assistant(
                bot,
                row["id"],
                row["content"] or "⏹ Stopped.",
                home=home,
                meta={**meta, "aborted": True},
            )
            break


_INTERRUPT_TOOL_ERROR = "Session agent interrompue pendant l’attente d’approbation."
_INTERRUPT_CARD = (
    "The agent session was interrupted while waiting for approval. "
    "Click Resume to relaunch the agent."
)
_RESUME_PROMPT = (
    "Continue from where you left off. User approvals already granted "
    "(vault / desk) remain valid — do not ask again unnecessarily."
)


def close_running_tools(
    bot: str,
    *,
    error: str = _INTERRUPT_TOOL_ERROR,
    home: Path | None = None,
    hint_resume: bool | None = None,
) -> int:
    """Mark open tool cards as error (dead Pi mid-tool / run settled without end)."""
    if hint_resume is None:
        hint_resume = error == _INTERRUPT_TOOL_ERROR
    n = 0
    # Long runs emit many grounding notes between a tool start and its end: scan deep.
    for msg in list_messages(bot, limit=400, home=home):
        meta = dict(msg.get("meta") or {})
        if meta.get("kind") != "tool" or meta.get("status") != "running":
            continue
        meta["status"] = "error"
        meta["error"] = error
        content = msg.get("content") or ""
        lines = [
            "status: error" if line.startswith("status:") else line
            for line in content.split("\n")
        ]
        if error not in content:
            lines.append("---")
            lines.append(error)
            if hint_resume:
                lines.append("Utilise le bouton Reprendre dans le chat.")
        update_message(bot, msg["id"], "\n".join(lines), home=home, meta=meta)
        n += 1
    return n


def post_agent_interrupted(
    bot: str,
    *,
    reason: str = "",
    home: Path | None = None,
) -> dict[str, Any] | None:
    """Chat card with a Reprendre button. Dedupes while one is still pending."""
    for msg in reversed(list_messages(bot, limit=40, home=home)):
        meta = msg.get("meta") or {}
        if (
            msg.get("role") == "event"
            and meta.get("kind") == "agent_interrupted"
            and meta.get("state") == "pending"
        ):
            return msg
    content = (reason or "").strip() or _INTERRUPT_CARD
    return create_message(
        bot,
        content,
        role="event",
        meta={
            "kind": "agent_interrupted",
            "state": "pending",
            "can_resume": True,
        },
        home=home,
    )


def mark_interrupted_after_wait(bot: str, *, home: Path | None = None) -> None:
    """User resolved vault/desk but Pi session is dead → idle then auto-resume.

    Does not leave a manual Resume card: the system must continue without an
    open browser. Falls back to a Resume card only if auto-retry cannot start.
    """
    bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
    close_running_tools(bot, home=home, hint_resume=False)
    try:
        drained = bool(drain_queued_user_messages(bot, home=home))
    except Exception:
        drained = False
        log.exception("mark_interrupted: drain failed for %s", bot)
    if drained:
        return
    try:
        out = retry_unprocessed(bot, home=home)
        if (out or {}).get("action") in ("resumed", "drained"):
            return
    except Exception:
        log.exception("mark_interrupted: auto-retry failed for %s", bot)
    post_agent_interrupted(bot, home=home)


def _mark_resume_cards(bot: str, *, state: str, home: Path | None = None) -> int:
    n = 0
    label = (
        "Reprise lancée."
        if state == "resumed"
        else "Carte reprise ignorée."
    )
    for msg in list_messages(bot, limit=80, home=home):
        meta = dict(msg.get("meta") or {})
        if (
            msg.get("role") == "event"
            and meta.get("kind") == "agent_interrupted"
            and meta.get("state") == "pending"
        ):
            meta["state"] = state
            meta["can_resume"] = False
            update_message(bot, msg["id"], label, home=home, meta=meta)
            n += 1
    return n


def resume_run(bot: str, home: Path | None = None) -> dict[str, Any]:
    """Restart the agent after an interrupted wait (no new user bubble).

    Ownership: ``autonomous.services.agent.recovery`` (thin chat wrapper).
    """
    from autonomous.services.agent.recovery import resume_run as _agent_resume

    return _agent_resume(bot, home=home)


_ABORT_ASSISTANT_MARKERS = (
    "⏹ Stopped.",
    "⏹ Stopped",
    "This operation was aborted",
)


def _assistant_turn_looks_failed(msg: dict[str, Any]) -> bool:
    meta = msg.get("meta") or {}
    if meta.get("streaming") or meta.get("aborted") or meta.get("error"):
        return True
    content = (msg.get("content") or "").strip()
    if not content:
        return True
    if content.startswith("⚠️"):
        return True
    if content in _ABORT_ASSISTANT_MARKERS:
        return True
    return False


def unfinished_user_turn(
    bot: str, *, home: Path | None = None
) -> dict[str, Any] | None:
    """Last user bubble whose turn never got a successful assistant reply."""
    msgs = list_messages(bot, limit=80, home=home)
    last_user: dict[str, Any] | None = None
    last_user_i = -1
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.get("role") != "user":
            continue
        if (m.get("meta") or {}).get("hidden_prompt"):
            continue
        if (m.get("meta") or {}).get("queued"):
            continue
        last_user = m
        last_user_i = i
        break
    if last_user is None:
        return None
    saw_ok, tool_after = _assistant_and_trailing_tools(msgs[last_user_i + 1 :])
    if tool_after:
        # Preamble bubble, then tools — the turn is still open (a long
        # vm_terminal_exec killed by the watchdog must be resumed).
        return last_user
    if saw_ok:
        return None
    return last_user


def _assistant_and_trailing_tools(msgs: list[dict[str, Any]]) -> tuple[bool, bool]:
    """(saw a successful assistant reply, a tool card follows that reply)."""
    saw_ok = False
    tool_after = False
    for m in msgs:
        role = m.get("role")
        if role == "user":
            break
        if role == "assistant":
            if _assistant_turn_looks_failed(m):
                continue
            saw_ok = True
            tool_after = False
            continue
        meta = m.get("meta") or {}
        if role == "event" and meta.get("kind") == "tool" and saw_ok:
            tool_after = True
    return saw_ok, tool_after


def turn_ended_on_tool(bot: str, *, home: Path | None = None) -> dict[str, Any] | None:
    """User turn whose last successful reply is followed by tool cards and no close."""
    user = unfinished_user_turn(bot, home=home)
    if user is None:
        return None
    msgs = list_messages(bot, limit=80, home=home)
    last_user_i = -1
    for i, m in enumerate(msgs):
        if m.get("id") == user.get("id"):
            last_user_i = i
            break
    if last_user_i < 0:
        return None
    _, tool_after = _assistant_and_trailing_tools(msgs[last_user_i + 1 :])
    return user if tool_after else None


_USER_STOP_MARKERS = (
    "⏹ Stopped.",
    "⏹ Stopped",
)


def _assistant_failure_is_user_stop(msg: dict[str, Any]) -> bool:
    """True when the user (or GUARD:STOP) ended the turn on purpose."""
    meta = msg.get("meta") or {}
    # Composer interrupt to drain a new message — not an infra failure to retry.
    if meta.get("kind") == "user_queue_interrupt":
        return True
    content = (msg.get("content") or "").strip()
    if content in _USER_STOP_MARKERS or content.startswith("⏹ Stopped"):
        return True
    if "GUARD:STOP" in content:
        return True
    err = str(meta.get("error") or "")
    if "GUARD:STOP" in err:
        return True
    if "Traitement stoppé pour traiter une nouvelle consigne" in content:
        return True
    return False


_PERMANENT_LLM_MARKERS = (
    "is not loaded",
    "not loaded",
    "model not found",
    "model_not_found",
    "model_not_served",
    "unknown model",
    "invalid model",
    "no such model",
    "does not exist",
    "connection refused",
    "errno 111",
    "name or service not known",
    "nodename nor servname",
    "failed to resolve",
    "getaddrinfo failed",
    "no route to host",
    "network is unreachable",
)


def _llm_failure_is_permanent(blob: str) -> bool:
    """True when retrying cannot succeed until the human changes LLM config."""
    text = (blob or "").lower()
    return any(marker in text for marker in _PERMANENT_LLM_MARKERS)


def _assistant_failure_is_retryable(msg: dict[str, Any]) -> bool:
    """Recoverable infra/LLM failures — not a deliberate user stop."""
    if _assistant_failure_is_user_stop(msg):
        return False
    meta = msg.get("meta") or {}
    content = (msg.get("content") or "").strip()
    err = str(meta.get("error") or "")
    blob = f"{content}\n{err}".lower()
    if _llm_failure_is_permanent(blob):
        return False
    if content.startswith("⚠️") or meta.get("error") or meta.get("aborted"):
        # Provider / RPC / abort leftovers — retry. Explicit user Stop excluded above.
        if "this operation was aborted" in blob and "guard:stop" not in blob:
            # Soft abort without a stop marker: still retryable (hung tool, etc.).
            return True
        return True
    if not content:
        return True
    return False


def retryable_failed_turn(
    bot: str, *, home: Path | None = None
) -> dict[str, Any] | None:
    """Unfinished user turn whose last failure looks recoverable (timeout, ⚠️, …).

    Returns the user message when the server should auto-``retry_unprocessed``.
    Skips deliberate stops (⏹ Stopped / GUARD:STOP) and permanent LLM
    failures (missing model, connection refused, DNS).
    """
    user = unfinished_user_turn(bot, home=home)
    if user is None:
        return None
    msgs = list_messages(bot, limit=80, home=home)
    last_user_i = -1
    for i, m in enumerate(msgs):
        if m.get("id") == user.get("id"):
            last_user_i = i
            break
    if last_user_i < 0:
        return user
    for m in msgs[last_user_i + 1 :]:
        if m.get("role") == "user":
            break
        if m.get("role") != "assistant":
            continue
        if _assistant_failure_is_user_stop(m):
            return None
        if _assistant_turn_looks_failed(m):
            if not _assistant_failure_is_retryable(m):
                return None
            continue
        return None
    return user


def pending_resume_card(bot: str, *, home: Path | None = None) -> dict[str, Any] | None:
    for msg in reversed(list_messages(bot, limit=40, home=home)):
        meta = msg.get("meta") or {}
        if (
            msg.get("role") == "event"
            and meta.get("kind") == "agent_interrupted"
            and meta.get("state") == "pending"
        ):
            return msg
    return None


def retry_unprocessed(bot: str, *, home: Path | None = None) -> dict[str, Any]:
    """Relaunch unfinished work without wiping chat or rotating the Pi session.

    Ownership: ``autonomous.services.agent.recovery.reconcile_bot`` (thin wrapper).
    """
    from autonomous.services.agent.recovery import retry_unprocessed as _agent_retry

    return _agent_retry(bot, home=home)


def clear_messages(bot: str, home: Path | None = None) -> int:
    bots_svc.get_bot(bot, home=home)
    # Drop live Pi process, wipe transcripts, rotate id — UI + Pi context stay aligned.
    from autonomous.services.pi_rpc import purge_pi_sessions

    MANAGER.stop(bot)
    purge_pi_sessions(bot, home=home)
    try:
        from autonomous.services import llm_turns as llm_turns_svc

        llm_turns_svc.purge_turn_files(bot, home=home)
    except Exception:
        pass
    new_id = new_session_id(bot)
    bots_svc.patch_bot(bot, {"pi_session_id": new_id, "status": "idle"}, home=home)
    with get_db(home) as conn:
        cur = conn.execute("DELETE FROM messages WHERE bot = ?", (bot,))
        deleted = cur.rowcount
    try:
        bots_svc.reset_token_usage(bot, home=home)
    except Exception:
        pass
    try:
        from autonomous.services import search as search_svc

        search_svc.clear_bot_index(bot, home=home)
    except Exception:
        pass
    BUS.publish("message.cleared", {"bot": bot, "deleted": deleted}, bot=bot)
    return deleted


def _checkpoint_from_chat(bot: str, *, home: Path | None = None) -> str:
    """Build a short agent-session seed from durable chat (user + last assistants)."""
    with get_db(home) as conn:
        rows = conn.execute(
            """
            SELECT role, content, created_at FROM messages
            WHERE bot = ? AND conversation_id = 'main'
              AND role IN ('user', 'assistant')
            ORDER BY created_at ASC
            """,
            (bot,),
        ).fetchall()
    users: list[str] = []
    assistants: list[str] = []
    for row in rows:
        text = (row["content"] or "").strip()
        if not text or text.startswith("⚠️"):
            continue
        if row["role"] == "user":
            users.append(text[:800])
        else:
            assistants.append(text[:1200])
    recent = assistants[-8:]
    lines = [
        "[restored session checkpoint]",
        "The chat thread was preserved. Agent JSONL was rotated after a failed "
        "compaction / oversized context. Continue the task from this checkpoint.",
        "",
        "## User instructions (chronological)",
    ]
    if users:
        for i, u in enumerate(users, 1):
            lines.append(f"{i}. {u}")
    else:
        lines.append("(none found in chat)")
    lines.append("")
    lines.append("## Recent assistant progress")
    if recent:
        for block in recent:
            lines.append(f"- {block}")
    else:
        lines.append("(none)")
    lines.append("")
    lines.append("Do not repeat this checkpoint. Resume the work with tools.")
    return "\n".join(lines)


def reset_agent_session(
    bot: str,
    *,
    home: Path | None = None,
    seed_from_chat: bool = True,
) -> dict[str, Any]:
    """Rotate the agent JSONL session **without** deleting chat messages.

    Use when compaction fails and the context is stuck oversized: the visible
    thread stays; a new session is seeded from chat so the model can continue.
    Old session files are renamed ``*.bak`` (not deleted) for forensic restore.
    """
    from autonomous.paths import bot_pi_dir
    from autonomous.services.agent_runtime.session_store import SessionStore

    bots_svc.get_bot(bot, home=home)
    MANAGER.stop(bot)
    sessions = bot_pi_dir(bot, home) / "sessions"
    backed = 0
    if sessions.is_dir():
        for path in list(sessions.iterdir()):
            if not path.is_file():
                continue
            if path.name.endswith(".bak") or path.name.endswith(".tmp"):
                continue
            bak = path.with_name(path.name + ".bak")
            try:
                if bak.exists():
                    bak.unlink()
                path.rename(bak)
                backed += 1
            except OSError as exc:
                log.warning("Could not backup session %s: %s", path, exc)
                try:
                    path.unlink()
                except OSError:
                    pass
    try:
        from autonomous.services import llm_turns as llm_turns_svc

        llm_turns_svc.purge_turn_files(bot, home=home)
    except Exception:
        pass
    new_id = new_session_id(bot)
    bots_svc.patch_bot(bot, {"pi_session_id": new_id, "status": "idle"}, home=home)
    seeded = False
    if seed_from_chat:
        checkpoint = _checkpoint_from_chat(bot, home=home)
        store = SessionStore(bot, new_id, home=home)
        store.replace_messages(
            [
                {"role": "user", "content": checkpoint},
                {
                    "role": "assistant",
                    "content": "Understood. I will continue from the checkpoint.",
                },
            ]
        )
        seeded = True
    notice = create_message(
        bot,
        "Session agent réinitialisée — la conversation a été conservée.",
        role="system",
        meta={"kind": "session_reset", "status": "done", "seeded": seeded},
        home=home,
    )
    BUS.publish(
        "agent.session_reset",
        {"bot": bot, "pi_session_id": new_id, "backed_up": backed, "seeded": seeded},
        bot=bot,
    )
    return {
        "ok": True,
        "pi_session_id": new_id,
        "backed_up": backed,
        "seeded": seeded,
        "notice_id": notice.get("id"),
    }
