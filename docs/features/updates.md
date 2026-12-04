# Self-update (git channel)

**Status**: in place  
**Key files**: `autonomous/services/updates.py`, `autonomous/api/setup_routes.py` (`/setup/update*`), `frontend/src/components/SetupPanel.vue`, Settings → General  
**Last updated**: 2026-12-04 (Update falls back to sys.executable when .venv is absent)

## User behaviour

- On the ready home (`/` tagline), the status card row reads `Autonomous - {branch} - {version}` with a refresh icon and a green **Up to date** pill. When the remote tip’s `__version__` is newer, the row adds `→ {latest}` and **Update** replaces the pill. A dirty or diverged tree shows **Force** on that row. Hidden if the install is not a git checkout. `GET /setup/update` includes `version` and `latest_version`.
- The same update card stays at the bottom of the incomplete setup checklist (`/setup`, or home while required items are missing), so you can apply an update before finishing config.
- **Check** forces a remote check (otherwise results are cached **24 h** under `$AUTONOMOUS_HOME/update-check.json`). The home line also keeps that result in the browser (`localStorage`) for the same 24 h, so a page load does not call `/setup/update` again and the line does not pop in late. Changing the branch or the remote URL drops that copy. After an apply, it is dropped so the restarted page checks once.
- **Update** fast-forwards to `<remote>/<branch>`, runs `npm ci` + `npm run build` in `frontend/`, `pip install -e .` in the venv, then **restarts** `autonomous.service` via `systemctl` when a unit is active (delayed ~2 s). Manual restart if no unit. If the remote history was rewritten (a force-push: the local commit is not an ancestor of the remote tip) and the tree is clean, Update resets the branch to that tip instead of aborting on `merge --ff-only`. Untracked files stay. The home card shows the update log: each command and its output.
- **Force** (home card, next to a dirty or diverged state, including the “local changes” error) and **Force update** (Settings → General → Updates) do the same rebuild, but first discard local commits and tracked edits (`git checkout -f -B <branch> <remote>/<branch>`) and untracked files (`git clean -fd`, ignored paths such as `data/` and `.venv` stay). Use it when a fast-forward cannot apply — a dirty tree, or a rewritten local commit.
- Settings → General → **Updates**:
  - **Repository URL** (optional): empty keeps `origin`; a fork URL configures a dedicated git remote named `updates`. Only `https://`, `ssh://`, or `git@…` — applying an update from that remote runs `npm`/`pip` and may restart the service (**code execution**).
  - **Branch**: presets Stable (`main`) / Pre-release (`dev`) / Custom (any valid branch name). Leaving `main` asks for confirmation. Returning to `main` is refused when the DB has migration versions absent from that branch (`migrations_ahead`). Versions 1–22 folded into `001_schema.sql` do not count when that file is on the target branch.

## Implementation

- Setting keys: `update.channel` (branch name), `update.remote_url` (optional). Changing either via generic `PUT /settings` is rejected — use `PUT /setup/update`.
- Fetch/apply use remote `updates` when `update.remote_url` is set, otherwise `origin`.
- Apply is a background job (`setup.self_update` on bot `_setup`). A normal apply requires a clean tree and a fast-forward. `POST /setup/update/apply` with `{ "force": true }` skips that and resets to the remote tip. No user-supplied shell.
- Restart tries `systemctl`, `systemctl --user`, then `sudo -n systemctl` for the first active unit among `AUTONOMOUS_SERVICE_NAME`, `autonomous.service`, `autonomous`.

## Pitfalls / non-regressions

- Do not hide the update UI behind `setup.ready` — operators on a fresh install must be able to pull before LLM/desk are configured.
- Dirty tree → a normal apply returns 400 `dirty`; the home card explains it and offers **Force**.
- Non-git installs (no `.git`) → UI shows unavailable; no fake update path.
- Do not allow channel / remote_url flips through `set_many` without the migration / confirm guards. Do not treat squashed ints 1–22 as `migrations_ahead` when the target tree contains `001_schema.sql`.
- After apply, expect the HTTP process to die if systemd restart succeeds — the job log may truncate. The UI must **not** show `NetworkError`: on job `done` (or a fetch drop while applying), poll `/api/v1/health` then `location.reload()`.
- Frontend build on install (`install.sh`) and apply (`updates.py`) must **not** hide npm/Vite output: no `--loglevel=error` / `--silent` — deprecation and build warnings belong in the log. Prefer a clean Vite build (no `api.js` dual static/dynamic import reporter; `i18n.js` / `store.js` import `api` statically; `vite.config.js` sets `chunkSizeWarningLimit: 2000`) so a warning in the log is a real signal.
- `frontend/package.json` uses `vue-i18n` **^11** (Composition API, `legacy: false`) and `allowScripts.esbuild` so npm 11+ does not warn on `esbuild`’s postinstall during `npm ci`.
- Pip step: `project.license` must be an SPDX string (`AGPL-3.0-only`) with `license-files`, not a TOML table / License classifier. The remaining editable-install `BuildBackendWarning` is emitted inside pip’s isolated build env (so `PYTHONWARNINGS` cannot silence it) — `_SetuptoolsLogFilter` strips that multi-line block from the job log.
- Branch names are validated (`[A-Za-z0-9._/-]`, no `..`); remote URLs must be `https://` / `ssh://` / `git@…` (`http://` and `git://` rejected).
- Do not point `update.remote_url` at a repo you do not control.
- Fetch always uses an explicit refspec (`+refs/heads/<branch>:refs/remotes/<remote>/<branch>`). A plain `git fetch origin dev` does **not** create `origin/dev` on single-branch / shallow clones — that used to surface as « Branch dev is not on the repository » after `git clone --depth 1` / `--single-branch`. `install.sh` clones with `--no-single-branch` and widens `remote.origin.fetch` on re-run.
- Apply prefers `.venv` (creates it when possible). If the repo has no `.venv` — common when the hub was installed into the system interpreter / another venv — Update uses **`sys.executable`** for `pip install -e .` and does **not** fail with « .venv missing — re-run install.sh ».

## Quick check

`GET /api/v1/setup/update` → `{ channel, version, latest_version, remote_url, origin_url, available, behind, cached, … }`.  
`POST /api/v1/setup/update/check` forces refresh.  
`PUT /api/v1/setup/update` with `{ "channel": "dev", "confirm_dev": true }` and/or `{ "remote_url": "https://github.com/you/Autonomous.git" }` (empty string clears the custom remote).
