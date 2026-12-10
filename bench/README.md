# Autonomous bench

Procedure for a **Cursor session** that replays (or archives) a battery of manual / MCT scenarios against a local instance.

Product docs entry: [`docs/README.md`](../docs/README.md). Scenario catalogue: [`docs/manual-chat-tests.md`](../docs/manual-chat-tests.md). **Standard MCT launcher** (fix-loop / streak / hard-stop): [`docs/manual-chat-tests-runner.md`](../docs/manual-chat-tests-runner.md). PDF export: [`docs/features/chat-export-pdf.md`](../docs/features/chat-export-pdf.md).

Campaign folders under `bench/` are **local only** (gitignored). Tracked: this README, [`soft_pass.py`](./soft_pass.py) (hard Pass checks), [`run_campaign.py`](./run_campaign.py), and [`mct_support.py`](./mct_support.py) (prompts from the manual + desk auto-allow).

## Layout

```text
bench/
  README.md                 ← this file (stable rules; tracked)
  soft_pass.py              ← hard Pass checks (manual Expect); tracked
  run_campaign.py           ← sequential campaign runner; tracked
  YYYY-MM-DD/               ← one folder per campaign (local machine date)
    README.md               ← full campaign stats
    <bot-slug>.pdf          ← one PDF per bot that ran
    …                       ← optional artefacts (jsonl, logs) if useful
```

- **One folder = one campaign**, named `YYYY-MM-DD` (local timezone).
- Several campaigns the same day: `YYYY-MM-DD`, then `YYYY-MM-DD-b`, `YYYY-MM-DD-c`, …
- Do not overwrite a filled folder: add a suffix.

## Required rules

### 1. One bot at a time

Run scenarios **sequentially** (one bot / one scenario, wait for idle **or** hard-stop, then the next).

- No parallelism across bots: desks, LLM gate, steers and VMs interfere otherwise.
- **Wall times** are only reliable / comparable across campaigns when a single bot runs: otherwise LLM / CPU / desk contention skews durations.
- Create the bot → grant desk / vault if needed → post the prompt → poll live (~3 s) wall + tool count → **only then** start the next scenario.
- Hard-stop (same gravity): `max_wall_s` **or** `max_tool_calls` from `mct_support.limits_for` → `POST /bots/:name/stop` + FAIL (`notes`/`stop_reason` = `timeout` | `max_tools`). See [`docs/manual-chat-tests-runner.md`](../docs/manual-chat-tests-runner.md).
- Do not destroy bots at the end of the campaign (see §3).

### 2. PDF export per bot

For **each** bot started in the campaign, produce a PDF via discussion export:

- UI: **Details** inspector → action list → **Export as PDF**.
- Equivalent API (preferred for agents):

```bash
TOKEN=$(cat "$AUTONOMOUS_HOME/token")   # e.g. /root/autonomous/data/token
curl -fsS -H "Authorization: Bearer $TOKEN" \
  -o "bench/YYYY-MM-DD/<bot-slug>.pdf" \
  "http://127.0.0.1:8787/api/v1/bots/<bot-slug>/messages/export.pdf"
file "bench/YYYY-MM-DD/<bot-slug>.pdf"   # must be PDF
```

Filename = bot **slug / name** (`ok-pdf.pdf`, `ok-sheet.pdf`, …). One file per bot, not a single merged PDF.

### 3. Leave bots open in the UI

At the end of the campaign:

- **Do not** `DELETE` bots, **do not** mass-wipe, **do not** destroy desks unless explicitly asked.
- The human must be able to open the UI (`http://127.0.0.1:8787/`), click each bot and review the thread + desk.
- PDFs under `bench/YYYY-MM-DD/` are the archive; live bots are for quick inspection.

### 4. Campaign README = full stats

Each `bench/YYYY-MM-DD/README.md` must include at least:

| Field | Content |
|---|---|
| Date / time (UTC or local — say which) | campaign start + end |
| Instance | host, port, `AUTONOMOUS_HOME`, LLM model |
| Commit / branch | `git rev-parse --short HEAD`, branch |
| Score | global `PASS/FAIL` (`N/M`) |
| Scenario table | id, bot, result, wall (s), tool count, notes |
| PDF | list of generated `*.pdf` files (✓ present) |
| Bots left open | names / slugs still in the UI |
| Incidents | hangs, spin aborts, serve reloads, retries |

## Typical agent flow

1. Read this README + `docs/manual-chat-tests.md` (and useful `docs/features/` notes).
2. Create `bench/YYYY-MM-DD/` + a campaign README (score `in progress`).
3. For each scenario **one by one**:
   - create a dedicated bot (short stable name, e.g. `bench-pdf`);
   - desk / grants;
   - post the catalogue prompt;
   - wait for idle (or a documented timeout);
   - record wall / tools / PASS-FAIL with [`soft_pass.py`](./soft_pass.py) (and still spot-check the PDF / desk against the manual);
   - export the PDF into the campaign folder;
   - **keep** the bot.
4. Update the campaign README (final table, PDF list, open bots).
5. Do not ask the human unless truly blocked (auth, serve down, missing secret).

## Scoring

- **Source of truth for Pass/Fail**: each scenario’s **Expect** in [`docs/manual-chat-tests.md`](../docs/manual-chat-tests.md).
- **Automated judgement**: [`bench/soft_pass.py`](./soft_pass.py) — outcome checks (image / path / peers / reply). Tool-call **counts** are not a Pass gate except **tool-echo-250** (Expect = 250 shell calls). Vault amount / epub payload remain **text approximations**; say so in the campaign README.
- Do **not** use `/tmp/mct_*.py` `soft_pass` for scoring anymore (those old helpers were too soft and produced false 11/11). `/tmp/mct_*` may still supply prompts / API helpers for a session.

## Out of scope for this folder

- Do not commit secrets (token, vault). Discussion PDFs may contain business context: check before a public push.
