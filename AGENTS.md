# AGENTS.md

JarvisOS is a single-user AI engineering workstation: FastAPI + SQLite backend (`backend/app`), React/Vite frontend
(`frontend/`). Models reason; deterministic code owns anything irreversible. This file holds only what the code cannot
tell you.

## First rule: no caps

Remove every cap you meet and never add one: limits on length, number of items, steps, time or reasoning, and anything that
shortens, drops or hides content to make it fit. What does not fit is delivered another way (a complete file, reading in
parts), so that all of it arrives. The only exception is a cap that is extremely necessary, with the evidence in a `cap:` comment
beside it. `backend/tests/test_no_new_caps.py` refuses new ones.

## Setup and commands

Work on Linux (WSL2 Ubuntu on the maintainer's machine, Ubuntu in CI), in your own git worktree.
Never check out, switch or reset the canonical checkout the maintainer's app runs from; read fresh code there with
`git show` or `git grep` at the remote master ref.

```bash
python3 -m venv backend/.venv && backend/.venv/bin/pip install -r backend/requirements.txt -r backend/requirements-dev.txt
(cd backend && .venv/bin/python -m ruff check app tests)           # lint
backend/.venv/bin/python -m pytest -q backend/tests/test_packs.py   # focused tests, offline
scripts/test_backend_sharded.sh                                    # whole backend suite, 8 parallel file shards
(cd frontend && npm ci && npm run build)                           # static .mjs tests, then tsc and vite
```

- Run Python tests with `LANG=C.UTF-8 LC_ALL=C.UTF-8`. Compare a failing test with the same
  test on a clean `main` before blaming your change.
- In a worktree, symlink `frontend/node_modules` to the main checkout's instead of `npm ci`.
- CI also runs `scripts/check_*.py` and checks that generated files are current.
- Browser walks (`e2e/README.md`): build the frontend with `VITE_API_BASE_URL= npm run build`, then
  `node e2e/<walk>.mjs <evidence-dir> [<data-root-copy>]`.

## Conventions the code does not show

- **Schema** is additive SQLite in `backend/app/core/schema.py` and the per-owner `*_schema.py`; no Alembic. A new
  migration needs a new `CURRENT_SCHEMA_MIGRATION_ID` and, when tables or columns change, the digest/baseline in
  `backend/tests/test_migration_discipline.py` (rules: `docs/MIGRATIONS.md`).
- **Frontend `.mjs` tests assert literal strings and source patterns**: change a label, class or markup and its test in
  `frontend/tests/` together; add a new test file to the `build` chain in `frontend/package.json`.
- **Generated files are never edited by hand**: `docs/MODULES.md` (`python scripts/gen_modules.py`) and
  `frontend/src/api/generated` (`python scripts/generate_frontend_contracts.py`). CI fails on drift.
- **Every module directory has a `module.toml`**; keep it true.
- **Data root**: runtime data lives under `JARVISOS_DATA_ROOT`, never in the repository; code gets paths from
  `backend/app/core/paths.py` and tests isolate it automatically. Never point a process at the maintainer's live data root
  or start anything on port 8000 (the live app).
- **Packs**: project-specific content lives outside this repository, loaded
  through `JARVISOS_PACK_PATH`. The core and CI run without it; tests use the fake pack in
  `backend/tests/fixtures/packs/zephyr`.
- **External engineering tools**: the user can see and edit every supported native setting, the same ones the AI edits. A
  run shows its exact settings, who chose each (default, local model, chat, user), errors and logs, and can be rerun after
  a change. A tool spec lists the settings that are not yet editable, with reasons.
- **This repository is public.** No private project or customer names, IP, personal paths or machine names, credentials or
  real data in code, tests, fixtures, docs or commit messages. Never route around the leak guard.
- Tests run offline with fake or mock providers.
- `backend/tests/**/test_*_conformance.py` are frozen evidence: change them only when the task names that exact test.
- Windows launchers (`Start-JarvisOS*.cmd`, `scripts/*.ps1`) are not changed on Linux-only evidence; PARK the change.
- Out-of-scope ideas go to `docs/FUTURE_IMPROVEMENTS.md` as PARK items. No reports, handoffs or status notes in the
  repository.

## Never

1. `route_class="auto"` never executes an external provider.
2. Product AI calls go through `run_ai_task` and create an `ai_jobs` row.
3. The frontend never calls providers, Ollama, the filesystem or execution tools directly.
4. Safe defaults stay safe: paid AI disabled, budget zero, provider mode `fake`.
5. The local classifier is advisory; it owns no permission, provider, memory or sensitivity decision.
6. No secrets in logs, events, docs, fixtures, commits, model context or frontend responses.
7. Model output is a proposal until a user or a deterministic policy promotes it.
8. Never fabricate outputs, validators, metrics, screenshots or expected values; never skip, silence or relabel a test or
   gate.
9. Never enable GitHub auto-merge, force-push `main`, or change branch protection, rulesets or required checks.
10. Never add infrastructure, a framework or a dependency the accepted outcome does not need. Make the smallest
    sufficient change; delete dead code rather than wrap it, but never a capability in use.
11. The harness of the local chat never removes a tool or orders an answer (only the user's button and the runaway
    ceiling do).

If an accepted spec seems to require violating one of these, stop that change and report the conflict.

## When something fails

A failure is a lead, not a light to turn green.

1. Find out which is wrong: the work or the check.
2. Find the mechanism upstream that caused it, and what else it can break.
3. Look at how others solved it (installed libraries, GitHub, papers, Hugging Face) and reuse it; invent last.
4. Fix that mechanism once, as simply as covers what you proved. Do not patch a list of imagined cases.
5. Repair a check or tool that misfires; remove it only when it has no use left.
6. Green is not proof: run the real thing and read what it produced.

## Evidence by risk

- **Low** (docs, tests, copy, mechanical): the relevant tests and lint pass.
- **Medium** (feature code with tests): the above, CI green on the exact head, and one severe review of the diff.
- **High** (security, egress, credentials, migrations or data loss, supervisor/relay/sandbox, irreversible operations):
  the above, a full diff review by a second qualified session, and the mutation proven in the real environment.
- **UI changes**: an AI browser walk from `e2e/` over the changed surfaces, from a clean profile at `/` with visible
  controls only, passes **before** the maintainer is asked to look; attach its evidence. What depends on
  execution or hardware needs that execution, not a review.

## Where to look

| Question | File |
| --- | --- |
| Roles, spec lifecycle, PR/merge, supervisor, when to ask the maintainer | `docs/PROCESS.md` |
| Which module does what | `docs/MODULES.md` |
| Classes and functions of a file or directory, with lines | `scripts/code_index.py` |
| Architecture, authority boundaries, packs; durable decisions | `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` |
| Open specs, dependencies, implementation PRs | `docs/specs/STATUS.md` (template: `docs/specs/SPEC_TEMPLATE.md`) |
| Data-root recovery | `docs/DATA_ROOT_RECOVERY.md` |
| Resuming or taking over work | `python3 scripts/devctx.py recover` |
