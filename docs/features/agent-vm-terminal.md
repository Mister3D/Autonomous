# Agent → VM terminal (server)

**Status**: in place (one-shot exec; interactive PTY = UI tab only)  
**Key files**: `autonomous/services/terminal.py`, `autonomous/services/gui_input.py`, `autonomous/services/agent_runtime/tools.py`, `autonomous/pi_extensions/vm.ts`, `POST /bots/:name/terminal/exec`  
**Last updated**: 2026-12-10 (also refuses installing xdotool, ydotool, xte, and xvkbd)

## User behaviour

- In the chat, the Pi agent runs commands (`date`, `curl`, `ping`, everything else) **in the VM** via `vm_terminal_exec`. Without a desktop, the tool requests the VM and waits. It does not invent the output.
- The desk user `autonomous` has **passwordless sudo**. Installing packages (`sudo apt-get install -y …`) for the task is normal. The agent must not invent an “I don’t have permission / authorize apt” story, and must not `ask_approval` for ordinary VM installs. The only desk gate is `vm_request_desk`.
- Opening a GUI app then showing a capture: procedure is on the `vm_terminal_exec` / `vm_screenshot` tool descriptions (`command -v`, `DISPLAY=:1`, no stderr redirect on first try, paste markdown into the reply). Do not claim success from a silent `exit_code=0`. Pixel check → `vm_look` (not inventing from `vm_screenshot`, which never sends the PNG to the model).
- **Using** a native GUI (press calculator buttons, menus): `vm_ground` → `vm_click` / `vm_drag` / `vm_type` / `vm_key`. The shell is for install, launch, and checks. `vm_terminal_exec` and `POST /bots/:name/terminal/exec` **refuse** `xdotool`, `ydotool`, and `xte` before the desk wakes, including wrappers (`sudo`, `env`, `setsid`, `bash -c`, `eval`, command substitution used as the program). The error tells the agent to use those GUI tools. Installing `xdotool`, `ydotool`, `xte`, or `xvkbd` with `apt`, `apt-get`, `dnf`, `yum`, `pacman`, or `pip` is refused too. Process checks (`command -v`, `pgrep`, `ps`, `which`) and unrelated installs still run. `wmctrl` stays a window check. Canvas or drawing is `vm_ground` + `vm_drag` (or `vm_click`), never a shell pointer. Spreadsheet cells: Name Box or keyboard in the GUI, then `vm_type` — not the shell and not a look loop. Signup / captcha walls are Chrome GUI (`browser_*` + `vm_*`), not curl/CLI — see the same tool descriptions. See [`grounding.md`](./grounding.md) and [`pi-agent.md`](./pi-agent.md).
- Calls are made **server-side** (`docker exec`) — **no open UI** is needed.
- While a `vm_terminal_exec` is running, the tool row / folded live line shows **elapsed / timeout** (e.g. `26s / 30s`) from `meta.args.timeout` (default **30** s when omitted, max 600).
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

- This is **not** the Terminal tab's WebSocket PTY.
- A `timeout` of 300s must end the tool around that mark. Killing only the `docker exec` client leaves the command alive in the VM and the chat on "en cours". The tool result then says `[timeout after Ns] The timeout stopped this command.` A click on **Arrêter l’outil** says `[user stopped] The user stopped this command.`
- Don't make `vm_request_desk` return immediately after the card: the agent would carry on for nothing.
- Restart the Pi session after changing `vm.ts`. The refusal is in Python, so a description-only edit is not what blocks `xdotool`.
- Do not treat every mention of `xdotool` as injection. `command -v xdotool`, `pgrep`, and `ps` must still reach the VM. `sudo apt-get install -y xdotool` must not: that install is how a run then flooded the desktop with `mousemove`. Unrelated installs (`curl`, a real application) still run.
- A long streak of shells that **invoke** `xdotool`, `xte`, or `wmctrl` other than `-a` (including `sudo`, `timeout`, `bash -c`, and `$(…)`, whether the tool succeeds or errors) is a spin: steer at 8 and 16, then abort together with `vm_look` / `vm_ground` at 40. `wmctrl -a` (focus a window) is not that spin. `echo` batches, `apt-get`, and `command -v xdotool` are not either. The look-loop steer names only `vm_key` / `vm_type` / `vm_drag` / `vm_click` and one screenshot — never « a different tool » or the shell. See [pi-agent.md](./pi-agent.md).

## Quick check

```bash
python3 -m pytest tests/test_gui_input_refusal.py tests/test_terminal_exec.py tests/test_steers_spin.py tests/test_prompt_architecture.py tests/test_agent_runtime.py -q
```
