# Built-in agent runtime

**Status**: in place (chat streaming, tools, sessions, compaction — no Pi process)  
**Key files**: `autonomous/services/agent_runtime/` (loop, tools, session JSONL, compaction, web search), `autonomous/services/pi_rpc.py` (session table the rest of the host still calls), `autonomous/services/agent/` (run lifecycle, guard, steers), `autonomous/pi_extensions/*.ts` (tool **descriptions** only — not executed)  
**Last updated**: 2026-12-23 (end-of-turn YES/NO goal check)

The chat agent no longer spawns `pi` or loads `@earendil-works/pi-coding-agent`. Product behaviour of the thread (bubbles, tool groups, guard, steers, thinking, stop, queue) is unchanged and still described in detail in [pi-agent.md](./pi-agent.md) where that note talks about the UI. This note is the runtime.

## User behaviour

- One session per bot, durable JSONL at `data/bots/<name>/pi/sessions/<session id>.jsonl` (same folder the old Pi transcripts used, so clear-history and secret scrub still hit it).
- Web messages become a user turn. Assistant tokens stream as `message.delta`. Stop aborts the in-flight HTTP call to the model and any tool request. A 90 s post-tools stall watch aborts only when the runtime went silent **after** tools finished and no tool is in flight. A blocking human card (`ask_clarify`, vault, approval, desk) is a wait, not a stall — do not abort and do not post « Le modèle a été interrompu… ».
- When the model ends a turn with no tool calls, the runtime asks the same model a hidden **GOAL CHECK**: answer exactly `YES` or `NO` — is the user's objective reached? `YES` (or an unreadable / failed check) settles the turn. `NO` appends a HOST continue steer and keeps the same turn going, tools allowed. The YES/NO text is not a chat bubble. The check is skipped on Stop, provider error, `GUARD:CONTINUE` / `GUARD:STOP`, a pending human card, or a pending run-budget card. At most **4** continues per user turn, then the turn settles even if the last check was `NO`.
- Thinking levels (`off` · `minimal` · `low` · `medium` · `high` · `xhigh` · `max`) are sent on the **next** provider request (`reasoning_effort`, or `enable_thinking: false` when off). A provider that rejects those fields is retried once without them. The session file and the system prefix are not rewritten.
- Mid-run steers (guard, approach, peer mail) queue on the in-process session until the next model call. Several steers that land during one tool wave are **merged into a single user message** (priority: chat-shot / surface / hop → look → key/click/shell) before `_complete` — not N stacked user turns. The human composer still queues; it does not steer.
- A look/ground ceiling (default 40, shared with pointer-shell calls) aborts the run. That total survives host follow-ups in the same task (finish-after-abort, guard resume, desk resume, secret reformulation). The next user, webhook, or cron message clears it. After the ceiling, `vm_look` / `vm_ground` are refused instead of run. A failed look/ground steer names `vm_key` / `vm_type` / `vm_drag` / `vm_click` and one screenshot. Soft-gates (same 4 / 6 family): look, `vm_key`, `vm_click`, and pointer-synthesis shells — cleared only by typed text or a real (non-micro, non-duplicate) `vm_drag`. After a ground→click on a mode/tool control, `vm_drag` is also soft-gated until a verifying `vm_look` (or menus/`vm_key`); two reject/missing on the same strip family steer to menus/chords. A second `setsid` steers and a third is hard-refused (same latch). An undelivered `show_in_chat` `vm_screenshot` also latches until the assistant pastes image markdown (no stacked chat captures).
- Compaction: when the estimated prompt exceeds the model context window minus a reserve (`~/.pi/agent/settings.json` → `compaction.reserveTokens` / `keepRecentTokens`, else 8192 / 12000), older turns are summarized at the **same** thinking level. If that summary fails, the span is split with a short overlap and summarized in chunks. A failed recovery tells the user to lower Thinking. The summary stays in the session; the thread only gets the compaction card. Compaction is **not** soft-abortable (queued composer / Stop mid-summary): the LLM call runs without `abort_event`, and `compaction_end` never reports `aborted` — a soft abort after a successful summary must not show « résumé annulé ».
- **Reset agent session** (Details → Réinitialiser la session agent / `POST /bots/<name>/session/reset`): rotates `pi_session_id`, renames the old JSONL to `*.bak`, and seeds a checkpoint from chat user + recent assistant turns. The **chat thread is kept**. Use when compaction fails and the context is stuck oversized — do **not** use « Effacer l'historique » for that (that wipes the thread).
- Web search tools `web_search` / `fetch_content` use the Python package **ddgs** (maintained successor of duckduckgo-search, no API key). It is a dependency in `pyproject.toml` (`ddgs>=9.16`). `install.sh` and `pip install -e .` install it into the virtualenv. `fetch_content` is stdlib and refuses non-public hosts. If that import fails, `web_search` returns the fact instead of inventing hits.

## Implementation

