# 482 — WEATHER-FETCH-1

Status: planned
Depends on: none

## Goal

From site coordinates and a date range, Jarvis deterministically downloads real weather, irradiance, sea-surface temperature and wave time series from four free, keyless, commercially usable public sources (PVGIS hourly, NASA POWER hourly, NOAA OISST via ERDDAP, WaveWatch III via ERDDAP), rounds coordinates to the source grid before the request, stores an immutable workspace environment profile with full provenance (source, version, grid cell, download date), and exposes the capability from both the Environment stage UI and an AI tool (`jarvis_environment_fetch`).

## Why

Directive `L20261210100849-533c` Lane A item 5 (`WEATHER-FETCH-1`) replaces manual weather CSV/EPW hunting with reproducible public-data fetching inside the existing Environment stage. It is the prerequisite for replacing surrogate weather CSVs with real site series in the C1–C9 redo (Lane A item 7) and for real-site marine/process studies, while keeping Open-Meteo excluded because its free tier is non-commercial only.

## Removes or replaces

Nothing removed. Adds deterministic public-source fetching alongside local CSV/EPW import (`ImportWizard`) and offline synthetic generators (`GeneratorForm`).

## What you will see

- In Design → Environment, accanto al sito e all'importazione file, compare la scheda "Fetch real weather" precompilata con latitudine e longitudine del sito, dove scegli la sorgente (PVGIS orario, NASA POWER orario, NOAA OISST mare, WaveWatch III onde) e l'intervallo di date.
- Dopo lo scaricamento viene creato un profilo immutabile (visibile nella lista, nel grafico e nella tabella) e la sezione Provenance mostra sorgente, versione, cella di griglia arrotondata e data di scaricamento.
- Anche l'assistente può scaricare una serie reale per il sito del workspace tramite lo strumento `jarvis_environment_fetch`, usando lo stesso servizio deterministico.

## Code facts checked at `e278a020`

- `backend/app/modules/environment/profiles.py::CHANNELS` already defines the target channels and canonical units: `ghi`, `dni`, `dhi` (`W m-2`), `air_temperature` (`K`), `sea_temperature` (`K`), `wind_speed` (`m s-1`), `cloud_cover` (`1`), `wave_height` (`m`), `wave_period` (`s`).
- `backend/app/modules/environment/profiles.py::STEP_MINUTES` accepts `{5, 10, 15, 30, 60, 1440}` and `backend/app/modules/environment/profiles.py::MAX_SECONDS` caps a non-TMY profile span at two years (`2 * 366 * 86400` s).
- `backend/app/modules/environment/profiles.py::create_profile` validates monotonic UTC timestamps, channel bounds and provenance size (16 KiB), writes content-addressed immutable JSON blobs (`sha256:...`), and registers an `artifacts` row (`artifact_type='environment_profile'`).
- `backend/app/modules/environment/profiles.py::get_site` returns the saved site dict (`name`, `latitude`, `longitude`, `elevation_m`, `timezone`, `water_body`, `revision`) or `None`.
- `backend/app/modules/environment/routes.py::router` mounts all environment endpoints under `/workspaces/{workspace_id}/environment`.
- `backend/app/modules/agents/hermes/broker_mcp.py::main` serves MCP tool schemas and dispatches tool calls to the supervisor; `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor` owns tool admission and dispatch.
- `frontend/src/stages/EnvironmentPanel.tsx::EnvironmentPanel` renders `frontend/src/components/environment/SiteForm.tsx::SiteForm`, `frontend/src/components/environment/ImportWizard.tsx::ImportWizard`, `GeneratorForm`, `ProfileList`, `SiteProfileCompare`, and `frontend/src/components/environment/Provenance.tsx::Provenance`.

## Capability map entries touched

- `backend/app/modules/environment` (`weather_fetch.py`): `wired` (new deterministic public weather fetch service).
- `GET /workspaces/{workspace_id}/environment/fetch-sources`: `wired` (consumed by `WeatherFetchForm.tsx` in `EnvironmentPanel.tsx`).
- `POST /workspaces/{workspace_id}/environment/fetch`: `wired` (consumed by `WeatherFetchForm.tsx` in `EnvironmentPanel.tsx` and AI tool `jarvis_environment_fetch`).

## Scope

