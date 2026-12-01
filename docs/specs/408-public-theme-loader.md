# 408 — PUBLIC-THEME-LOADER-1

Status: in_review
Depends on: none

## Goal

Generic, opt-in local theme loading with safe fallback to the default look, semantic CSS custom properties, persistent text-size scaling (`100%`–`150%`), and a generic presence slot inside `BubuLauncher.tsx` (`idle | thinking | answering | error`), all verified offline and in a clean-profile software-rendered browser walk against a plainly different fake test theme fixture.

## Why

Directive L20261201144722-c658, Slice 1 (public front-end foundation): separate generic theme-loading, readability/text-scaling, semantic token, and presence-slot plumbing in the public repository from any operator-supplied local theme directory. The default look and Bubu remain completely unchanged unless an operator configures a local theme directory via environment variable and the user opts in from Settings.

### Reuse check (invariants 1 and 3)

- Inside Jarvis:
  - `backend/app/core/config.py::Settings` and `get_settings()` already load operator-only environment settings (`JARVISOS_*`) that web requests, chat, models, and uploads cannot mutate.
  - `backend/app/api/system.py::router` (`/system`) already exposes read-only system status endpoints (`system_info`, `backup_status`) that never leak filesystem paths.
  - `frontend/src/theme.ts::applyStoredVisualPreferences` already manages persisted appearance (`light`/`dark`/`system`) and accent preferences in `localStorage` and broadcasts `VISUAL_PREFERENCE_EVENT`.
  - `frontend/src/pages/Settings.tsx` already renders the Appearance and Accent controls.
  - `frontend/src/components/shell/BubuLauncher.tsx` renders the character visual (`<img src={bubuPoseSrc(pose)} ... />`) while `BubuBubble.tsx` and `useBubuIntegration.tsx` own bubble, voice, page context, pointer, navigation, and drag functions.
  - `frontend/src/styles/tokens.css` defines the existing CSS custom properties.
  - No module owns operator-configured local theme manifest validation, safe asset serving, text-size scaling (`100%`–`150%`), or a presence slot with fallback.
