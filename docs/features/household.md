# Manager household (create / delete bots)

**Status**: in place  
**Key files**:
- `autonomous/services/household.py`
- `autonomous/migrations/025_bot_delete_requests.sql`
- `autonomous/api/bots.py` — `/bots/:name/household/…`
- `autonomous/pi_extensions/botmail.ts` — `bot_models` / `bot_create` / `bot_delete`
- `frontend/src/components/{BotDeleteCard,LlmSettings}.vue`
- settings key `bots.default_model`; thinking from that model’s `autonomous.defaultThinking`

**Last updated**: 2026-12-22 (stall watch must not abort a pending delete card)

## User behaviour

- Settings → **LLM → Default model**: the only model for a bot the Manager creates. A `model` field on `bot_create` is ignored. Thinking comes from that model’s card (**Default thinking** → `autonomous.defaultThinking`, else `medium`).
- The **Manager** (e.g. Assistant) can create bots from chat: `bot_create({ bots:[{name},…] })`.
  - The bot always receives `bots.default_model` (and that model’s default thinking). If the model setting is empty, creation fails with `model_required`.
  - `bot_models` lists refs and states the default. It does not let the Manager pick.
- To delete bots: `bot_delete({ bots:[…], prompt? })` shows a **checkbox card** (all checked by default). The user may uncheck some, then **Delete** or **Cancel**. The tool blocks until then.
- The Manager may include itself. The card is resolved before its bot, active run, messages, files, and desktop are removed; confirmation therefore ends that conversation immediately.
- The card has no elapsed-time expiry. While it is pending, the agent stays blocked; composer messages and attachments go to the FIFO queue without cancelling the card.
- Clearing chat history does not affect this flow.

## Implementation

- `bots.default_model` in the settings KV store (also on `SettingsSchema`). `create_bot` reads `autonomous.defaultThinking` from the assigned model when `thinking` is omitted.
- Manager-only routes under `/api/v1/bots/:name/household/…` so the bot `abt_…` token can call them.
- Delete requests: table `bot_delete_requests` + chat event `meta.kind=bot_delete_request` → `BotDeleteCard`.
- Hidden tool cards: `bot_models`, `bot_create`, `bot_delete` (like other botmail tools).

## Pitfalls / non-regressions

- Do not open `POST /bots` to bot tokens; keep household routes under the Manager slug.
- Created bots are never Managers (`is_manager=false`).
- Resolve body: `{ action: "confirm"|"deny", bots?: string[] }` — UI sends the checked slugs.
- Never allow a chat message to cancel a pending delete card.
- The 90 s post-tools stall watch must not abort while a delete card is pending. If a stall abort already idled the Manager, confirming or denying the card still auto-resumes.

## Quick check

```bash
pytest tests/test_household.py -q
# UI: Settings → LLM → pick a default model
# Chat (Manager): ask to create A/B with a named model; ask to delete them → checkbox card
```
