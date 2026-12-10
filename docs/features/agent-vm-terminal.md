# Agent → VM terminal (server)

**Status**: in place (one-shot exec; interactive PTY = UI tab only)  
**Key files**: `autonomous/services/terminal.py`, `autonomous/services/gui_input.py`, `autonomous/services/agent_runtime/tools.py`, `autonomous/pi_extensions/vm.ts`, `POST /bots/:name/terminal/exec`  
**Last updated**: 2026-12-10 (shell soft-gate = pointer injectors only; apt/which stay free)

## User behaviour

- In the chat, the Pi agent runs commands (`date`, `curl`, `ping`, everything else) **in the VM** via `vm_terminal_exec`. Without a desktop, the tool requests the VM and waits. It does not invent the output.
- The desk user `autonomous` has **passwordless sudo**. Installing packages (`sudo apt-get install -y …`) for the task is normal. The agent must not invent an “I don’t have permission / authorize apt” story, and must not `ask_approval` for ordinary VM installs. The only desk gate is `vm_request_desk`.
- Opening a GUI app then showing a capture: procedure is on the `vm_terminal_exec` / `vm_screenshot` tool descriptions (`command -v`, `DISPLAY=:1`, no stderr redirect on first try, paste markdown into the reply). Do not claim success from a silent `exit_code=0`. Pixel check → `vm_look` (not inventing from `vm_screenshot`, which never sends the PNG to the model).
- When the task needs a **desktop application** (calculator, drawing, spreadsheet, …), install/launch a **real packaged app**. Do not write a one-off Tk/Qt/pygame/scripted-canvas mini-app that fakes that tool (same idea as « empty `libreoffice --calc`, never a hand-built `.ods` » on the tool description). The server **refuses** those DIY payloads in `vm_terminal_exec` and `files_write` (`diy_desktop_refused`), including headless batch APIs that bypass the desk UI (`gimp -b` / Script-Fu, inkscape `--export-*`; LibreOffice `--headless` convert stays allowed) **and** pixel/image synthesis that builds the deliverable outside the GUI (`PIL`/`ImageDraw`, cairo, Wand, ImageMagick `-draw`, raw pixel loops). Plain `import PIL` / version checks and ordinary `convert … -resize` stay allowed. If that app’s UI is unusable after a few tries (toolbar icon hunt), switch to menus/keyboard or another packaged app of the same kind — do not thrash or DIY. Prefer `vm_screenshot` (paste markdown) over `gnome-screenshot` / `scrot` files for the user-facing capture; after a user-facing capture or a canvas stroke, **one `vm_look`** must verify colour/shape before the reply. Do not analyse desk PNGs with PIL / ImageMagick / python pixel loops to choose clicks — that is `vm_look` / `vm_ground`.
- **Using** a native GUI (press calculator buttons, menus): `vm_ground` → `vm_click` / `vm_drag` / `vm_type` / `vm_key`. The shell is for install, launch, and checks. `vm_terminal_exec` and `POST /bots/:name/terminal/exec` **refuse** `xdotool`, `ydotool`, and `xte` before the desk wakes, including wrappers (`sudo`, `env`, `setsid`, `bash -c`, `eval`, command substitution used as the program). The error tells the agent to use those GUI tools. Installing `xdotool`, `ydotool`, `xte`, or `xvkbd` with `apt`, `apt-get`, `dnf`, `yum`, `pacman`, or `pip` is refused too. Process checks (`command -v`, `pgrep`, `ps`, `which`) and unrelated installs still run. `wmctrl` stays a window check. Canvas or drawing is `vm_ground` + `vm_drag` (or `vm_click`), never a shell pointer. Spreadsheet cells: Name Box or keyboard in the GUI, then `vm_type` — not the shell and not a look loop. Signup / captcha walls are Chrome GUI (`browser_*` + `vm_*`), not curl/CLI — see the same tool descriptions. See [`grounding.md`](./grounding.md) and [`pi-agent.md`](./pi-agent.md).
- Calls are made **server-side** (`docker exec`) — **no open UI** is needed.
- While a `vm_terminal_exec` is running, the tool row / folded live line shows **elapsed / timeout** (e.g. `26s / 30s`) from `meta.args.timeout` (default **30** s when omitted, max 600). **Stdout/stderr stream into the card** as the command runs (`message.updated` every ~250 ms, `meta.partial=true`): the folded live strip and the open tool row show the so-far output; the final tool end still replaces it with the complete clipped log.
- The same live stream also feeds the **Terminal** tab (`terminal.started` / `terminal.partial` / `terminal.created` SSE): the human sees `$ command` and output in the pane, and can **type in the interactive PTY** (separate bash in the VM) or **Stop** the in-flight one-shot. See [`terminal-pty.md`](./terminal-pty.md).
- There is **no host bash**: Pi always starts with `--exclude-tools bash`. To act on the Autonomous host machine itself, the operator gives credentials via the vault (or works outside Autonomous).
- Pi VM tools:
  - `vm_desk_status` — capability + desk state (if not ready → says to call `vm_request_desk`, **without** posting the card);
  - `vm_request_desk` — card + **blocking wait** until desk `running` / refusal (like the vault);
  - `vm_terminal_exec` / `vm_screenshot` — if the desk is absent, they request the desktop and **wait** too (then retry).
