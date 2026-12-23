# Token counter (chat) + Settings history chart

**Status**: in place  
**Key files**:
- `bots.tokens_in` / `tokens_out`, `bots.add_token_usage`, `agent.message_end`, `ChatPane` (badge + per-call llm_turn cards)
- `bot_token_usage_daily`, `token_usage_history.py`, `GET /bots/token-usage`, `TokenUsageChart.vue`
**Last updated**: 2026-12-23 (stacked daily chart stays inside the settings pane)

## User behaviour

### Chat badge
- Top left chrome row (above the rounded `.chat-surface` card): `↑ sent · ↓ received` (conversation total).
- Source: `usage` field of Pi assistant messages (`input` / `output`) on every LLM turn (including tool calls).
- Reset to **zero** when the bot's chat is cleared.
- Hover → **immediate custom tooltip** (explains ↑ context / ↓ replies + exact totals; no browser `title`).

### Settings → Consumption
- The nav label is **Consumption** / **Consommation**. The route stays `/settings/tokens`.
- Wide screen: a contained card with the **30-day total**, a stacked share bar, a legend (colour dot, bot name, share of the window), and a **stacked area chart of daily tokens** (in+out) per living bot. The plot width follows the pane — no horizontal scroll, and the SVG must not spill past the card.
- At `max-width: 760px` the chart is replaced by a borderless table and a day bar (previous / date / next, no calendar icon). The bar uses the Soft UI surfaces (white, `--line`, orange arrows), not a one-off blue. The table lists each bot that used tokens on that day, heaviest first. A day with nothing shows an empty line. The wide chart comes back above 760px.
- Y scale = max **daily** total across bots in the visible window; X = the last **30 days** (UTC). Older history stays in the API payload; the card shows the latest window only.
- Empty usage still shows the chart frame + hint overlay.
- Hover a day → tooltip with that day’s tokens per bot.
- **Clear chat history** does **not** erase the daily history (badge counters still reset).
- **Delete bot** removes that bot’s daily rows (FK `ON DELETE CASCADE`).

## Implementation

- Migration `010_token_usage.sql` (conversation counters on `bots`).
- Migration `024_token_usage_daily.sql` (`bot_token_usage_daily`).
- `add_token_usage` → updates `bots` + upserts today’s UTC bucket.
- `GET /api/v1/bots/token-usage` → `{ days, series[{bot,label,avatar,avatar_color,daily,cumulative}], max_cumulative }`.
- UI: Settings section `tokens` → `TokenUsageChart.vue` (SVG stacked areas, no chart library; a table under 760px).

## Pitfalls

- `usage.input` = size of the **prompt** for this turn (full context), not just the user delta — summing turns = actual API consumption.
- Chat badge invisible until a Pi turn has reported usage.
- History only starts when usage is recorded after migration `024` (no backfill from old counters).
- Route `/bots/token-usage` must be registered **before** `/bots/<name>` or Flask treats `token-usage` as a bot slug.
- The wide chart is a stacked daily view of the last 30 days. Do not restore a pixel-per-day canvas that grows past the settings pane.

## Quick check

```bash
pytest tests/test_token_usage.py tests/test_token_usage_history.py -q
curl -s -H "$H" localhost:8787/api/v1/bots/token-usage | head
# UI: Settings → Consumption — wide: stacked daily chart fits the pane; narrow: table of totals. Clear chat; history stays.
```
