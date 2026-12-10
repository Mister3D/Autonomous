# Interactive terminal (PTY)

**Status**: in place (interactive PTY + agent command mirror)  
**Key files**:
- `frontend/src/components/TerminalPane.vue` (+ `@xterm/xterm`, `@xterm/addon-fit`)
- `frontend/src/store.js` (`terminal` history + `terminalLive`)
- `frontend/src/sync.js` (`terminal.started` / `terminal.partial` / `terminal.created`)
- `autonomous/ptyws.py`
- `autonomous/wsproxy.py` (`/ws/terminal/<bot>`)
- `autonomous/services/terminal.py` (agent/CLI one-shot exec + SSE)
- `autonomous/cli.py` (`terminal_handler` MuxServer)
- Legacy API: `POST /bots/:name/terminal/exec` (one-shot, CLI)

**Last updated**: 2026-12-10 (Terminal tab mirrors agent exec live + take-over shell)

## User behaviour

- **Terminal** tab = **real shell** (login bash in the same container as the screen), not a command queue. Creating the VM opens both tabs.
- **Agent commands** (`vm_terminal_exec` / `POST …/terminal/exec`) also appear here: on open, recent log entries are painted as scrollback; while a command runs, `$ cmd` and stdout/stderr stream into the same xterm (SSE). A top bar shows the live command with **Stop** (same cancel as the tool card).
- **Take over**: type in the interactive bash below (separate PTY session in the VM). Agent one-shots keep running in their own `docker exec` until they finish or you **Stop** them; the human shell is for inspection, Ctrl+C on *your* processes, follow-up commands, editors, etc.
- TUI-compatible (`top`, editors, interactive input). `nano` is in the desktop image (rebuild); old VMs may not have it.
- No **Reconnect** button: when the tab is activated (`active=true`) the client reconnects / refits / focuses on its own.
- If the desk is **asleep**: "Waking desktop…" message then `POST /desk/wake` — not "create a desktop".
- xterm area in an orange accent frame (like the screen).

## Implementation

- Same-origin WS: `ws(s)://<host>/ws/terminal/<bot>`.
- Upgrade requires the web **session cookie** (sent automatically same-origin) or `Authorization: Bearer <API token>`. Unauthenticated clients get `401` before the 101.
- Server: `docker exec` TTY + stdin → WS frame bridge.
  - **Binary** frames = PTY bytes.
  - JSON **text** frames: `{"type":"resize","cols":N,"rows":M}` → `exec_resize`.
- Container user: `autonomous`, cwd `/home/autonomous/workspace`, `TERM=xterm-256color`.
- Frontend: `Terminal` + `FitAddon`, keystrokes sent as `Uint8Array`.
- Agent mirror (not the PTY bytes):
  - `terminal.started` `{run_id, command, timeout}` when exec begins;
  - `terminal.partial` `{run_id, command, output}` throttled (~250 ms) with so-far stdout/stderr;
  - `terminal.created` `{entry}` when finished (`entry.run_id` when from a live run).
  - Store keeps `state.terminal[bot]` (history) and `state.terminalLive[bot]` (in-flight).
  - `TerminalPane` writes ANSI-framed agent blocks into xterm; interactive PTY output continues in the same buffer.

## Pitfalls / non-regressions

- **Never** `let ws = None` in JS (ReferenceError, empty panel) — that was a real bug.
- xterm import: the Vite bundle exposes `Terminal` correctly; in Node CJS it is sometimes `default.Terminal`.
- Agent exec and the interactive PTY are **different** processes. Taking over does **not** attach stdin to the running `vm_terminal_exec`; use **Stop** to kill that command, then type in the shell.
- The old "composer + SQL log" mode is no longer enough for the UI; the `terminal/exec` API remains for the CLI **and** the agent (`vm_terminal_exec`, without a browser — see `agent-vm-terminal.md`).
- MuxServer must route `/ws/terminal/` **before** / in addition to `/novnc/`.
- Tool-card live output still uses `message.updated` via `patch_running_terminal_output`; the Terminal tab listens to SSE `terminal.*` — keep both wired.

## Quick check

```bash
python3 -m pytest tests/test_terminal_live_events.py tests/test_terminal_partial.py tests/test_terminal_exec.py -q
# UI: serve --dev → /b/<bot>/terminal → ask the bot to `echo hello` / `sleep 5`
# → see $ command + live output in the pane; type `pwd` in the shell; Stop cancels sleep.
```

1. `/b/<bot>/terminal` → coloured bash prompt (+ recent agent history when any).
2. `stty size` after resizing the window follows the cols/rows.
3. Leave the tab then come back → session restored without a manual button.
4. While the agent runs a shell tool, the Terminal tab shows the command and streaming output; typing still reaches the interactive shell.