- VM prerequisite: desk **running** (or **sleeping** → the tool waits). One creation gives the shell and the screen (`capability=screen`). `terminal` is still read as "VM present" for old rows. A chat message does not start the VM.
- Desk `sleeping`: the VM tools wake it. The server inserts one `vm_wake` tool card and blocks that tool until the container is up; the model does not check or call it. **Don't** re-post a `vm_request_desk` card just for that. `POST /desk/wake` (Screen **Wake**) and the Terminal tab wake with no card.

## Implementation

- `term_svc.exec_command`: `docker exec … timeout -k 5 <seconds> bash -lc` inside the desk container. The host closes the pipes at the deadline, so a stuck read cannot keep the tool running. The Pi tool aborts its own HTTP call 15s after that deadline if the reply never arrives.
- GUI input drivers are rejected in `tool_vm_terminal_exec` and again in `exec_command` (`gui_input_refusal`, code `gui_input_refused`) before `ensure_awake_for_tool`. A refused command does not wake the desk and does not run in the container. The catalogue sentence in `vm.ts` matches that rule.
- `GET /bots/:name/desk` exposes `pending_request_id` / `pending_state` for agent polling.

## Pitfalls / non-regressions

- Agent one-shots are **not** the Terminal tab's WebSocket PTY (different `docker exec`). The tab mirrors their I/O over SSE and keeps a separate interactive bash for take-over.
- A `timeout` of 300s must end the tool around that mark. Killing only the `docker exec` client leaves the command alive in the VM and the chat on "en cours". The tool result then says `[timeout after Ns] The timeout stopped this command.` A click on **Arrêter l’outil** says `[user stopped] The user stopped this command.`
- Don't make `vm_request_desk` return immediately after the card: the agent would carry on for nothing.
- Restart the Pi session after changing `vm.ts`. The refusal is in Python, so a description-only edit is not what blocks `xdotool`.
- Do not treat every mention of `xdotool` as injection. `command -v xdotool`, `pgrep`, and `ps` must still reach the VM. `sudo apt-get install -y xdotool` must not: that install is how a run then flooded the desktop with `mousemove`. Unrelated installs (`curl`, a real application) still run.
- A long streak of shells that **invoke** `xdotool`, `xte`, or `wmctrl` other than `-a` (including `sudo`, `timeout`, `bash -c`, and `$(…)`, whether the tool succeeds or errors) is a spin: steer at 4 and 6, soft-gate further **pointer-injection** shells at last, then abort together with `vm_look` / `vm_ground` at 40. Ordinary shells (`apt` / `apt-get` / `which` / `command -v` / `grep` / `echo`, …) **never** share that soft-gate — including after the desk GUI is active — so search/install stays usable during a pointer task. Abort totals still count pointer-synth only. After the last look-spin steer, further looks are soft-gated until typed text, or a real drag **plus one verifying `vm_look`**. `wmctrl -a` is not that spin. See [pi-agent.md](./pi-agent.md).
- Failed `vm_ground` results nudge: menus / `vm_key` chords (`Ctrl+N`, `Alt+F`) — stay on the current app until one `vm_look` shows it cannot finish; then kill and switch once. A second successful `setsid` desktop launch in the same task gets an anti-hop APPROACH steer; a third `setsid` is refused (including after GUARD resume). Streaks of `vm_key` or `vm_click` without real pointer progress soft-gate further keys/clicks (same 4 / 6 family; toolbar clicks and micro/duplicate drags do not clear look/key gates). `vm_drag` results remind to `wmctrl -a` + drag on the document/canvas if the stroke did not appear.

## Quick check

```bash
python3 -m pytest tests/test_diy_desktop.py tests/test_gui_input_refusal.py tests/test_terminal_exec.py tests/test_steers_spin.py tests/test_spin_latch.py tests/test_prompt_architecture.py tests/test_agent_runtime.py -q
```
