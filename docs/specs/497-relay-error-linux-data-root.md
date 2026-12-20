# 497 — Real Relay launch error in supervisor panel & Linux data-root fix (`RELAY-ERROR-LINUX-DATA-ROOT-1`)

Status: in_review
Depends on: none
Per il maintainer: mostra l'errore reale e breve di Relay nel pannello supervisore e corregge il percorso dati Linux fuori dal repository.

## Goal

After this slice, two early supervisor/runtime defects from directive `L20261220143659-51f9` item 5 are fixed:
1. When a Relay launch or resume fails immediately (pre-session failure or session without turns), the supervisor state persists a concise, redacted, deduplicated real error summary (building on the stderr tail kept by `#607`), `scripts/relay_observe.py::snapshot` and `backend/app/modules/coding/relay_monitor.py::snapshot` expose it as a structured field (`launch_error`), and `frontend/src/components/coding/RelayMonitorPanel.tsx` displays that real error short and once instead of a generic message, clearing it once a subsequent launch succeeds.
2. `backend/app/core/config.py` stops defaulting `DEFAULT_DATA_ROOT` to `Path(r"C:\JarvisOS")` on POSIX/Linux (where it resolves as a relative directory literally named `C:\JarvisOS` inside the repository and creates a stray `jarvisos.db`), using an absolute POSIX user data directory outside the repository on non-Windows systems while keeping `Path(r"C:\JarvisOS")` on Windows.

## Why

Directive `L20261220143659-51f9` item 5 schedules this fix early (with steps 2–3 of `L20261220080156-42df`). Today `#607` already captures and redacts the stderr tail of immediate Relay launch failures in `scripts/relay_continuity_supervisor.py`, but the Coding supervisor panel (`RelayMonitorPanel.tsx`) never receives or renders that real error, leaving the operator with a generic status message. Separately, `backend/app/core/config.py:6` hardcodes `DEFAULT_DATA_ROOT = Path(r"C:\JarvisOS")`, which on Linux silently creates `C:\JarvisOS/jarvisos.db` inside the repository whenever a script or backend process starts without `JARVISOS_DATA_ROOT`.

## Removes or replaces

Extends the existing supervisor launch-error propagation (`scripts/relay_continuity_supervisor.py` → `scripts/relay_observe.py::snapshot` → `backend/app/modules/coding/relay_monitor.py::snapshot` → `frontend/src/components/coding/RelayMonitorPanel.tsx`) and fixes `backend/app/core/config.py::DEFAULT_DATA_ROOT` on POSIX. Removes any stray untracked `C:\JarvisOS` directories from the local checkout during verification. No new route, service, or database table is added.

## What you will see

Nel pannello **Coding → Relay Monitor**, quando un avvio o una ripresa del supervisore fallisce subito, compare una sola riga chiara con l'errore reale di Relay (ripulito da eventuali segreti e senza duplicazioni) invece di un messaggio generico; l'avviso scompare automaticamente appena un avvio successivo va a buon fine. Su Linux il backend e gli script non creano più cartelle `C:\JarvisOS` dentro il repository.

## Code facts checked at `d5e490da`

- `backend/app/core/config.py::DEFAULT_DATA_ROOT` is currently hardcoded to `Path(r"C:\JarvisOS")` unconditionally, and `backend/app/core/config.py::Settings` / `backend/app/core/config.py::get_settings` resolve `database_path` under `data_root` when `JARVISOS_DATA_ROOT` is unset.
- `scripts/relay_continuity_supervisor.py::_redact_diagnostics` redacts bearer/basic headers, credential key/value pairs, and token prefixes and returns a bounded tail of pre-session stderr diagnostics.
- `scripts/relay_observe.py::snapshot` builds the supervisor status snapshot consumed by `backend/app/modules/coding/relay_monitor.py::snapshot` and `backend/app/modules/coding/relay_monitor.py::control_supervisor`.
- `frontend/src/components/coding/RelayMonitorPanel.tsx::RelayMonitorView` renders supervisor state, refusal messages, and timeline items in the Coding workbench.

## Capability map entries touched

- `backend/app/modules/coding` (`GET /api/coding/relay/snapshot` via `backend/app/modules/coding/relay_monitor.py::snapshot` — already `ui`-wired in `RelayMonitorPanel.tsx`, extended with optional `launch_error` payload).

## Scope

In scope:
1. **Concise, deduplicated, redacted `launch_error` in supervisor state and snapshot:**
   - In `scripts/relay_continuity_supervisor.py`, when a launch or resume fails immediately (pre-session failure or session without turns), record a bounded, redacted, single-line `last_launch_error` summary (for example `{message, attempt_id, ts}`, <= 220 chars, redacted via `_redact_diagnostics` and `devctx.find_secret`) in supervisor state; clear it automatically once a launch starts a real session or succeeds.
   - In `scripts/relay_observe.py::snapshot` and `backend/app/modules/coding/relay_monitor.py::snapshot`, expose `launch_error` (or `null` when absent), applying existing secret/path scrubbing so no credentials or host secrets ever reach the frontend.
