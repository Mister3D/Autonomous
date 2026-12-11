"""Per-bot tool / wall budgets → specialised continue card (never auto_approve)."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from autonomous.paths import bot_dir
from autonomous.services import bots as bots_svc
from autonomous.services import chat as chat_svc
from autonomous.services.errors import NotFound, ValidationError
from autonomous.services.events import BUS

log = logging.getLogger("autonomous.run_budgets")

_KIND = "budget_continue"
_STATE_NAME = "budget_state.json"
_wall_timers: dict[str, threading.Timer] = {}
_wall_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_path(bot: str, *, home: Path | None) -> Path:
    return bot_dir(bot, home) / _STATE_NAME


def load_state(bot: str, *, home: Path | None = None) -> dict[str, Any]:
    path = _state_path(bot, home=home)
    if not path.is_file():
        return {"tool_floor": 0, "wall_anchor": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"tool_floor": 0, "wall_anchor": None}
    if not isinstance(data, dict):
        return {"tool_floor": 0, "wall_anchor": None}
    return {
        "tool_floor": max(0, int(data.get("tool_floor") or 0)),
        "wall_anchor": data.get("wall_anchor") or None,
    }


def save_state(
    bot: str,
    *,
    tool_floor: int | None = None,
    wall_anchor: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    cur = load_state(bot, home=home)
    if tool_floor is not None:
        cur["tool_floor"] = max(0, int(tool_floor))
    if wall_anchor is not None:
        cur["wall_anchor"] = wall_anchor or None
    path = _state_path(bot, home=home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cur, ensure_ascii=False) + "\n", encoding="utf-8")
    return cur


def clear_state(bot: str, *, home: Path | None = None) -> None:
    path = _state_path(bot, home=home)
    try:
        path.unlink(missing_ok=True)
    except Exception:
        pass
    cancel_wall_timer(bot)


def normalize_limit(raw: Any) -> int:
    """0 / None / '' → unlimited (0). Negative → 0."""
    if raw is None or raw == "":
        return 0
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 0
    return max(0, n)


def bot_limits(bot: str, *, home: Path | None = None) -> tuple[int, int]:
    row = bots_svc.get_bot(bot, home=home)
    return (
        normalize_limit(row.get("max_tool_calls")),
        normalize_limit(row.get("max_wall_s")),
    )


def ensure_wall_anchor(bot: str, *, home: Path | None = None) -> str:
    st = load_state(bot, home=home)
    if st.get("wall_anchor"):
        return str(st["wall_anchor"])
    anchor = _now()
    save_state(bot, wall_anchor=anchor, home=home)
    return anchor


def tools_used(action_count: int, bot: str, *, home: Path | None = None) -> int:
    floor = int(load_state(bot, home=home).get("tool_floor") or 0)
    return max(0, int(action_count) - floor)


def wall_elapsed_s(bot: str, *, home: Path | None = None) -> float:
    anchor = load_state(bot, home=home).get("wall_anchor")
    if not anchor:
        return 0.0
    try:
        t0 = datetime.fromisoformat(str(anchor).replace("Z", "+00:00"))
    except Exception:
        return 0.0
    if t0.tzinfo is None:
        t0 = t0.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - t0).total_seconds())


def pending_card(bot: str, *, home: Path | None = None) -> dict[str, Any] | None:
    for msg in reversed(chat_svc.list_messages(bot, limit=40, home=home)):
        meta = msg.get("meta") or {}
        if (
            msg.get("role") == "event"
            and meta.get("kind") == _KIND
            and meta.get("state") == "pending"
        ):
            return msg
    return None


def cancel_wall_timer(bot: str) -> None:
    with _wall_lock:
        t = _wall_timers.pop(bot, None)
    if t is not None:
        try:
            t.cancel()
        except Exception:
            pass


def schedule_wall_timer(bot: str, *, home: Path | None = None) -> None:
    """Arm a one-shot timer for the remaining wall budget (if any)."""
    cancel_wall_timer(bot)
    _max_tools, max_wall = bot_limits(bot, home=home)
    if max_wall <= 0:
        return
    ensure_wall_anchor(bot, home=home)
    remaining = float(max_wall) - wall_elapsed_s(bot, home=home)
    if remaining <= 0:
        # Fire soon on the agent thread via trip check.
        delay = 0.2
    else:
        delay = remaining + 0.05

    def _fire() -> None:
        with _wall_lock:
            _wall_timers.pop(bot, None)
        try:
            trip_if_over(
                bot,
                action_count=None,
                home=home,
                reason_hint="wall",
            )
        except Exception:
            log.exception("budget wall timer for %s", bot)

    timer = threading.Timer(delay, _fire)
    timer.daemon = True
    with _wall_lock:
        _wall_timers[bot] = timer
    timer.start()


def check_over(
    bot: str,
    *,
    action_count: int,
    home: Path | None = None,
) -> str | None:
    """Return ``tools`` / ``wall`` when over budget, else None."""
    max_tools, max_wall = bot_limits(bot, home=home)
    if max_tools <= 0 and max_wall <= 0:
        return None
    if pending_card(bot, home=home):
        return None
    if max_tools > 0 and tools_used(action_count, bot, home=home) > max_tools:
        return "tools"
    if max_wall > 0:
        ensure_wall_anchor(bot, home=home)
        if wall_elapsed_s(bot, home=home) >= float(max_wall):
            return "wall"
    return None


def trip_budget(
    bot: str,
    *,
    reason: str,
    action_count: int,
    home: Path | None = None,
) -> dict[str, Any] | None:
    """Abort the run and post the continue card. Never auto-approved."""
    if pending_card(bot, home=home):
        return pending_card(bot, home=home)

    max_tools, max_wall = bot_limits(bot, home=home)
    used = tools_used(action_count, bot, home=home)
    elapsed = int(wall_elapsed_s(bot, home=home))
    if reason == "tools":
        title = "Limite d’outils atteinte"
        detail = (
            f"Ce bot a utilisé {used} outil(s) (plafond {max_tools}). "
            "Continuer avec un nouveau quota, ou arrêter ?"
        )
    else:
        title = "Limite de temps atteinte"
        detail = (
            f"Ce bot tourne depuis {elapsed}s (plafond {max_wall}s). "
            "Continuer avec un nouveau quota, ou arrêter ?"
        )

    cancel_wall_timer(bot)
    try:
        from autonomous.services.pi_rpc import MANAGER

        MANAGER.abort(bot)
    except Exception:
        log.exception("budget abort for %s", bot)

    msg = chat_svc.create_message(
        bot,
        f"{title} — {detail}",
        role="event",
        meta={
            "kind": _KIND,
            "state": "pending",
            "reason": reason,
            "title": title,
            "detail": detail,
            "max_tool_calls": max_tools,
            "max_wall_s": max_wall,
            "tools_used": used,
            "wall_s": elapsed,
            "action_count": int(action_count),
        },
        home=home,
    )
    try:
        bots_svc.patch_bot(bot, {"status": "waiting"}, home=home)
    except Exception:
        pass
    BUS.publish(
        "notification",
        {"kind": "budget.continue", "bot": bot, "message_id": msg["id"], "reason": reason},
        bot=bot,
    )
    BUS.publish("budget.continue", {"message": msg}, bot=bot)
    return msg


def trip_if_over(
    bot: str,
    *,
    action_count: int | None,
    home: Path | None = None,
    reason_hint: str | None = None,
) -> bool:
    """Check + trip. ``action_count=None`` → recount from chat."""
    # Wall timer must not open a continue card after the agent already settled.
    try:
        from autonomous.services.agent.slot import run_in_progress

        if not run_in_progress(bot):
            cancel_wall_timer(bot)
            return False
    except Exception:
        log.exception("budget run_in_progress check for %s", bot)
    if action_count is None:
        action_count = chat_svc.count_tools_since_last_user(bot, home=home)
    reason = check_over(bot, action_count=action_count, home=home)
    if reason_hint and reason is None and reason_hint == "wall":
        # Timer fired: re-check wall only.
        _mt, max_wall = bot_limits(bot, home=home)
        if max_wall > 0 and wall_elapsed_s(bot, home=home) >= float(max_wall):
            if not pending_card(bot, home=home):
                reason = "wall"
    if not reason:
        return False
    try:
        from autonomous.services.agent.slot import clear_active_run

        clear_active_run(bot)
    except Exception:
        log.exception("budget trip clear run for %s", bot)
    try:
        chat_svc.close_running_tools(
            bot,
            error="Budget atteint — en attente de continuer / arrêter.",
            home=home,
        )
    except Exception:
        pass
    trip_budget(bot, reason=reason, action_count=action_count, home=home)
    return True


def on_task_start(bot: str, *, home: Path | None = None, resume: bool = False) -> None:
    """New user task clears floors; budget-continue resume keeps them / resets window."""
    if resume:
        # New window from now / current tool count.
        count = chat_svc.count_tools_since_last_user(bot, home=home)
        save_state(bot, tool_floor=count, wall_anchor=_now(), home=home)
    else:
        clear_state(bot, home=home)
        ensure_wall_anchor(bot, home=home)
    schedule_wall_timer(bot, home=home)


def dismiss_pending_card(
    bot: str,
    *,
    home: Path | None = None,
    state: str = "done",
    content: str | None = None,
) -> dict[str, Any] | None:
    """Close a pending continue card without resuming (run already finished)."""
    card = pending_card(bot, home=home)
    if not card:
        return None
    meta = dict(card.get("meta") or {})
    meta["state"] = state
    body = content or (
        "Budget : le bot a déjà terminé — pas besoin de prolonger."
        if state == "done"
        else "Budget : arrêté."
    )
    chat_svc.update_message(bot, card["id"], body, home=home, meta=meta)
    cancel_wall_timer(bot)
    try:
        if (bots_svc.get_bot(bot, home=home).get("status") or "") == "waiting":
            bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
    except Exception:
        pass
    BUS.publish(
        "budget.continue",
        {"resolved": {"ok": True, "action": state, "message_id": card["id"]}},
        bot=bot,
    )
    return card


def on_task_end(
    bot: str,
    *,
    home: Path | None = None,
    budget_tripped: bool = False,
) -> None:
    """Run settled — stop the wall clock.

    If the agent finished normally, a pending continue card is stale (the wall
    timer used to fire after idle and re-open « Continuer / Arrêter »). Keep the
    card only when this run was aborted by the budget trip itself.
    """
    cancel_wall_timer(bot)
    if budget_tripped:
        return
    dismiss_pending_card(bot, home=home, state="done")


def resolve(
    bot: str,
    *,
    action: str,
    home: Path | None = None,
) -> dict[str, Any]:
    """Human / Cursor API only. ``continue`` | ``stop``. Never called by auto_approve."""
    act = (action or "").strip().lower()
    if act in ("continue", "approve", "yes"):
        act = "continue"
    elif act in ("stop", "deny", "refuse", "no"):
        act = "stop"
    else:
        raise ValidationError("action must be continue|stop", code="budget_action")

    card = pending_card(bot, home=home)
    if not card:
        raise NotFound("No pending budget continue card", code="budget_none")

    meta = dict(card.get("meta") or {})
    if act == "stop":
        meta["state"] = "stopped"
        chat_svc.update_message(
            bot,
            card["id"],
            "Budget : arrêté.",
            home=home,
            meta=meta,
        )
        cancel_wall_timer(bot)
        try:
            bots_svc.patch_bot(bot, {"status": "idle"}, home=home)
        except Exception:
            pass
        out = {"ok": True, "action": "stop", "message_id": card["id"]}
        BUS.publish("budget.continue", {"resolved": out}, bot=bot)
        return out

    # continue — new quota window, resume agent
    meta["state"] = "continued"
    chat_svc.update_message(
        bot,
        card["id"],
        "Budget : on continue.",
        home=home,
        meta=meta,
    )
    on_task_start(bot, home=home, resume=True)
    prompt = (
        "HOST — run budget extended by the user. Continue the task from where "
        "you left off. Do not restart from scratch. Tools aborted when the "
        "budget tripped DID NOT RUN — resume from the first missing result."
    )
    try:
        from autonomous.services import settings as settings_svc
        from autonomous.services.agent.lifecycle import get_agent

        def _kick() -> None:
            time.sleep(0.35)
            try:
                get_agent(
                    str(
                        settings_svc.get("agent_backend", home=home, default="pi")
                        or "pi"
                    ),
                    home=home,
                ).start_run(bot, prompt, home=home)
            except Exception:
                log.exception("budget continue resume for %s", bot)

        threading.Thread(target=_kick, name=f"budget-resume-{bot}", daemon=True).start()
    except Exception:
        log.exception("budget continue schedule for %s", bot)
    out = {"ok": True, "action": "continue", "message_id": card["id"]}
    BUS.publish("budget.continue", {"resolved": out}, bot=bot)
    return out


def list_pending_for_bot(bot: str, *, home: Path | None = None) -> list[dict[str, Any]]:
    card = pending_card(bot, home=home)
    if not card:
        return []
    meta = card.get("meta") or {}
    return [
        {
            "id": card["id"],
            "bot": bot,
            "title": meta.get("title") or "Budget",
            "prompt": meta.get("detail") or card.get("content") or "",
            "reason": meta.get("reason"),
            "state": "pending",
            "created_at": card.get("created_at") or "",
        }
    ]
