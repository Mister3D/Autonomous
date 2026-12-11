# MCT benches — standard runner (normative)

**Status**: canonical procedure  
**Last updated**: 2026-12-11 (`png-blue-circle`, `gimp-red-triangle`)  
**Catalogue (prompts / Expect)**: [`manual-chat-tests.md`](./manual-chat-tests.md)  
**Archive + scripts**: `/root/autonomous-bench-archive/`  
**Happy-path entrypoint**: `numbered_run.py` (not ad-hoc curl / parallel bots)

This file is **the** way Cursor agents (and humans) launch Manual Chat Test benches.
Always the same procedure. Do not invent a parallel flow.

---

## Prerequisites

1. **`autonomous serve --dev` up** on `http://127.0.0.1:8787`  
   - Token: `$AUTONOMOUS_HOME/token` (typically `/root/autonomous/data/token`).  
   - If serve is down: **note it and stop** — another agent may bring it up; do not improvise a different host/port.
2. Desk path works without a human Allow click:
   - runner calls `ensure_vm_authorized` / `scan_pending_desk_auths` (auto-auth stand-in);
   - vault scenario: grant Fnac entry via API when required.
3. Work **sequentially only** — one bench at a time (one busy campaign bot + intentional multi-agent peers). Parallel MCT bots skew wall/tools and fight for desk/LLM.

---

## Happy path (exact commands)

Archive directory (metrics, PDFs, state, logs):

```text
/root/autonomous-bench-archive/mct-fix-loop/
```

### 1. Launch one scenario

```bash
cd /root/autonomous-bench-archive
PYTHONPATH=/root/autonomous/bench \
  python3 numbered_run.py <scenario_id>
```

Examples:

```bash
python3 numbered_run.py paint-blue-circle
python3 numbered_run.py spreadsheet-sum
```

The runner:

- waits until no other `xxx-*` campaign bot is `busy`/`waiting`;
- creates a bot named `xxx-nom_test-dd-mm-hh-mm` (see naming);
- authorizes desk, posts the **verbatim** catalogue prompt;
- **polls live** (~`POLL_S` seconds) wall time + tool count;
- **hard-stops** on ceiling breach (abort + FAIL);
- on natural idle: records `soft_ok` from `bench/soft_pass.py`, exports PDF into the archive;
- leaves `expect_pass` / campaign `ok` **unset** until manual Expect.

Stdout: one JSON line (also appended to `mct-fix-loop/results.jsonl`).

### 2. Manual Expect (mandatory every run)

`soft_pass` / `soft_ok` is **not** Expect PASS. Open UI / PDF / screenshots / messages and judge against the scenario **Expect** in [`manual-chat-tests.md`](./manual-chat-tests.md).

```bash
python3 numbered_run.py --mark-expect <run> pass|fail [reason…]
```

Examples:

```bash
python3 numbered_run.py --mark-expect 3 pass
python3 numbered_run.py --mark-expect 3 fail "Tkinter DIY canvas, not real drawing app"
```

Paint example: PASS only if a **real** drawing app (GIMP / Drawing / KolourPaint, …) shows a blue circle — **not** a Tkinter/DIY canvas.

### 3. Streak before next scenario

- Need **3 consecutive Expect PASS** on the same `scenario_id` before moving on.
- Any **FAIL**, hard-stop (`max_wall_s` / `max_tool_calls`), timeout, create/post failure, or bot deleted mid-run → **streak reset to 0**.
- Streak lives in `mct-fix-loop/state.json` (`streak.<scenario_id>`).

Optional orchestrator (still one scenario at a time; stops when Expect is pending):

```bash
bash /root/autonomous-bench-archive/orchestrate.sh
```

Prefer driving `numbered_run.py` + `--mark-expect` from the Cursor agent so Expect stays human/agent-reviewed.

---

## Bot naming (mandatory)

Format:

```text
xxx-nom_test-dd-mm-hh-mm
```

| Part | Meaning |
|------|---------|
| `xxx` | Sequential zero-padded run number (`001`, `002`, …) from `state.json` → `run` |
| `nom_test` | Short label (`paint`, `sheet`, `wiki`, …) — see `SHORT` in `bench/run_campaign.py` |
| `dd-mm-hh-mm` | **Local** Linux date-time at bot creation |

Example: `003-paint-10-12-15-00`. Cap ≤ 32 chars (`bots.name`). Do not invent other prefixes for campaign bots.

---

## Hard-stop ceilings (same severity as FAIL)

Exceeding **either** limit → **immediate abort** (`POST /bots/:name/stop`) + record **FAIL** (`ok=false`, `expect_pass=false`) + **streak reset**. Same gravity as Expect FAIL.

### Defaults (per scenario)