- `PiRpcSession` is the same object `MANAGER` already drives (`prompt`, `steer`, `abort`, `set_model`, `set_thinking_level`). `prompt()` still returns an ACK immediately (`timeout` default `None`); the turn then emits the existing events (`message_update`, `message_end`, `tool_execution_*`, `compaction_*`, `agent_settled`).
- LLM: `POST {baseUrl}/chat/completions` with `stream: true`, tools, and `parallel_tool_calls: true`. Base URL, key, context window, and max tokens come from `~/.pi/agent/models.json` (Settings → LLM). No `pi --list-models`. `GET /pi/status` is ready when that file lists at least one model (`version: builtin`).
- Tools call the same HTTP API the TypeScript extensions called (`Authorization: Bearer abt_…`, `AUTONOMOUS_API_BASE`). Descriptions are parsed from `pi_extensions/*.ts` (`load_catalogue`) so the model and the prompt-architecture tests see the same sentences. There is no second copy in `tools.py`. Execute functions are Python (`agent_runtime/tools.py`). `batch_sequential` forces that response to run one tool after another. `load_catalogue` keys on extension mtime/size so a long-lived `serve --dev` picks up `*.ts` edits without a full restart (the old `lru_cache(maxsize=1)` kept stale tool text).
- Before each provider call: vision cap (newest N images), tool-result budget (newest 12 bodies kept; older → « earlier tool output omitted »; long recent bodies truncated at ~6k chars — session JSONL keeps the full text), llm-turn trace file + `open_turn`, heavy/parallel gate (fail open after 20 s).
- System prompt is frozen on the first session start (`_BASE_SYSTEM_PROMPT` + `build_append_system_prompt`) and stored in the JSONL meta line.
- Goal check (`agent_runtime/goal_check.py`): after a text-only `stop`, one extra `chat/completions` call with thinking off, no tools, `max_tokens` 32, and no `on_text`. The prompt is not stored in the session JSONL. A `NO` stores only the HOST continue user message, then `_complete` runs again. The parser accepts `YES`/`NO`/`OUI`/`NON` even when the model wraps the word (`**NO.**`).

## Pitfalls

- Wiki / web benches need a working `ddgs` import. A fresh install gets it from `pyproject.toml` via `pip install -e .`. If `web_search` says the package is missing, the running interpreter is not the one that install updated.
- Tool calls need a live API base (`set_serve_api_base` / `serve.pid`). Without it every tool answers « Autonomous API not configured for this Pi session ».
- Do not put a clock in the frozen system prompt. Compaction is the prefix rewrite.
- The TypeScript files still mention a local `ExtensionAPI` type. They are not loaded by Node.
- Look/ground loops and pointer-synthesis shells (`xdotool` / `xte`, and `wmctrl` except focus / maximize) share one spin ceiling in `steers.py`. Ordinary shells (`apt` / `which` / `command -v` / `grep` / `echo`, …) are not part of the soft-gate, including after the desk GUI is active. The look steer names `vm_key` / `vm_type` / `vm_drag` / `vm_click` and one screenshot. Key/click floods, pointer-shell soft-gate, and app-hop `setsid` use the same latch. Catalogue: after `setsid` + `wmctrl -a`, **maximize** the app (`maximized_vert,maximized_horz` — not fullscreen/F11). See [pi-agent.md](./pi-agent.md).
- The 90 s post-tools stall watch is armed when a tool wave drains. A later blocking tool (`ask_clarify`, vault, approval, desk) can still be in flight, and the user can sit on the card for minutes with no runtime events. That silence is a wait: `stall_watch_should_abort` stays false while `tools_in_flight > 0` or `has_pending_human_wait`. Settle must keep `waiting` and must not post « Le modèle a été interrompu… ». If a stall abort already idled the bot, answering the card still auto-resumes.
- The host 20 s « no agent_settled after terminal reply » nudge must not abort while the session is still busy: the goal check and a continued turn keep `busy` after the first terminal bubble.
- An unreadable goal-check reply fails open and settles, so a model that writes a paragraph cannot loop forever. The 4-continue cap is the other stop.
- Do not keep spin totals only on `RunContext`. Every `start_run` builds a new one; host follow-ups must restore `spin_latch` or a 40-look ceiling never sticks across slices. Latch also holds `spin_key_gated` / `spin_click_gated` / `spin_shell_gated` / `spin_hop_gated` / `desk_gui_active` / `spin_vision_verify_pending` / `gui_launch_count` / last progress-drag fingerprint. `tool_execution_end` on `RunSession` is what counts and aborts — the runtime only emits the event.

## Quick check

```bash
python3 -c "import ddgs; from autonomous.services.agent_runtime.web_search import search_web; print(search_web('python', max_results=1).get('ok'))"
python3 -m pytest tests/test_spin_latch.py tests/test_gui_input_refusal.py tests/test_agent_runtime.py tests/test_prompt_architecture.py tests/test_steers_spin.py tests/test_compaction_notice.py -q
# Goal check: parse YES/NO, and a scripted NO continues the same turn.
# Live: a finished files_write + files_list turn settles; YES/NO never appears as a chat bubble.
# The same model answered NO on an unfinished « liste les fichiers » stub and YES on a finished « OK ».
python3 -m pytest tests/test_retryable_failed_turn.py tests/test_setup.py tests/test_stall_watch_human_wait.py tests/test_empty_settle_abort.py -q
# Merge / trim helpers (unit coverage in test_agent_runtime.py):
python3 -c "from autonomous.services.agent_runtime.loop import merge_steers; assert 'b' in merge_steers(['a','b'])"
# With serve --dev and a model in ~/.pi/agent/models.json:
# send a chat message — no `pi` process appears in the process list.
```
