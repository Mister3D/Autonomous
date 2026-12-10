# Agent rules (details)

Complement to [`README.md`](./README.md) (the README remains the **first** file to open).

## Obligations

1. **Read** `docs/README.md` then the `features/` notes for the topic.
2. **Discover the Vue UI**: skim [`features/vue-components.md`](./features/vue-components.md) on every docs onboarding. UI work → open the listed components / feature notes before adding files under `frontend/src/components/`.
3. **Document** every behaviour change in `docs/features/` (even a "small" one). New/renamed/removed Vue component → update `vue-components.md` in the same change.
4. HTTP API changed → also `docs/API.md` (summary); runtime truth = `/api/openapi.json`.
5. Doc backlog: if tasks had already been given → catch up on the notes before piling on new vague work.
6. **Bump the patch on every commit.** In the same commit, increment the third number of the app version in both `autonomous/__init__.py` (`__version__`) and `pyproject.toml` (`[project].version`) so they stay identical. Example: `0.1.0` → `0.1.1`. Docs-only commits count. Leave minor and major alone unless the user asks. Do not bump `frontend/`, `companion/`, or `avatar/` package versions for this.

## `features/*.md` note format

```markdown
# Title

**Status**: in place | partial | obsolete  
**Key files**: …  
**Last updated**: YYYY-MM-DD

## User behaviour
## Implementation
## Pitfalls / non-regressions
## Quick check
```

## Product reminders

- Chat with the human in **French** when they ask for it (user preference).
- **Source code, tests, agent prompts, and `docs/features/`** stay in **English** (open-source / international). UI copy → `frontend/src/locales/{en,fr}.json` (and backend `autonomous/locales/` when used).
- No package installs (`apt`/`pip`/global npm…) without agreement.
- No PowerShell without permission.

## Testing (mandatory — this is not prod)

This repo runs in **local dev**. After every behaviour change (API, service, UI):

1. **Run the modified program** (not a separate throwaway script): targeted `pytest` if it exists, otherwise `curl` / UI on `serve --dev`.
2. Reproduce the relevant **user path** (e.g. create a bot, tick Manager, patch Details).
3. If it breaks: fix it **before** saying it's fine. Don't settle for "it compiles".
4. Record the check in the `features/` note ("Quick check" section).

Skip a test only if it is truly impossible (no binary, external dependency down) — and tell the user explicitly.

**Manual chat / MCT benches**: launch only via [`manual-chat-tests-runner.md`](./manual-chat-tests-runner.md) (`numbered_run.py`, sequential, hard-stop, streak×3). Catalogue of prompts: [`manual-chat-tests.md`](./manual-chat-tests.md).

## Forbidden

- Reinventing an already documented flow without reading the note.
- UX fix only in the chat, with no trace in `docs/features/`.
- Confusing the `docker/desktop/` sources with the binary **inside** the container (often stale).
- Writing secrets at the repo root (`TOKEN`, `.env` with keys, copies of `data/token`). Every secret → `$AUTONOMOUS_HOME` (see `SECURITY.md`).
- Shipping a feature / fix **without having exercised it** (API or UI) while `serve --dev` is running.
