# GUI grounding (UI-TARS + judge)

**Status**: in place (localisation only — no click)  
**Key files**: `autonomous/services/grounding{,_image,_parse}.py`, `POST /bots/:name/screen/ground`, `vm_ground` (`pi_extensions/vm.ts`), `grounding.md`  
**Last updated**: 2026-12-11 (tool text: maximize before look/ground on small windows — not fullscreen/F11)

## User behaviour

- The Pi agent calls **`vm_ground`** (instruction in English). When the latest `browser_snapshot` already lists the control, the server returns that `screen=` point and does not call the vision model. Vision still runs for a canvas, a native dialog, or a drawn widget.
- On **native desktop apps** (calculator, XFCE dialogs, no browser DOM), grounding is the normal path: `vm_ground` → `vm_click` / `vm_type`. **No** `browser_snapshot` is required first — `observe_gate.shortcut_ground` returns `None` (run vision) when there is no DOM read. A stale empty browser page also allows vision. The `vm_ground` / `vm_look` / `vm_terminal_exec` tool descriptions tell the agent to **maximize** desktop app windows (fill the desk with `maximized_vert,maximized_horz` — **not** fullscreen/F11; a small window hurts localization), and not to replace grounding with `vm_look` loops or `xdotool` in the shell. Spreadsheet cells: Name Box or keyboard jump, then `vm_type` — not a look/ground loop per cell. Canvas or drawing: `vm_ground` then `vm_drag` (or `vm_click`); never a shell pointer.
- **Post-click mode verify** (generic, not app-specific): after a successful click-ground on a mode/tool control (not a dialog dismiss or focus field) and the matching `vm_click`, `vm_drag` is soft-gated until **one** `vm_look` confirms the control took effect (expect tokens from the ground instruction, or selected/active language). Two verifying looks that miss → menus / `vm_key` chords — do not re-ground the same icon strip. Two ground reject/missing on the same strip family also steer to menus/chords. Dialog OK/Cancel and Name Box / address-bar grounds skip this latch.
- In the **chat**, capture, loop notes (UI-TARS, verdict, nudge, failure) and contiguous tools form a `ToolGroup`.
- **During the run** (unsealed group): **live preview of the last tool call** (any of them: `vm_*`, `browser_*`, … — args + result).
- **As soon as a message follows** (assistant, vault, etc.): the group is **sealed** → menu **collapsed** (unless the user opened it).
- **No** special "Target" / "Pointer actions" sections: `vm_ground`, `vm_click`, `vm_drag`, `vm_scroll` are **tool lines** like the others. The folded bar shows **Grounding · N** when the group contains `vm_ground` calls. Opening the list shows each call (instruction on the `vm_ground` row) and the loop lines (`Grounding · boucle…`, UI-TARS, verdict) as their own rows. The crosshair image stays under the expanded `vm_ground` row.
- Each loop note shows a short title, a **YES / NO / UNCERTAIN** badge when relevant, then two labelled blocks: **Sent** (what was asked of the grounder/verifier) and **Returned** (model reply). Meta fields: `sent`, `raw`, `instruction`, `answer`. Older notes without `sent`/`raw` still fill Sent from the nearby `vm_ground` instruction / capture caption, and Returned from the message body after the first line.
- Tool response: `{ ok, x, y, loops[], max_loops, … }` — **no click**.

## Guard-rails (Settings)

| Key | Default | Role |
|-----|--------|------|
| `grounding.max_loops` | `2` | Attempts before giving up (1–8): aim, then check. On Settings → Grounding, **Enregistrer** is a full-width page action under the cards (no bubble) and writes the grounder fields and this limit together. Tester sits beside the model picker and turns green on success until the URL or token changes. |
| `guard.review_every` | `100` | LLM review (steer) every N tools since the last user/webhook/cron message (`0` = off) |
| `guard.max_actions` | `1000` | Hard stop after N tools (same window) |

Per-bot override possible via `bot.guard.*` (otherwise global settings). No `max_runtime_sec` in the product.

## Grounder config