In scope:
1. **Four fixed, keyless, commercially usable public sources** in `backend/app/modules/environment/weather_fetch.py`:
   - `pvgis_hourly`: JRC PVGIS v5.3 hourly series (`https://re.jrc.ec.europa.eu/api/v5_3/seriescalc`, CC-BY-4.0 / public domain). Channels: `ghi`, `dni`, `dhi` (`W m-2`), `air_temperature` (`K`, from `T2m` °C), `wind_speed` (`m s-1`, from `WS10m`). Grid rounding: `0.05°` (`round(x / 0.05) * 0.05`). Native resolution: `60` min. Requests whole-year bounds (`startyear`, `endyear`, `components=1`, `outputformat=json`) and slices to `[start_date, end_date]` inclusive in UTC.
   - `nasa_power_hourly`: NASA POWER hourly point API (`https://power.larc.nasa.gov/api/temporal/hourly/point`, public domain). Channels: `ghi` (`ALLSKY_SFC_SW_DWN`), `dni` (`ALLSKY_SFC_SW_DNI`), `dhi` (`ALLSKY_SFC_SW_DIFF`), `air_temperature` (`T2M` °C → K), `wind_speed` (`WS10M` m/s), `cloud_cover` (`CLOUD_AMT` % → `[0, 1]`). Missing sentinel `-999` maps to `None`. Grid rounding: `0.5°` lat × `0.625°` lon (MERRA-2 grid). Native resolution: `60` min, `time-standard=UTC`.
   - `noaa_oisst`: NOAA OISST v2.1 via CoastWatch ERDDAP (`https://coastwatch.pfeg.noaa.gov/erddap/griddap/ncdcOisst21Agg_LonPM180.csv`, public domain). Channel: `sea_temperature` (`sst` °C → K). Grid rounding: `0.25°` cell centers (`-89.875 + 0.25 * k` lat, `-179.875 + 0.25 * k` lon, clamped to `[-89.875, 89.875]` and `[-179.875, 179.875]`). Native resolution: `1440` min (daily; never fabricated to hourly). All-NaN (land cell) returns a clear 422/400 error.
   - `wavewatch3`: NOAA NCEP WaveWatch III via PacIOOS ERDDAP (`https://pae-paha.pacioos.hawaii.edu/erddap/griddap/ww3_global.csv`, public domain NOAA NCEP model output). Channels: `wave_height` (`Thgt`, m), `wave_period` (`Tper`, s). Grid rounding: `0.5°` (`round(x / 0.5) * 0.5`, clamped to valid domain). Native resolution: `60` min when hourly (`None` if cadence is irregular/3-hourly). Out-of-coverage dates or land cells return a clear 422/400 error.
   - Open-Meteo is explicitly excluded; no arbitrary user-supplied URLs exist.
2. **Coordinate grid rounding before request**:
   - Pure function `round_to_source_grid(source, latitude, longitude)` rounds coordinates to the source's native grid *before* constructing the outbound HTTP request, and returns `{rounded_lat, rounded_lon, grid_step_lat_deg, grid_step_lon_deg, cell_id}`.
3. **Provenance stored with the profile** (`provenance["kind"] = "fetch"`):
   - `source`, `source_name`, `source_version`, `dataset`, `license`, `grid_cell` (from `round_to_source_grid`), `requested_coordinates` (`latitude`, `longitude`), `date_range` (`start_date`, `end_date`), `downloaded_at` (UTC ISO-8601), `request_params` (non-secret query parameters), `raw_sha256` (SHA-256 of raw response bytes), `parser`, `missing_values_count`.
4. **Backend routes** in `backend/app/modules/environment/routes.py`:
   - `GET /workspaces/{workspace_id}/environment/fetch-sources`: returns static metadata for the 4 sources (id, label, channels, resolution_minutes, grid_step_deg, license, notes).
   - `POST /workspaces/{workspace_id}/environment/fetch`: accepts `{source, start_date, end_date, latitude?, longitude?, name?}` (defaulting `latitude`/`longitude` from `get_site(workspace_id)` when omitted; returning 400 if neither request nor saved site supplies coordinates), validates date range (`start_date <= end_date`, span ≤ `MAX_SECONDS`), fetches deterministically, parses and validates via `create_profile`, returns the created profile.
5. **Frontend UI** in `frontend/src/components/environment/` and `frontend/src/stages/EnvironmentPanel.tsx`:
   - New `WeatherFetchForm.tsx` card rendered inside `EnvironmentPanel.tsx` alongside `SiteForm` and `ImportWizard`, pre-filled with the saved site's latitude/longitude (editable), source dropdown populated from `GET /fetch-sources`, start/end date inputs, optional profile name, fetch button with busy/error feedback, selecting the newly created profile on success.
   - Update `Provenance.tsx` to display `Source`, `Source version`, `Dataset`, `License`, `Grid cell`, `Requested coordinates`, `Date range`, `Downloaded at`, and `Raw response SHA-256` when present.
