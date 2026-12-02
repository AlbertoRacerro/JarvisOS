# 414 — PUBLIC-APPEARANCE-EDITOR-1

Status: in_review
Depends on: —

## Goal

Provide a generic, public Appearance Editor in Settings that lets the user customize colours, text size, panel sizes,
and local textures/images for named interface areas, save/duplicate/rename/version named appearance profiles stored
under the private app data root, warn on low contrast (`< 4.5:1`), and fall back safely to the last working profile or
the default look in one step.

## Why

Directive L20261201200111-3e5a §2 (Public appearance editor, after Slice 3; unblocked by maintainer Slice 3 review):
users should be able to personalize Jarvis's daily appearance directly from Settings without editing code or files,
while keeping all personal graphics on the local PC under the private app data area outside every repository and
preserving the strict separation between user appearance profiles (validated settings + safe image copies only) and the
trusted operator theme (`JARVISOS_THEME_DIR`).

### Reuse check (invariants 1 and 3)

- `backend/app/core/theme_loader.py` already owns operator-only `JARVISOS_THEME_DIR` loading and `O_NOFOLLOW`
  path-contained file reading (`_open_pinned_regular_file`). Reused conceptually and kept strictly separate: user
  appearance profiles never touch `JARVISOS_THEME_DIR`, CSS, JS, HTML, SVG, or presence modules.
- `backend/app/api/system.py` already mounts `/system/theme` and `/system/theme/assets/{asset_path:path}`. Extended
  with `/system/appearance/...` endpoints under the same `/system` router.
- `backend/app/core/paths.py` already defines `build_paths().data_root` outside every repository (included in the
  data-root backup). User appearance profiles and images live under `data_root / "appearance_profiles"`.
- `frontend/src/theme.ts` already implements `contrastRatio`, `normalizeAccentHex`, `TEXT_SCALE_OPTIONS` (`100`–`150`),
  `APPEARANCE_OPTIONS`, and visual preference events. Reused directly for live preview, contrast warnings, and
  one-step default reset.
- `frontend/src/pages/Settings.tsx` already renders the Appearance / Accent / Text size / Local theme controls and is
  the natural home for the Appearance Editor section.
- External: `Pillow` (`PIL` 13.0.0) is already installed in `backend/.venv` for real image format detection, pixel
  dimension bounds, and safe re-encoded display copies. Zero new dependencies required.

## Code facts checked at `d1e68013`

- `backend/app/core/theme_loader.py::get_theme_descriptor` and
  `backend/app/core/theme_loader.py::_open_pinned_regular_file` enforce operator-only local theme loading and
  `O_NOFOLLOW` segment-by-segment reads.
- `backend/app/api/system.py::system_theme` and `backend/app/api/system.py::system_theme_asset` serve `/system/theme`
  and `/system/theme/assets/{asset_path:path}` with `X-Content-Type-Options: nosniff`.
- `backend/app/core/paths.py::build_paths` resolves `JARVISOS_DATA_ROOT`.
- `frontend/src/theme.ts::normalizeAccentHex`, `frontend/src/theme.ts::TEXT_SCALE_OPTIONS`, and
  `frontend/src/theme.ts::APPEARANCE_OPTIONS` manage persistent visual tokens and contrast math.
- `frontend/src/pages/Settings.tsx::Settings` renders the Settings page visual controls.

## Scope

### 1. Backend user appearance profile store (`backend/app/core/appearance_profiles.py`)

- Storage root: `build_paths().data_root / "appearance_profiles"` (created with `0o700` permissions, zero schema
  migration, outside every repository, never exposed in public artifacts or model prompts):
  - `state.json`: `{ active_profile_id: str | null, last_working_profile_id: str | null }`
  - `profiles/<profile_id>.json`: current profile state + append-only `revisions: [...]` (each revision snapshots
    `revision`, `saved_at`, `settings`, and `textures`).
  - `assets/originals/<asset_id>.<ext>`: original uploaded bytes kept verbatim (preserving embedded origin metadata).
  - `assets/safe/<asset_id>.<ext>`: Pillow-re-encoded safe display copy (stripped metadata/trailing bytes) served to
    the browser.
- Strictly validated profile schema (Pydantic, `extra="forbid"`):
  - `name`: 1..80 chars.
  - `settings`:
    - `background_hex`, `surface_hex`, `text_hex`, `accent_hex`: optional strict `#RRGGBB` hex strings (no CSS
      expressions, no `url(...)`, no arbitrary CSS).
    - `text_scale`: integer in `{100, 115, 125, 135, 150}`.
    - `sidebar_width_px`: optional integer clamped to `180..360`.
    - `sidecar_width_px`: optional integer clamped to `300..640`.
    - `panel_density`: `"compact" | "comfortable" | "spacious"`.
  - `textures`: map restricted to named interface areas `{"shell_background", "panel_surface", "header_banner"}`, each
    pointing only to a validated local `asset_id` (generated UUID + allowed extension) or `null`.
- Image upload validation (`upload_appearance_asset`):
  - Accepts only PNG, JPEG, and WebP verified by `PIL.Image.open` + `verify()` (rejecting SVG, HTML, JS, CSS,
    polyglots, and spoofed extensions with HTTP 400 and a clear plain-language message).
  - Enforces max file size `5 * 1024 * 1024` bytes (5 MiB), max width/height `4096` px, and max `16_000_000` total
    pixels (decompression bomb guard).
  - Writes original bytes atomically to `assets/originals/<uuid>.<ext>` unchanged, and writes a clean re-encoded safe
    copy to `assets/safe/<uuid>.<ext>`.
  - Returns path-free metadata `{ asset_id, media_type, width, height, url: "/system/appearance/assets/<asset_id>" }`.
