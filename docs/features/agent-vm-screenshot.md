# Agent → VM desktop screenshot

**Status**: in place  
**Key files**: `autonomous/services/{screenshot,x11_screenshot_worker,files,agent}.py`, `autonomous/pi_extensions/vm.ts` (`vm_screenshot`), `POST/GET …/screen/screenshot(s)`, `ToolGroup.vue`  
**Last updated**: 2026-12-11 (repair hallucinated `/tmp/…` image markdown → files/raw)

## User behaviour

- The agent can capture the screen of the bot's Docker desktop (**without an open UI**).
- `vm_screenshot` with `show_in_chat=true` (default): the tool result includes **image markdown** (via `files/share`). The model should paste it; the host also queues it on `pending_images_md` (same as `files_share_image`) so the assistant bubble still shows the capture if the model forgets.
- A tool-group event / nested preview may still exist for history; the product surface for the user is the **assistant bubble**. The agent must **not** tell the user to open the tool row.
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
- `vm.ts` and the built-in `tool_vm_screenshot` both call `POST …/files/share` when `show_in_chat` and put the markdown in the tool result (the screen API alone does not return markdown).
- `tool_execution_end`: auto-queue `files_share_image`, **show_in_chat** `vm_screenshot`, and MCP images onto `pending_images_md` (flush into the assistant bubble; settle flushes leftovers).
- The `vm_screenshot` tool text says **paste first** (one optional verifying `vm_look`; do not stack chat captures) — not « NEXT REQUIRED: vm_look ».
- After a real stroke, `spin_shot_needs_look` blocks the next `show_in_chat` screenshot until one `vm_look` (silent `show_in_chat=false` still allowed).
- After a `show_in_chat` capture, the host also steers (`_CHAT_SHOT_DELIVER_STEER`) and latches `chat_shot_pending` until the bubble has image markdown; further stacked chat screenshots and extra looks soft-gate until then. **Pointer** (drag/key/click/type) stays allowed for one corrective stroke while paste is still owed. Once delivered, `chat_shot_verify_needed` blocks another chat shot until a verifying `vm_look` that **positively confirms** colour/shape tokens from the user request (inconclusive looks do not clear it; a corrective `vm_key`/`vm_type`/`vm_hotkey` after `desk_surface_incomplete` unlocks one replacement shot). Silent `show_in_chat=false` shots are unaffected.
- After a mismatch/empty look, `spin_stroke_gated` refuses further `vm_drag` until `vm_key` / `vm_type` / `vm_hotkey` — **not** armed while `chat_shot_pending` (paste first). Desk verifying looks: empty surface **or** colour/shape tokens from the user request that disagree with the look (generic attribute check) set `desk_surface_incomplete` and steer a fix; one settle follow-up. Looks that report an active selection / marching ants / path outline are **not** blank-surface (WIP); colour mismatch is also suppressed while that selection is open so FG/BG chrome does not gate canvas strokes. Settle also kicks when `chat_shot_verify_needed` is still set (delivered shot never confirmed). Settle dispatcher priority: paste (chat-shot) → surface-fix/verify → finish-after-abort (one kick). Hard backstop: screenshot-without-reply abort (~60 tools).

## Pitfalls / non-regressions

- Desk **running** required.
- Restart the Pi session after updating `vm.ts` / hints (`DELETE …/messages` or stop_all) so the new instructions load.
- Don't reintroduce `attach_to_model`: the model tends to force it to `true` and saturated the image limit.
- Host auto-queue for `show_in_chat` screenshots is intentional — models often never paste; Expect needs the bubble image.
- Models may paste `files/raw` markdown with a **wrong bot slug**. Host `finalize_assistant` + chat `rewriteWorkspaceImages` rewrite to the current bot using the `path=` query — never treat a full `/api/v1/bots/…/files/raw?…` URL as a relative workspace path (that nested `path=api/v1/…` and broke `<img>`).
- Models also invent **`/tmp/autonomous-capture/….png`** (or bare filenames) instead of the share line. Host `repair_assistant_image_markdown` swaps those for the last `files/raw` markdown (`pending_images_md` / `last_chat_shot_md`). Clearing `chat_shot_pending` requires a **valid** `files/raw` image — a lone `![…](/tmp/…)` must not count. Vue must **not** rewrite absolute `/tmp`/`/home` paths into `files/raw` (404 thumbs).
- Do not force `NEXT REQUIRED: vm_look` after every chat screenshot — that reopened look/drag thrash and stacked captures without pasting.

## Quick check

```bash
curl -s -H "Authorization: Bearer $(cat data/token)" -X POST \
  http://127.0.0.1:8787/api/v1/bots/<bot>/screen/screenshot \
  -H 'Content-Type: application/json' -d '{"show_in_chat":true}'
python3 -m pytest tests/test_spin_latch.py tests/test_image_markdown_repair.py \
  tests/test_mid_run_assistant_bubble.py -q -k 'chat_shot or image or tmp or screenshot_queues'
```