- External: manifest validation (Pydantic), strict path containment (`Path.resolve()` + `is_relative_to()`), and ES module dynamic import with React error boundary are standard-library / built-in React capabilities. Zero new dependencies (Never #10).

## Code facts checked at `e86f42aa`

- `backend/app/core/config.py::Settings` and `backend/app/core/config.py::get_settings` read operator-only
  `JARVISOS_*` environment variables.
- `backend/app/api/system.py::router` serves `/system/*` routes; `backend/app/api/system.py::backup_status`
  demonstrates path-free status reporting.
- `frontend/src/theme.ts::applyStoredVisualPreferences`, `frontend/src/theme.ts::readAppearancePreference`, and
  `frontend/src/theme.ts::VISUAL_PREFERENCE_EVENT` manage client-side visual preferences.
- `frontend/src/components/shell/BubuLauncher.tsx` renders the launcher button and character image using
  `frontend/src/components/bubu/bubuPose.ts::bubuPose`.
- `frontend/src/pages/Settings.tsx` renders the visual appearance settings section.

## Scope

In scope:
- Operator setting in `backend/app/core/config.py`:
  - Add `theme_dir: str = ""` to `Settings`, loaded from `JARVISOS_THEME_DIR` (env-only; never writable via HTTP, chat, models, or uploads).
- New backend module `backend/app/core/theme_loader.py`:
  - Manifest contract `ThemeManifest` (`theme.json`, `extra="forbid"`):
    - `id: str` (slug `[a-z0-9][a-z0-9_-]{0,63}`)
    - `name: str` (1..80 chars)
    - `version: str` (1..32 chars)
    - `stylesheets: list[str]` (relative paths under theme dir, `.css` only, max 16)
    - `assets: list[str]` (optional additional relative paths under theme dir, allowed extensions `.css`, `.js`, `.mjs`, `.woff2`, `.svg`, `.png`, `.webp`, `.json`, max 128)
    - `presence_module: str | None = None` (optional relative path under theme dir, `.js` or `.mjs` only)
  - Strict security validation:
    - Reject absolute paths, `..` segments, backslashes, query/fragment strings, and any remote/scheme URL (`http:`, `https:`, `//`, `data:`, `javascript:`, `file:`) in manifest entries and asset requests.
    - Resolve every requested/manifest path with `Path.resolve()` and enforce `resolved.is_relative_to(root_resolved)` so symlinks escaping `theme_dir` are strictly rejected (fail-closed).
    - Also reject any path inside or overlapping `JARVISOS_VAULT_PATH` if configured (reusing `vault_path_guard` or equivalent containment).
    - Serve only manifest-listed files (union of `stylesheets`, `assets`, and `presence_module`) with explicit allowlisted `Content-Type` headers and `X-Content-Type-Options: nosniff`.
    - Never return the host filesystem path of `theme_dir` in any API response or error detail.
  - Read-only helpers:
    - `get_theme_descriptor(theme_dir: str | None = None) -> dict[str, Any]`: returns `{configured, available, id, name, version, stylesheets, presence_module, fallback_reason}` (where `stylesheets` and `presence_module` are relative API URLs under `/system/theme/assets/...`).
    - `resolve_theme_asset(asset_path: str, theme_dir: str | None = None) -> tuple[Path, str]`: returns `(resolved_file, media_type)` or raises `LookupError` / `PermissionError`.
- Read-only routes on `backend/app/api/system.py`:
  - `GET /system/theme` returning the path-free theme descriptor.
  - `GET /system/theme/assets/{asset_path:path}` returning `FileResponse` with explicit `media_type` and `X-Content-Type-Options: nosniff` (404 when unconfigured, missing, or unlisted; 403/404 on traversal or symlink escape).
- Frontend theme, text-scaling, semantic tokens, and presence slot:
  - `frontend/src/styles/tokens.css`:
    - Expose generic semantic CSS custom properties on `:root` (`--jarvis-text-scale: 1`, `--jarvis-surface-base`, `--jarvis-surface-raised`, `--jarvis-surface-inset`, `--jarvis-text-primary`, `--jarvis-text-secondary`, `--jarvis-border-subtle`, `--jarvis-accent-primary`) mapped directly onto the existing tokens so the default look is pixel-unchanged when no custom theme is active.
    - Apply root text scaling via `html[data-text-scale]` (`font-size: calc(100% * var(--jarvis-text-scale, 1))`) so typography and layout scale cleanly from 100% to 150%.
  - `frontend/src/theme.ts`:
    - Persistent text scale preference (`TEXT_SCALE_STORAGE_KEY = "jarvisos:text-scale:v1"`, options `100 | 115 | 125 | 135 | 150`, default `100`), with `readTextScalePreference()`, `writeTextScalePreference()`, and `applyTextScalePreference()` called from `applyStoredVisualPreferences()`.
    - Opt-in local theme preference (`THEME_MODE_STORAGE_KEY = "jarvisos:theme-mode:v1"`, `"default" | "custom"`, default `"default"`), with `readThemeModePreference()`, `writeThemeModePreference()`, and `syncExternalTheme()` that fetches `GET /system/theme`, injects `<link rel="stylesheet" data-jarvis-external-theme="1">` only when `mode === "custom"` AND `descriptor.available === true`, and removes injected links / falls back to `"default"` if unavailable or if a stylesheet fails to load.
  - `frontend/src/components/shell/PresenceSlot.tsx` (new) + `frontend/src/components/shell/BubuLauncher.tsx`:
    - Define `PresenceState = "idle" | "thinking" | "answering" | "error"` mapped deterministically from real Bubu/conversation state (`error` -> `"error"`, `pending` -> `"thinking"`, `bubbleOpen` / speaking -> `"answering"`, else `"idle"`).
    - `PresenceSlot` renders the default Bubu `<img>` whenever custom theme is off, no `presence_module` is provided, or the module fails to load/mount (wrapped in a React error boundary). When active with a valid local `presence_module`, dynamically imports `/system/theme/assets/<module>` and mounts its `mountPresence(container, { state, reducedMotion })` contract cleanly with cleanup on unmount. All Bubu functions (bubble, voice, page context, pointer, navigation, drag) stay intact.
  - `frontend/src/pages/Settings.tsx`:
    - Add `"Dimensione testo"` selector (`100%`, `115%`, `125%`, `135%`, `150%`) persisted immediately without losing work.
    - Add `"Tema locale"` selector (`"Predefinito"` vs custom theme name when available, disabled/status note when no local theme is configured) allowing one-step switching between default and custom theme without losing work.
  - Fake test theme fixture `backend/tests/fixtures/fake_theme/` (`theme.json`, `fake.css`, `presence.mjs`):
    - Plainly synthetic test theme (e.g. bright magenta/cyan test tokens and a tiny DOM presence indicator) with zero private identity assets, colors, or phrases.
  - Static frontend test `frontend/tests/408-public-theme-loader.mjs` added to `frontend/package.json`.
  - Clean-profile software-rendered Chromium walk `e2e/theme_loader_walk.mjs`:
    - Launches proof backend with `JARVISOS_THEME_DIR=backend/tests/fixtures/fake_theme`, starts at `/` in a clean profile, navigates to Settings via visible controls, verifies default look is active initially, switches text size to `125%` and `150%` (verifying root font-size scales without errors), toggles custom fake theme on and verifies the fake theme stylesheet and presence slot load, then toggles back to default and verifies Bubu returns, with zero console/page/HTTP errors.
- Update `backend/app/core/module.toml` entrypoints, regenerate `docs/MODULES.md`, and add a PARK item in `docs/FUTURE_IMPROVEMENTS.md` for resizable panel layout memory if not covered here.

Out of scope (binding non-goals):
- Any private identity palette, texture, font, logo, animation, or visual design assets (those live exclusively in a private local theme outside this repository).
- Making any custom theme the default look.
- Allowing theme directory selection from HTTP requests, chat, models, or file uploads.
- Schema migrations, AI/model calls, GPU work, or new Python/npm dependencies.

## Files likely touched

- `backend/app/core/config.py`, `backend/app/core/theme_loader.py` (new), `backend/app/core/module.toml`
- `backend/app/api/system.py`
- `backend/tests/fixtures/fake_theme/theme.json`, `fake.css`, `presence.mjs` (new)
- `backend/tests/test_public_theme_loader_408.py` (new)
- `frontend/src/styles/tokens.css`, `frontend/src/theme.ts`, `frontend/src/main.tsx`
- `frontend/src/components/shell/PresenceSlot.tsx` (new), `frontend/src/components/shell/BubuLauncher.tsx`
- `frontend/src/pages/Settings.tsx`
- `frontend/tests/408-public-theme-loader.mjs` (new), `frontend/package.json`
- `e2e/theme_loader_walk.mjs` (new)
- `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly operator-only theme directory configuration (`JARVISOS_THEME_DIR`); fail closed on traversal, escaping symlinks, remote URLs, unlisted files, or disallowed MIME types; never leak host paths in API responses.
- Default look and Bubu stay pixel-unchanged when unconfigured or when `"default"` is selected; invalid/missing/crashing theme or presence module falls back cleanly to default and Bubu.
- Public repository boundary: zero private identity terms, palette names, assets, or distinctive phrases anywhere in code, tests, fixtures, docs, or commit messages.
- Software-rendered Chromium walk only (no GPU usage, respecting directive L20261201074603-736c).

## Acceptance criteria

1. With `JARVISOS_THEME_DIR` unset, `GET /system/theme` returns `configured=false, available=false` (no paths), and `GET /system/theme/assets/anything` returns 404.
2. With `JARVISOS_THEME_DIR` pointing to `backend/tests/fixtures/fake_theme`, `GET /system/theme` returns `available=true` with manifest-listed stylesheet and presence module URLs, `GET /system/theme/assets/fake.css` returns 200 with `text/css` and `X-Content-Type-Options: nosniff`, and requests for `../secret`, symlinks escaping `theme_dir`, unlisted files, or manifests containing `https://` / `data:` URLs are rejected fail-closed.
3. Text scale preference (`100%`–`150%`) persists across reloads in `localStorage`, updates `document.documentElement` (`data-text-scale` and `--jarvis-text-scale`), and is controllable from Settings.
4. Opt-in custom theme toggle in Settings loads the fake theme stylesheet and mounts its `presence.mjs` inside `PresenceSlot` with real `idle`/`thinking`/`answering`/`error` states while keeping Bubu's bubble and controls working; toggling back or simulating a broken presence module falls back cleanly to the default look and Bubu.
5. Clean-profile software-rendered Chromium walk (`e2e/theme_loader_walk.mjs`) passes at 1440 px and 1700x1060 across 100%, 125%, and 150% text sizes with zero console/page/HTTP errors.

## Risk

High (serves local files from an operator-configured directory and dynamically imports an optional local presence module from that trusted directory). Requires CI green on the exact head, coordinator severe diff review, a second-session full diff review, and a passing exact-head clean-profile software-rendered browser walk.
