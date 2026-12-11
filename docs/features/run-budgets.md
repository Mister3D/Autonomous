# Run budgets (tools / wall)

**Status**: in place  
**Key files**:
- `autonomous/migrations/030_bot_run_budgets.sql`
- `autonomous/services/run_budgets.py`
- `autonomous/services/agent/events/session.py` (tool-count trip)
- `autonomous/api/bots.py` (`POST …/budget-continue/resolve`)
- `frontend/src/components/{BudgetContinueCard,CreateBotModal,DetailsPane}.vue`

**Last updated**: 2026-12-11 (cancel wall timer on settle; no continue card after the bot already finished)

## User behaviour

- Optional per-bot limits at create / Details:
  - **`max_tool_calls`** — tools since the current budget window (0 / empty = unlimited)
  - **`max_wall_s`** — wall seconds for the window (0 / empty = unlimited)
- When a limit is hit **while the run is still active**, the agent **pauses** and a specialised chat card asks **Continue** / **Stop**.
- **Continue** starts a new quota window (same caps) and resumes the task.
- **Stop** leaves the bot idle.
- If the bot **already handed back** (run settled / idle), the wall timer is cancelled and a late trip must **not** open Continue/Stop — the card auto-closes as **terminé**.
- This card is **never** auto-approved mid-run — even with `auto_approve` on. Only a human in the UI or a Cursor/API client may resolve a real pause.

## API

| Method | Path | Body |
|--------|------|------|
| POST / PATCH bots | `max_tool_calls`, `max_wall_s` | `0` = unlimited |
| POST | `/bots/:name/budget-continue/resolve` | `{ "action": "continue" \| "stop" }` |

## MCT benches

Budgets and Expect live in [`bench/README.md`](../../bench/README.md) (self-contained catalogue). Campaign bots get budgets at create. The harness waits for idle or the continue card. Expect remains Cursor/human `--mark-expect`.

## Pitfalls

- Distinct from Settings `guard.max_actions` / `GUARD:CONTINUE` (LLM self-review).
- Distinct from `ask_approval` (auto_approve may Accept those).
- New user task clears the budget window; continue resume resets the window from “now”.
- Always `on_task_end` / cancel the wall timer when the run settles — otherwise a finished bot gets a spurious « Limite de temps atteinte » minutes later.
- `trip_if_over` no-ops when `run_in_progress` is false (stale wall timer after idle).