2. **Short, once-only real Relay error display in `RelayMonitorPanel.tsx`:**
   - Update `frontend/src/components/coding/RelayMonitorPanel.tsx` (and any generated/typed snapshot contract if used) to display `snapshot.launch_error.message` once in a concise status banner when present (avoiding duplicate repetition across timeline/banner or repeated identical errors), falling back cleanly when `launch_error` is `null`.
   - Update `frontend/tests/` static `.mjs` assertions for any changed markup/labels in `RelayMonitorPanel.tsx`.
3. **POSIX-safe `DEFAULT_DATA_ROOT` in `backend/app/core/config.py`:**
   - Compute `DEFAULT_DATA_ROOT` via a small helper: `Path(r"C:\JarvisOS")` when `os.name == "nt"`, and an absolute POSIX directory outside the repository (`Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "jarvisos"`) on Linux/POSIX.
   - Preserve exact override precedence of `JARVISOS_DATA_ROOT` and preserve Windows behavior (`os.name == "nt"`) untouched.
   - Add offline unit tests verifying that on POSIX without `JARVISOS_DATA_ROOT`, `get_settings().data_root` is absolute, never contains `C:\` or `:` and never resolves inside the repository tree.

Out of scope (binding non-goals):
- Changing Windows launchers (`Start-JarvisOS*.cmd`, `scripts/*.ps1`) or Windows `DEFAULT_DATA_ROOT` behavior.
- Adding new FastAPI routes, database migrations, or supervisor daemon controls.
- Exposing raw unredacted stderr dumps or multi-screen stack traces in the Coding UI.

## Files likely touched

- `scripts/relay_continuity_supervisor.py`
- `scripts/relay_observe.py`
- `backend/app/modules/coding/relay_monitor.py`
- `backend/app/core/config.py`
- `frontend/src/components/coding/RelayMonitorPanel.tsx`
- `frontend/src/api/client.ts` (if `RelayMonitorSnapshot` type is declared there)
- `backend/tests/test_relay_continuity.py`, `backend/tests/test_relay_monitor.py` (or focused new test file), `backend/tests/test_config_data_root.py`
- `frontend/tests/` (matching `RelayMonitorPanel` `.mjs` test)

## Design constraints

- **Risk: High** (touches `scripts/relay_continuity_supervisor.py` and `backend/app/core/config.py`, plus Coding UI). Requires coordinator review, independent second-session full diff review, CI green on exact head, and a clean-profile `e2e/` browser walk proving `RelayMonitorPanel` renders the real Relay error short and once with zero console/page errors.
- **No secrets in UI or snapshots (AGENTS.md Never #6):** `launch_error` passes through `_redact_diagnostics` and `relay_monitor._checked` secret scrubbing before leaving the backend.
- **Offline tests only:** all pytest and frontend build tests run strictly offline without touching live `:8000` or live `JARVISOS_DATA_ROOT`.

## Acceptance criteria

1. When a Relay launch or resume fails immediately with stderr diagnostics, `scripts/relay_continuity_supervisor.py` records a redacted, single-line `last_launch_error` (<= 220 chars) and clears it when a subsequent launch succeeds (tests).
2. `scripts/relay_observe.py::snapshot` and `backend/app/modules/coding/relay_monitor.py::snapshot` expose `launch_error` with credentials/secrets scrubbed and `null` when no active launch failure exists (tests).
3. `frontend/src/components/coding/RelayMonitorPanel.tsx` displays `launch_error.message` short and once when present (never duplicated), and hides it when `null` (`.mjs` test + clean-profile Playwright walk).
4. On Linux/POSIX with `JARVISOS_DATA_ROOT` unset, `backend/app/core/config.py::get_settings().data_root` is an absolute POSIX path outside the repository (no `C:\JarvisOS` relative directory created), while `JARVISOS_DATA_ROOT` override and Windows `os.name == "nt"` behavior remain intact (tests).

## Required tests

- `backend/tests/test_relay_continuity.py`: immediate launch/resume failure records concise redacted `last_launch_error`; secret tokens in stderr are redacted; subsequent successful launch clears `last_launch_error`.
- `backend/tests/test_relay_monitor.py` (or equivalent): `snapshot()` surfaces `launch_error` and scrubs secrets.
- `backend/tests/test_config_data_root.py`: POSIX default is absolute and outside repo; `XDG_DATA_HOME` respected; `JARVISOS_DATA_ROOT` override wins; simulated `os.name == "nt"` keeps `C:\JarvisOS`.
- `(cd frontend && npm run build)` and a clean-profile `e2e/` Playwright walk covering Coding → Relay Monitor showing the real error once and clearing cleanly.

## Definition of done

All acceptance criteria and required tests pass, CI is green on the exact head, coordinator and independent second-session High-risk reviews pass, clean-profile browser walk passes with evidence attached, stray `C:\JarvisOS` directories in the local checkout are removed, and `docs/specs/STATUS.md` is updated (`in_review` -> `merged`).
