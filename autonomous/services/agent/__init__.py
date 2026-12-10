"""Agent runtime package (Pi RPC streaming + NullAgent).

Public façade — prefer importing from here so callers stay stable while the
internals stay split across ``slot`` / ``guard`` / ``lifecycle`` / ``recovery``.
"""

from __future__ import annotations

from autonomous.services.agent.compaction import (
    compaction_card_reuse_id,
    compaction_notice,
)
from autonomous.services.agent.context import RunContext
from autonomous.services.agent.guard.gate import (
    _GUARD_CONTINUE_STEER,
    _GUARD_GATE_RETRY_STEER,
    _GUARD_GATE_RUN_PROMPT,
    _GUARD_RESUME_PROMPT,
    _arm_guard_gate_run_mode,
    _block_tools_for_guard_gate,
    _clear_pending_guard_gate,
    _guard_gate_run_mode,
    _guard_resume_prompt_for,
    _kick_guard_gate_run,
    _kick_guard_resume_run,
    _open_deferred_review,
    _pending_guard_gate,
    _pending_guard_gate_lock,
    _pop_pending_guard_gate,
    _queue_guard_gate_followup,
    _queue_pending_guard_gate,
    _release_guard_gate,
    _remember_done_shell,
    _resolve_action_limit,
    _resolve_review_every,
    _review_milestone_already_posted,
    _steer_progress_review,
    _take_guard_gate_run_mode,
    _wants_guard_continue,
    _wants_guard_stop,
    _wants_guard_token,
)
from autonomous.services.agent.guard.phase import GuardPhase, RunPhase
from autonomous.services.agent.guard.persist import (
    clear_guard_phase,
    load_guard_phase,
    save_guard_phase,
)
from autonomous.services.agent.lifecycle import (
    AgentBackend,
    NullAgent,
    PiAgent,
    _is_already_processing_error,
    _sweep_tools_later,
    get_agent,
)
from autonomous.services.agent.recovery import (
    _RESTART_TOOL_ERROR,
    _kick_retryable_failure_run,
    reconcile_bot,
    recover_silent_busy_runs,
    recover_stale_runs,
    resume_run,
    retry_unprocessed,
    soft_cleanup_bot,
)
from autonomous.services.agent.slot import (
    _ACTIVE_LOCK,
    _ACTIVE_RUNS,
    _LAST_PROGRESS,
    _LAST_SILENT_RETRY,
    _PROGRESS_LOCK,
    _SILENT_ABORT,
    _SILENT_ABORT_LOCK,
    _SILENT_BUSY_COOLDOWN_SEC,
    _is_abort_placeholder,
    _owns_run,
    _register_run,
    _release_run,
    clear_active_run,
    consume_silent_abort,
    mark_silent_abort,
    run_in_progress,
    touch_run_progress,
)
from autonomous.services.agent.steers import (
    _APPROACH_EXEMPT_TOOLS,
    _APPROACH_LAST_AT,
    _APPROACH_LAST_STEER,
    _APPROACH_SWITCH_AT,
    _APPROACH_SWITCH_STEER,
    _MID_RUN_STEER_PREFIX,
    _SECRET_REFORMULATE_MAX,
    _SECRET_REFORMULATE_STEER,
    _approach_steer_for,
    _kick_secret_reformulate_run,
    _maybe_reformulate_secret_leak,
    _pending_secret_reformulate,
    _secret_reformulate_counts,
    onboarding_memory_should_abort,
    steer_mid_run,
)
from autonomous.services.agent.tools_ui import (
    _HIDDEN_TOOL_CARDS,
    _POINTER_TOOLS,
    _SHARE_IMG_MD,
    _as_int,
    _extract_share_image_markdown,
    _find_running_tool_msg,
    _format_tool_card,
    _mcp_image_markdowns,
    _message_text,
    _not_ready_text,
    _pointer_fields,
    _screenshot_fields,
    _tool_result_details,
    _tool_result_text,
    _tool_timed_out,
)
from autonomous.services.agent.waits import (
    abort_streaming_assistants,
    has_pending_human_wait,
    list_pending_human_waits,
    list_pending_human_waits_for_bot,
)

__all__ = [
    "AgentBackend",
    "GuardPhase",
    "NullAgent",
    "PiAgent",
    "RunContext",
    "RunPhase",
    "abort_streaming_assistants",
    "clear_active_run",
    "clear_guard_phase",
    "compaction_card_reuse_id",
    "compaction_notice",
    "consume_silent_abort",
    "get_agent",
    "has_pending_human_wait",
    "list_pending_human_waits",
    "list_pending_human_waits_for_bot",
    "load_guard_phase",
    "mark_silent_abort",
    "reconcile_bot",
    "recover_silent_busy_runs",
    "recover_stale_runs",
    "resume_run",
    "retry_unprocessed",
    "run_in_progress",
    "save_guard_phase",
    "soft_cleanup_bot",
    "steer_mid_run",
    "touch_run_progress",
]