6. **AI tool** (`jarvis_environment_fetch`):
   - Registered in `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, and `provenance.py`.
   - Calls `weather_fetch.fetch_weather_profile(...)` for the active workspace (defaulting coordinates to the saved site when omitted) and returns `{profile_id, digest, name, channels, start, end, resolution_minutes, provenance}`.
7. **Live proof**:
   - Real backend verification on a temporary data-root copy (`JARVISOS_PROOF_PORT`, never `:8000`) fetching a real public location/date window and an AI browser walk in `e2e/` proving UI reachability from `/` and provenance display.

Out of scope (binding non-goals):
- Replacing C1 and C5 live workspace profiles (performed during the C1–C9 redo in Lane A item 7 using this capability).
- Open-Meteo or any API requiring an account or API key.
- Merging or interpolating multiple sources into one synthetic combined profile (each fetch stores one immutable single-source profile at its native cadence).
- Database schema migrations (reuses `create_profile` and existing `artifacts` table).

## Files likely touched

- `backend/app/modules/environment/weather_fetch.py` (new)
- `backend/app/modules/environment/routes.py`
- `backend/app/modules/environment/module.toml`
- `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/tool_disclosure.py`
- `backend/app/modules/agents/hermes/provenance.py`
- `frontend/src/components/environment/WeatherFetchForm.tsx` (new)
- `frontend/src/components/environment/Provenance.tsx`
- `frontend/src/components/environment/types.ts`
- `frontend/src/stages/EnvironmentPanel.tsx`
- `backend/tests/test_environment_weather_fetch.py` (new)
- `frontend/tests/171-environment-profiles.mjs`
- `e2e/environment_weather_fetch_walk.mjs` (new)

## Design constraints

- **Strict hostname allowlist & no SSRF**: outbound HTTP goes exclusively to the four hardcoded HTTPS hostnames (`re.jrc.ec.europa.eu`, `power.larc.nasa.gov`, `coastwatch.pfeg.noaa.gov`, `pae-paha.pacioos.hawaii.edu`), with `follow_redirects=False` (or same-host HTTPS-only redirect validation), explicit connect/read timeout (30 s), and `MAX_FETCH_BYTES = 20 * 1024 * 1024` streaming size cap.
- **No Open-Meteo** anywhere in code, fixtures or allowed hosts.
- **No fabricated values**: missing or sentinel values (`-999`, `NaN`) become `None`; daily OISST stays at `resolution_minutes=1440`; land cells or out-of-range dates raise a clear error instead of returning zeros or synthetic data.
- **Injectable HTTP transport** (`fetcher` callable) so all unit tests run 100% offline against recorded fixtures.
- **Generic repository rule**: all fixtures, tests and examples use generic public coordinates/locations with no private project names.

## Acceptance criteria

1. `round_to_source_grid` deterministically rounds coordinates to each source's grid before outbound HTTP requests, and the outbound request parameters use the rounded coordinates (verified by unit tests inspecting the captured request URL/params for all 4 sources).
2. All 4 sources (`pvgis_hourly`, `nasa_power_hourly`, `noaa_oisst`, `wavewatch3`) parse recorded fixtures into valid immutable profiles via `create_profile`, with exact SI/canonical channel units (`K`, `W m-2`, `m s-1`, `m`, `s`, `1`), missing sentinels mapped to `None`, land/empty responses rejected with a clear error, and provenance carrying `source`, `source_version`, `grid_cell`, `requested_coordinates`, `date_range`, `downloaded_at`, and `raw_sha256`.
3. `POST /workspaces/{workspace_id}/environment/fetch` and `GET /workspaces/{workspace_id}/environment/fetch-sources` are wired in `EnvironmentPanel.tsx` (`WeatherFetchForm.tsx`) and `Provenance.tsx`, and `jarvis_environment_fetch` is wired in Hermes and invokes the same backend service.
4. `scripts/gen_modules.py` reports `backend/app/modules/environment` and both new routes as `wired` (zero orphans).
5. Live proof on a temporary data-root copy (`JARVISOS_PROOF_PORT`): a real fetch from at least one public source succeeds end-to-end and an `e2e/` browser walk from `/` creates and inspects the fetched profile and its provenance in the Environment panel.

## Required tests

- `backend/tests/test_environment_weather_fetch.py`: offline unit + route + AI-tool tests covering grid rounding for all 4 sources, fixture parsing for all 4 sources, unit conversions (°C → K, % → fraction), `-999`/`NaN` handling, land-cell rejection, span > 2 years rejection, missing-site-coordinates rejection, Open-Meteo/unknown-source rejection, oversized-response rejection, provenance fields, and `jarvis_environment_fetch` dispatch.
- `frontend/tests/171-environment-profiles.mjs`: updated assertions for `WeatherFetchForm` and fetch provenance labels in `Provenance.tsx`.

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`), live fetch + browser walk evidence attached to PR, severe diff review GO, STATUS row updated.
