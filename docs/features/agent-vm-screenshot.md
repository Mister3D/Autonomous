# Agent → VM desktop screenshot

**Status**: in place  
**Key files**: `autonomous/services/{screenshot,x11_screenshot_worker,files,agent}.py`, `autonomous/pi_extensions/vm.ts` (`vm_screenshot`), `POST/GET …/screen/screenshot(s)`, `ToolGroup.vue`  
**Last updated**: 2026-12-11 (image in LLM reply bubble — no mid-tool image-only bubble)

## User behaviour

- The agent can capture the screen of the bot's Docker desktop (**without an open UI**).
- `vm_screenshot` with `show_in_chat=true` (default): the model pastes the share markdown into its **assistant reply bubble together with the text** (one message). The host queues the markdown and flushes it into that final reply if the model forgets — it must **not** open a separate image-only bubble when the tool ends.
- A nested preview may still exist under the expanded `vm_screenshot` tool row (history); the product surface for the user is the **assistant reply**.
- The Pi tool result text is guidance + id/url/path + markdown — the PNG bytes are **never** pasted into the LLM prompt.
- Pixel localisation / GUI vision → **`vm_ground`** (UI-TARS), not `vm_screenshot`.
- `show_in_chat: false` → silent capture (file only, no reply markdown).

## Implementation

- **X11 root** capture in the container via ctypes/`libX11` + stdlib PNG.
- Worker copied into `…/home/.autonomous/`, run by `docker exec`.
- Files: `data/bots/<bot>/home/.autonomous/screenshots/<uuid>.png`.
- API:
  - `POST /bots/:name/screen/screenshot` `{ show_in_chat? }` → meta + optional chat event;
  - `GET /bots/:name/screen/screenshots/:id.png` → PNG (auth).
- Chat event: `role=event`, `meta.kind=screenshot`, `meta.url=…` (absorbed into `ToolGroup`).
- `vm.ts` / `tool_vm_screenshot`: `POST …/files/share` when `show_in_chat`; markdown in the tool result.
- `tool_execution_end`: queue `files_share_image` / `vm_screenshot` / MCP images onto `pending_images_md`. For **`vm_screenshot` only queue** (set `chat_shot_pending`) — **do not** `ensure_assistant` + flush mid-tool. Flush on `message_end` / settle into the real reply bubble.
- After a real stroke, `spin_shot_needs_look` blocks the next `show_in_chat` screenshot until one `vm_look`.
- After delivery, `chat_shot_verify_needed` blocks another chat shot until a verifying `vm_look`.

## Pitfalls / non-regressions

- Desk **running** required.
- Restart the Pi session after updating `vm.ts`.
- Don't reintroduce mid-tool `ensure_assistant`+flush for `vm_screenshot` — that created the empty image-only bubble before the LLM text.
- `ChatPane` hides legacy assistant messages that are *only* desk-shot markdown (tool capture belongs under the `vm_screenshot` tool row; the reply bubble is text ± paste).
- Models may invent `/tmp/…` image URLs — `repair_assistant_image_markdown` swaps to the last share line.
- Don't force `NEXT REQUIRED: vm_look` after every chat screenshot.

## Quick check

```bash
python3 -m pytest tests/test_mid_run_assistant_bubble.py tests/test_spin_latch.py \
  tests/test_image_markdown_repair.py -q -k 'chat_shot or image or tmp or screenshot'
```