**Source of truth**: `bench/mct_support.py` → `_ORDER` / `limits_for(scenario_id)` → `(max_wall_s, max_tool_calls)`.  
`numbered_run.py` reads them via `budgets_for()`; poll interval = `mct_support.POLL_S` (default **3.0** s).

| scenario_id | max_wall_s | max_tool_calls |
|-------------|------------|----------------|
| `pdf-hello-world` | 180 | 30 |
| `browser-wikipedia-screenshot` | 180 | 35 |
| `calc-screenshot` | 240 | 35 |
| `calc-screenshot-product` | 300 | 50 |
| `paint-blue-circle` | 420 | 100 |
| `png-blue-circle` | 180 | 40 |
| `gimp-red-triangle` | 720 | 140 |
| `desktop-rename-folder` | 240 | 40 |
| `epub-les-miserables` | 300 | 40 |
| `spreadsheet-sum` | 300 | 55 |
| `vault-fnac-last-order` | 600 | 70 |
| `tool-echo-250` | 900 | 280 |
| `multi-agent-im-app` | 3600 | 800 |

- **Where to change**: edit `_ORDER` (and `POLL_S`) in `bench/mct_support.py`. Do not raise ceilings casually to “make it pass”.
- Catalogue “Time budget target” lines in `manual-chat-tests.md` are product guidance; **hard-stop for the fix-loop is `limits_for` / `_ORDER`**.
- **Paint realign (2026-12-10)**: `240/40` was tighter than proven pi.dev PASSes in `/root/autonomous-bench-archive/pre-without_pi-20261210T075944Z/` — `bench-paint` **342.4s / 66 tools** (GIMP), `b1202c-paint` **310.7s / 50 tools** (KolourPaint). Hard-stop must cover those with ~20% margin → **420 / 80**, then **420 / 100** so install + draw still fits when the path is slow (many mid-stroke `max_tools` at 80). Soft catalogue target stays a separate signal (`OVER_BUDGET` note); do not equate it with the abort ceiling.
- **Paint prompt soft hint (harness / docs only)**: the catalogue prompt may name example desk apps (GIMP / KolourPaint / Drawing / …) without requiring one. That hint is **not** product code and must not become a paint-specific steer or short-path.

### Live poll (runner + launching agent)

1. `numbered_run.py` polls about every **`POLL_S = 3`** seconds: wall since prompt post + cumulative tool messages.
2. The **Cursor agent that launched the test** must also watch wall + `tool_count` on that cadence (status / messages / runner log). On breach: ensure abort (`POST /bots/:name/stop`) + FAIL + streak reset — **do not wait** for natural idle.
3. Notes / `stop_reason` in results: **`timeout`** (wall) or **`max_tools`** (tool quota) — same severity. Hard-stop sets `ok=false` / `expect_pass=false` immediately (no `--mark-expect` required). Log lines are tagged `HARD_STOP reason=timeout|max_tools` so the supervising agent sees the breach in the same poll loop.
4. Idle with only a `GUARD:*` control bubble does **not** end the wait — the runner keeps polling so a host resume cannot thrash past the ceilings unnoticed.

---

## Metrics to archive

Each run appends one JSON object to:

```text
/root/autonomous-bench-archive/mct-fix-loop/results.jsonl
```

Minimum fields: `run`, `scenario`, `bot`, `wall_s`, `tools` (+ `tools_by_name`), `tokens_in`, `tokens_out`, `soft_ok`, `expect_pass` / `ok` (after mark), `notes`, `at`, plus `max_wall_s` / `max_tool_calls` / `stop_reason` when relevant.

Also kept under the same folder:

- `state.json` — run counter + streaks + history  
- `loop.log` — runner log  
- `<bot>.pdf` — discussion export when available  
- optional screenshots / artefacts named with the run prefix  

---

## Notifications

- **Do not** ping the human on every run.
- Deliver a **campaign summary** at the end (or when blocked: serve down, vault missing, Expect ambiguous after evidence gathered).
- Exception: the human explicitly asked for per-run updates.

---

## Scoring reminder

| Signal | Role |
|--------|------|
| `soft_ok` (`bench/soft_pass.py`) | Automated hint only |
| Manual Expect (`--mark-expect`) | **Only** source of campaign PASS / streak |
| Hard-stop / timeout / create failure | Immediate FAIL + streak 0 |

---

## Related

- Scenario prompts: [`manual-chat-tests.md`](./manual-chat-tests.md)  
- Older in-repo campaign layout (PDFs under `bench/YYYY-MM-DD/`): [`bench/README.md`](../bench/README.md) — still sequential; for the **fix-loop / streak** workflow use this runner doc + `numbered_run.py`.  
- Serve / API: [`features/serve-dev.md`](./features/serve-dev.md), [`API.md`](./API.md)
