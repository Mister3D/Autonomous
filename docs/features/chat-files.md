# Chat file attachments

**Status**: in place  
**Key files**:
- `frontend/src/components/ChatPane.vue` (+ picker, drag & drop, bubbles)
- `frontend/src/api.js` (`uploadChatFile`)
- `autonomous/services/files.py` (`save_chat_upload`)
- `autonomous/services/chat_attachments.py` (normalize + agent prompt)
- `autonomous/api/bots.py` (`POST /bots/:name/chat/files`)

**Last updated**: 2026-12-11 (lightbox: no border-radius clipping; close × centred)

## User behaviour

- Composer **+** button → system file picker (multiple).
- **Drag and drop** onto the conversation area → same attachments.
- Storage: `~/files/upload/<uuid>/<user_file_name>` (name collision = different UUID).
- In the thread: images (pasted **or** uploaded `.png`/`.jpg`/…) and other file cards sit **inside** the message bubble (same chrome as the text), not as a naked strip beside a floating timestamp. Image-only messages still get a bubble shell. The bubble is `max-content` capped by `max-width` (shell hugs content). The timestamp stays beside the bubble (absolute, vertically centred) as before. Pasted/uploaded thumbs are **100px tall**, no nested border/frame — just the rounded image on the bubble background. Clicking a thumb opens the **lightbox** (never a download); non-image file cards still download. Lightbox: **pas** de `border-radius` / `overflow:hidden` sur le frame (captures bureau non rognées) ; croix fermer = SVG (pas le glyphe `×`, mal centré selon la police).
- Pasting an **image** (Ctrl+V) remains the vision flow (`chat-attachments/`), distinct from uploaded files.
- The agent receives **absolute paths** (host + VM) — never `~/files` (Pi runs as the host user, so `~` points to that user's home → ENOENT). The VM path is `/home/autonomous/workspace/…` (same private folder).

## Implementation

- `POST /api/v1/bots/:name/chat/files` multipart `file` → `{ type, name, path, url, size }`.
- `POST /messages`: `attachments` = mix of image URLs (str) and file objects.
- No cap on the number of attached files; each file ≤ 10 GB (chat drop and the Files tab). Pasted images: ≤ 100 MB each, at most 16 per message. The model does not receive those originals: see [`pi-agent.md`](./pi-agent.md).

## Pitfalls

- Don't overwrite a file with the same name: always a UUID folder.
- Show `name` in the UI, never just the UUID.
- The **Files** inspector tab remains available via the Manage menu (the composer + no longer opens the panel).
- Lightbox zoom: ne pas remettre `border-radius` + `overflow:hidden` sur `.img-lightbox-frame` — ça coupe les coins des captures plein écran.

## Quick check

```bash
pytest tests/test_chat.py -q
# UI: + → PDF → Send → white card (PDF icon + name + "PDF"); ls data/bots/<bot>/home/upload/
```