Grounding is **off by default**: with no URL, grounding tools return
`grounder_unconfigured`. Enable it with env vars or a local
`AUTONOMOUS_HOME/grounder.env` (KEY=VALUE, gitignored with `data/`).

Server setup (UI-TARS and LLM on vLLM, VRAM, untested single-GPU configs): see
[GPU models in the README](../../README.md#gpu-models-optional-ui-tars-grounding-and-llm).

Priority: process env → `grounder.env` → `./TOKEN` (gitignored).

| Variable | Default |
|----------|--------|
| `AUTONOMOUS_GROUNDER_URL` | empty (disabled), e.g. `http://gpu-host:8000/v1` |
| `AUTONOMOUS_GROUNDER_MODEL` | `ui-tars-1.5-7b` |
| `AUTONOMOUS_GROUNDER_TOKEN` | empty (or `TOKEN` file) |

Click verification uses the **configured LLM** (Settings → LLM, i.e. the first provider of
`~/.pi/agent/models.json`): same base URL and key as the Pi agent, with its first model that
accepts images. There is no separate verifier endpoint; `AUTONOMOUS_VERIFIER_*` variables are ignored.

## API

```
POST /bots/:name/screen/ground
{
  "instruction": "the Login button",
  "verify": true,
  "check_exists": true,
  "show_in_chat": true,
  "max_retries": null
}
```

`max_retries` null → reads `grounding.max_loops`.

## Pitfalls / non-regressions

- Saving `grounder_url` (and runtime `_chat_completions`) uses the same SSRF gate as LLM URLs; redirects are re-checked (`urlopen_safe`).
- Role separation: the grounder points, the judge validates (short hollow reticle — no full-screen cross).
- Don't redisplay captures as their own thread items: `meta.grounding` screenshots stay under the expanded `vm_ground` row. Loop notes (`meta.kind=grounding`) stay inside that same tool group and are listed when the group is open — not hidden until the row is expanded.
- Grounding rows must expose **Sent vs Returned**, not only a green/red border on a single mashed paragraph.
- Chat crosshair card is the **full desk** with a hollow reticle (same `x,y` as the click). The verifier still receives desk+zoom stacked vertically — that composite is **not** posted to chat (thumbs / `%` CSS marks mis-aligned on the letterboxed stack). No second CSS `shot-mark` on baked target PNGs.
- Pointer overlays (`vm_click` / drag / scroll): blue/green CSS mark (or drag SVG) on the raw capture. `.shot-frame` shrink-wraps desk aspect so `%` left/top match the pixel — do not put `width:100%` + `max-height` + `object-fit:contain` on that frame (letterbox drifts the mark). Zoom lightbox re-applies the same mark/SVG (the PNG file itself is unmarked).
- Coords = original capture after remap.
- `show_in_chat=false` for silent tests.
- Restart the Pi session after changing `vm.ts`.
- After `ok`: Pi tools `vm_click` / `vm_drag` / `vm_type` / `vm_scroll` depending on `action`.
- Pi often omits `args` on `tool_execution_end`: Autonomous **keeps** those from the start + parses the result text → `meta.pointer` / `x,y,x2,y2` for the UI.
- Web nav: see [`browser-nav.md`](./browser-nav.md) — a control listed by `browser_snapshot` is clicked at `screen=` with `vm_click`. `vm_ground` is for what that read does not list.
- The grounder prompt follows the instruction's verb. It does not classify a widget or rewrite the drag length. `action_hint=drag` is not answered from a single `screen=` point (`observe_gate.shortcut_ground` returns `None`).

## Quick check

```bash
python3 -m pytest tests/test_grounding_parse.py -q
curl -s -H "Authorization: Bearer $(cat data/token)" \
  -H 'Content-Type: application/json' \
  -d '{"instruction":"the Applications menu button","show_in_chat":true}' \
  http://127.0.0.1:8787/api/v1/bots/4/screen/ground
# Then open the bot's chat: a single collapsible group (capture / cross / notes inside).
# Open the group: each verdict row shows Sent / Returned + YES|NO badge.
```
