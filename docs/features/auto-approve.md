# Bot auto-approve

**Status**: in place  
**Key files**:
- `autonomous/migrations/029_bot_auto_approve.sql`
- `autonomous/services/bots.py` (`auto_approve`, `auto_approve_enabled`)
- `autonomous/services/{desk,vault,approvals}.py` (hooks after request create)
- `frontend/src/components/DetailsPane.vue`
- MCT runners: `auto_approve: true` at bot create (`numbered_run.py` ; catalogue = [`bench/README.md`](../../bench/README.md))

**Last updated**: 2026-12-11 (household peers inherit manager auto_approve + budgets)

## User behaviour

- Per-bot flag **`auto_approve`** (default **off**). Details → **Auto-approve requests**.
- When **on**, positive human waits are accepted without a click:
  - **Desk** `desk_request` → same as Allow: card → **Bureau autorisé**, then `desk.create`;
  - **Vault** `kind=access` → grant access to the existing entry;
  - **`ask_approval`** → Accept.
- Still requires a human:
  - vault **credential / login / secret** forms (need values);
  - **clarify** answers;
  - delete / household confirmations;
  - **run-budget continue** cards (`max_tool_calls` / `max_wall_s` — see [run-budgets.md](./run-budgets.md)).
- Chat cards still appear; they flip to approved immediately when the flag is on (desk: approved **before** the VM create job, not after boot).

## API

- `POST /bots` `{ "auto_approve": true }`
- `PATCH /bots/:name` `{ "auto_approve": true|false }`
- Returned on every bot payload.

## Benches

Manual chat test runners create campaign bots with `auto_approve: true` so the agent can authorize its own VM / vault access / approvals without runner hacks. Pre-create helpers (`ensure_vm_authorized`) may still run for speed.

## Pitfalls

- Do **not** auto-fill secrets or invent clarify answers.
- Default stays **off** for interactive household bots.
- Peers created via Manager `bot_create` / household API **inherit** the manager's `auto_approve`, `max_tool_calls`, and `max_wall_s` (spec may override).
- Distinct from MCT Expect scoring: Pass/Fail is judged by a Cursor agent (or human), not by this flag.
