from __future__ import annotations

from typing import Any

def compaction_notice(record: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Chat line for a Pi compaction event. None when the record is unrelated.

    The full summary stays inside the session. The thread only records that
    a summary started, finished, or failed, plus token counts. Compaction is
    not user-cancellable — a stale ``aborted`` flag is treated as failure.
    """
    rtype = record.get("type")
    if rtype not in ("compaction_start", "compaction_end"):
        return None
    reason = str(record.get("reason") or "").strip()
    if rtype == "compaction_start":
        return (
            "L'agent résume la conversation…",
            {"kind": "compaction", "status": "running", "reason": reason},
        )
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    aborted = bool(record.get("aborted"))
    error = str(record.get("errorMessage") or "").strip()
    # Compaction is not cancellable. Stale ``aborted`` events (soft interrupt
    # while summarizing) are shown as failures, not cancellations.
    if aborted or error:
        status = "error"
        text = "Le résumé de la conversation a échoué."
        if aborted and not error:
            error = "compaction interrupted"
    else:
        status = "done"
        text = "L'agent a résumé la conversation."
    meta: dict[str, Any] = {
        "kind": "compaction",
        "status": status,
        "reason": reason,
    }
    for src, key in (
        ("tokensBefore", "tokens_before"),
        ("estimatedTokensAfter", "tokens_after"),
    ):
        value = result.get(src)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        meta[key] = int(value)
    if error:
        meta["error"] = error[:500]
        err_l = error.lower()
        if (
            "chunked compaction recovery" in err_l
            or "lowering the thinking" in err_l
            or "réflexion" in err_l
        ):
            meta["hint"] = "lower_thinking"
    details = result.get("details") if isinstance(result.get("details"), dict) else {}
    passes = details.get("passes")
    if isinstance(passes, bool) or not isinstance(passes, (int, float)):
        passes = None
    elif int(passes) > 1:
        meta["passes"] = int(passes)
        meta["chunked"] = True
    if details.get("chunked") or details.get("recovery"):
        meta["chunked"] = True
    return text, meta

def compaction_card_reuse_id(messages: list[dict[str, Any]]) -> str | None:
    """Reuse one compaction card across threshold→overflow failure storms.

    Walk newest→oldest. If the latest compaction card is still open (running)
    or failed/aborted, keep updating that same row instead of stacking cards.
    A successful ``done`` card starts a fresh cycle next time.
    """
    for msg in reversed(messages):
        meta = msg.get("meta") if isinstance(msg.get("meta"), dict) else {}
        if meta.get("kind") != "compaction":
            continue
        status = str(meta.get("status") or "")
        if status in ("error", "aborted", "running"):
            mid = msg.get("id")
            return str(mid) if mid else None
        return None
    return None