- Safe asset serving (`read_safe_appearance_asset(asset_id)`):
  - Strict `^[0-9a-f]{32}\.(png|jpg|webp)$` asset id validation, `O_NOFOLLOW` contained read from `assets/safe/`,
    served with `X-Content-Type-Options: nosniff` and `Cache-Control: private, max-age=300`.
- Contrast calculation (`evaluate_profile_contrast`):
  - Computes WCAG 2.1 contrast ratios for `text_hex` on `background_hex` and `text_hex` on `surface_hex`; flags
    `below_wcag_aa: true` and lists warnings when any ratio is `< 4.5`.
- Fallback chain (`get_active_appearance_state`):
  - If `active_profile_id` is missing or fails JSON/schema validation, automatically falls back to
    `last_working_profile_id` (if valid), and if that also fails, falls back to `{ active_profile: null, fallback_used: true, fallback_reason }`.
- Operations: `list_profiles`, `create_profile`, `update_profile` (appends revision), `duplicate_profile`,
  `rename_profile`, `restore_revision`, `delete_profile`, `activate_profile` (or `null` for one-step default reset).
- Never exposed as an AI/Hermes chat tool; changes require deliberate Settings HTTP calls.

### 2. HTTP endpoints (`backend/app/api/system.py`)

- `GET /system/appearance/profiles` — list profiles + active state + fallback info.
- `POST /system/appearance/profiles` — create named profile.
- `PUT /system/appearance/profiles/{profile_id}` — save updated settings/textures (appends revision).
- `POST /system/appearance/profiles/{profile_id}/duplicate` — duplicate profile with a new name.
- `POST /system/appearance/profiles/{profile_id}/rename` — rename profile.
- `POST /system/appearance/profiles/{profile_id}/restore` — restore a prior revision number (appends new head revision).
- `DELETE /system/appearance/profiles/{profile_id}` — delete profile (falls back to default if active).
- `POST /system/appearance/active` — activate a profile or reset to default (`{ profile_id: null }`).
- `POST /system/appearance/assets` — multipart upload for PNG/JPEG/WebP image asset.
- `GET /system/appearance/assets/{asset_id}` — serve safe re-encoded image copy with `nosniff`.

### 3. Frontend Appearance Editor (`frontend/src/components/settings/AppearanceEditor.tsx` + `frontend/src/api/appearance.ts` + `frontend/src/theme.ts` + `frontend/src/pages/Settings.tsx`)

- Apply active user appearance profile tokens cleanly in `theme.ts` via semantic CSS custom properties (`--bg`,
  `--surface`, `--text`, `--accent`, `--sidebar-width`, `--sidecar-width`, and named area background-image variables)
  while keeping error, warning, and reliability-label tokens immutable so user choices can never hide status signals.
- In `Settings.tsx`, add the `"Editor aspetto"` section with:
  - Profile selector, Save, Duplicate, Rename, Delete, and Revision history restore controls.
  - One-step `"Ripristina aspetto predefinito"` button.
  - Live-preview controls for colours (background, surface, text, accent), text size (`100%`–`150%`), panel sizes
    (sidebar/sidecar width, density), and local texture upload/clear for `shell_background`, `panel_surface`, and
    `header_banner`.
  - Pre-save contrast ratio readout and explicit warning banner whenever text contrast falls below `4.5:1`.
  - Full keyboard accessibility and clean layout at `100%`, `125%`, and `150%` text scaling.
- Add a focused static `.mjs` test in `frontend/tests/414-appearance-editor.mjs` wired into `frontend/package.json`
  `build`.

## Out of scope

- Uploading custom CSS, JavaScript, HTML, SVG, fonts, or presence modules through the public appearance editor
  (those remain strictly inside the operator-configured `JARVISOS_THEME_DIR`).
- Changing the private identity theme or adding identity-specific options to the public editor.
- Modifying `scripts/backup.py` config (data root is already a backed-up path).

## Risk and verification

- **Risk**: High (local file upload, image decoding, safe file serving under `data_root`). Requires independent
  second-session full diff review plus clean-profile software-rendered Chromium walk.
- **Backend tests**: `backend/tests/test_appearance_profiles_414.py` covering CRUD, duplicate, rename, revision
  restore, one-step default reset, PNG/JPEG/WebP valid uploads preserving verbatim originals + safe copies, rejection
  of SVG/HTML/JS/CSS/oversized/spoofed uploads, traversal/symlink/invalid-id refusal on asset serving, contrast `< 4.5`
  warning, corrupt-profile fallback to last working profile then default, and path-free responses.
- **Frontend tests**: `frontend/tests/414-appearance-editor.mjs` + `npm run build` (`tsc` + `vite`).
- **Browser walk**: clean-profile software-rendered Chromium walk `e2e/appearance_editor_walk.mjs` from `/` ->
  Settings -> create profile with fake colour & fake PNG texture -> verify contrast warning on low-contrast pair ->
  save -> duplicate -> restore earlier revision -> verify keyboard navigation and `150%` text size -> one-step reset
  to default look with zero console/page/HTTP errors.
