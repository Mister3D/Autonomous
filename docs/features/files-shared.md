# Files (`~/files`)

**Status**: in place  
**Key files**:
- `frontend/src/components/LibraryPane.vue` (**Files** inspector tab)
- `frontend/src/api.js` (`listFiles`, `uploadFile`, `mkdir`, `moveFile`, `downloadUrl`, `zipUrl`, `deleteFile`)
- `autonomous/services/files.py` (`zip_directory`)
- `autonomous/api/bots.py` (`/files`, `/files/upload`, `/files/mkdir`, `/files/move`, `/files/download`, `/files/zip`)
- `autonomous/services/desk.py` (mounts files + workspace; legacy `shared` alias)

**Last updated**: 2026-12-04 (ZIP job status uses the job's home for zip_limits)

## User behaviour

- Inspector: tab renamed **Files** (i18n key `panel.files`).
- UI root = `~/files` (breadcrumb with folder icon). This folder is **private to the bot**. Other bots do not see it. Shared household memory (`memory_*`) is a different feature and keeps its name.
- **Icon-only** actions in `files-head`: **download current folder as ZIP** (archive document + accent zipper SVG; **custom tip** teleported to `body` with `position: fixed` + `z-index: 10000` so it is not clipped by `.inspector-body` nor covered by the conversation card), create folder, upload file(s) (arrow **into** the tray so it reads as send-to-server, not fetch).
- Drag & drop of files onto the panel.
- Folder creation: **inline form** (not `window.prompt` — often blocked → "it doesn't work").
- List: accent-themed folder/file icons; **size** (B / KB / MB / GB) for files **and folders** (recursive total) to the right of the name. Hover the name → **custom tip only when the label is truncated** (ellipsis); no tip when the full name already fits. Root crumb is icon-only (`aria-label` only, no tip).
- **Click a file** → download (no separate download icon). **Click a folder** → enter it.
- **ZIP**: the download icon in the head archives the **folder you are in** (root → `files.zip`, subfolder → `<name>.zip`). Symlinks skipped. **Preflight** refuses before compression when over the caps (defaults **2 GB** uncompressed / **50 000** files — editable under **Settings → Générale → ZIP des dossiers**) and shows the limit in the error. Otherwise an async job runs with a progress bar, then the browser downloads the archive.
- **Delete**: arm → check confirm (same pattern as Manage / Settings), then delete.
- **Drag & drop**:
  - OS files onto the panel, a **folder row**, a breadcrumb crumb (incl. root `~/files`), or `..` → upload into that directory;
  - an existing library entry onto a folder / crumb / `..` → `POST /files/move` (basename kept).
- Content synced with the VM under `~/files` (and `~/workspace`, same volume). `~/shared` is the same private folder, kept so Chrome downloads and `autonomous-hook` still resolve.
- **Live list**: agent/UI writes (`files_write` / mkdir / upload / delete / move) emit SSE `files.changed` → the Files tab reloads quietly (debounced). No interval poll — shell/`vm_terminal_exec` writes that skip the files API are not auto-detected until the next API mutation or manual navigation.
- **Not "inside" the VM**: host bind mount → if the desktop goes to sleep (`docker stop`) or is destroyed, the files **remain**. Only a **desktop reset** (or manual deletion of the host folder) erases them.

## Implementation

- Host root: `data/bots/<bot>/home/` (= former desk "home").
- API paths relative to this root; `files/` or `~/files/` prefixes accepted then normalised. Legacy `shared/` and `~/shared/` still resolve to the same root.
- `files._notify_changed` → `BUS.publish("files.changed", {bot, op, path})`; UI `state.filesFeed` + `LibraryPane` debounce reload.
- Upload: `POST /api/v1/bots/:name/files/upload?path=.` multipart field `file`, at most **10 GB** per file. The client **must not** set `Content-Type: application/json` on `FormData` (breaks the boundary → opaque `Failed to fetch` / empty body). Snapshot `dataTransfer.files` synchronously on drop; OS drops on a file row upload into the **current** folder (folder rows / crumbs still target that directory).
- Text content (agent): `GET|PUT /api/v1/bots/:name/files/content` — see [`agent-files.md`](./agent-files.md).
- Mkdir: `POST /api/v1/bots/:name/files/mkdir` JSON `{ "path": ".", "name": "dossier" }`.
- Move: `POST /api/v1/bots/:name/files/move` JSON `{ "src": "a.pdf", "dest": "CV" }` — moves into directory `dest`, keeps basename; refuses self/descendant and name clashes.
- ZIP: `GET …/files/zip/check?path=` → `{ok, bytes, entries, max_bytes, max_entries, code?, message?}` (`files.zip_check`). UI refuses up front when `ok` is false. `POST …/files/zip` → async job (`start_zip_job`); poll `GET …/files/zip/jobs/:id` then `…/download`. Sync `GET …/files/zip?path=` still works (preflight first). Caps from settings `files.zip_max_bytes` / `files.zip_max_entries` (defaults 2 GB / 50 000; no symlinks).
- Folder `size` = recursive byte sum (capped walk) from `list_dir`.
- New desks: three Docker `Mount`s on the same source → `/home/autonomous/files`, `/home/autonomous/workspace`, and `/home/autonomous/shared` (legacy alias, not shared with other bots).
- Already running VMs: `serve` start calls `ensure_files_aliases` **before** stale-run recovery, so a Pi restarted by an update sees `~/files` immediately (`ln -sfn workspace /home/autonomous/files` once, marker `home/.autonomous/files-alias`). Sleeping desks get the same link on wake. The prompt forbids `~/shared` / `/home/autonomous/shared` in commands and replies. Older desks may still show that directory (Chrome downloads); bots must ignore it.

## Pitfalls / non-regressions

- Don't reintroduce `window.prompt` / `confirm` for critical UI flows — use arm → check for delete.
- Don't put a redundant download icon next to the row: a normal click on a file downloads.
- Action buttons = icons only (`aria-label` mandatory). Hover tips are the custom teleported bubble — **never** browser `title` / native tooltips on ZIP, mkdir, upload, or delete.
- File names: `_safe_filename` sanitisation (no `/`, no `..`).
- Internal DnD must not treat the drag as an OS file upload (check `application/x-autonomous-file` first).
- `zip_job_status` must call `zip_limits(home=job.home)` — never the process default home. Tests (and any non-default `AUTONOMOUS_HOME`) otherwise hit `sqlite3.OperationalError: no such table: settings`.

## Quick check

1. Files tab → archive+zipper / folder+ / upload icons visible; folder sizes shown.
2. Create a folder via the inline field → appears in the list **and** in `ls ~/files` (or `~/workspace`) in the container.
3. Click a PDF → download starts; drag it onto another folder / root crumb → moved.
4. Open a folder → ZIP icon → progress bar → browser downloads `<folder>.zip`. Oversize folder → error with the configured limit before compression starts. Settings → Générale can raise/lower the caps.
5. Delete → check confirm → gone.

```bash
python3 -m pytest tests/test_files.py -q
```
