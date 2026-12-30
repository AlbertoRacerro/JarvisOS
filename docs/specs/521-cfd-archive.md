# 521 — Automatic verified archival for completed CFD runs

Status: planned
Depends on: none
Per il maintainer: Ogni calcolo fluidodinamico completato viene compresso e salvato automaticamente su un archivio esterno configurato, verificato integralmente prima di liberare spazio sul disco locale, lasciando un collegamento leggibile e ripristinabile.

## Goal

When an external archive destination is configured, every completed CFD run (`mesh`, `pipe`, `generic_flow` including
`twoPhaseEulerFoam`, and `light_history`, plus `e2e/` validation harnesses) is automatically streamed into an immutable,
self-describing stdlib-compressed archive revision capturing geometry, mesh, parameters, all parallel and reconstructed
fields, residuals, logs, measures, and provenance—listing any omission with exact recomputation instructions. Local
heavy files are freed only after full disk read-back verifies member list, sizes, per-file SHA-256, and whole-archive
SHA-256, and durable local metadata records the link and cleanup intent. Offline summaries stay readable without the
mount; full reopening uses verified reads or explicit restore without OS symlinks.

## Why

OpenFOAM runs write uncompressed ASCII fields and keep both `processor[0-9]*` and reconstructed directories during and
after execution, exhausting tight local drives (including `JARVISOS_HOST_DISK_PATH`). Deleting outputs early loses
reproducibility and parallel state that `reconstructPar` transforms; keeping them raw fills the host.

## Removes or replaces

Replaces premature filename/directory-parity deletion of `processor[0-9]*` (`drop_processor_copies`) on the archival
path, and replaces early `shutil.rmtree` of `beam*/postProcessing` in `e2e/light_history_validation.py` when archiving
is configured. Existing symlink-refusal checks, local safety limits, `scripts/backup.py`, and unmigrated legacy
`cfd_runs` paths stay untouched.

## What you will see

Ogni calcolo fluidodinamico completato compare in Design → CFD con lo stato dell'archivio, le revisioni salvate, la dimensione compressa e lo spazio locale liberato.
Quando il disco esterno è scollegato, l'elenco, i riepiloghi, i report e le stime restano leggibili con un avviso chiaro; campi 3D e dati pesanti tornano disponibili ricollegando l'archivio.
Dalla scheda del calcolo puoi aprire i dati verificati dall'archivio oppure ripristinare l'intero caso in locale controllandone l'integrità.

## Code facts checked at `044e38b69`

- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::drop_processor_copies` removes `processor[0-9]*` with `shutil.rmtree(..., ignore_errors=True)` whenever each entry name exists as a directory in `case_dir` (no symlink check, file verification, or error reporting).
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::execute_solver` and `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::execute_generic_flow` run `openfoam_reconstructpar` with `-latestTime` then call `drop_processor_copies`; `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::execute_euler_euler` reconstructs all written times then calls `drop_processor_copies`.
- `backend/app/modules/bluecad/cfd_pipe/casegen.py::control_dict` and `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_dictionaries` set `purgeWrite: 1` and `writeCompression: "off"` (matching `backend/app/modules/bluecad/cfd_pipe/solver_controls.py`); `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::_control_dict` sets neither.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::recover_interrupted` runs from `backend/app/main.py::lifespan` over `*/design_cfd_runs/*/*/run.json`; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::RUN_RE` defines valid run IDs.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_run_postprocess_lock` currently serializes only `read_generic_flow_run_fields_3d` and `repostprocess_generic_flow_run`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::repostprocess_generic_flow_run` calls `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::repostprocess_generic_flow`, which mutates `system/postProcess3dDict` and `postProcessing/` on `case_dir`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run`, `read_mesh_run`, `read_generic_flow_run`, `read_light_history_run`, `measure_run`, and `rerun_light_history_threshold` read run metadata, `postProcessing/pipe_probes`, `results.json`, or `field_g_w_m2.npy`; `read_run_fields`, `read_run_fields_3d`, and `read_generic_flow_run_fields_3d` delegate to `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_field_slice`, `read_field_surfaces_3d`, and `read_generic_field_surfaces_3d`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::verify_checked_mesh` and `backend/app/modules/bluecad/cfd_pipe/streamline_case.py::read_source_velocity` verify SHA-256 on `2/polyMesh` and `<final_time>/U` and refuse symlinks.
- `backend/app/modules/bluecad/cfd_pipe/mesh_limits.py::read_host` takes the scarcer free space between `data_root` and `JARVISOS_HOST_DISK_PATH`; `backend/app/modules/bluecad/cfd_pipe/mesh_limits.py::host_ceilings` reserves 10% of total disk; `backend/app/modules/bluecad/registry.py::_run_limited` enforces `RLIMIT_FSIZE` and polls `disk_bytes`.
- `backend/app/modules/coding/simulation_reports.py::_discover_workspace_runs`, `backend/app/modules/coding/simulation_reports.py::_read_cfd_logs`, and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::list_workspace_pipe_runs` read `design_cfd_runs/*/*/run.json` and `events.jsonl`; `backend/app/modules/engineering/runtime_estimator.py::_collect_cfd_samples` also globs legacy `cfd_runs/<workspace_id>/*/*/run.json` (no active writer in `backend/app/`).
- `backend/app/modules/workspaces/design_components.py::router`, `backend/app/modules/workspaces/design_mesh.py::router`, and `backend/app/modules/workspaces/design_generic_cfd.py::router` share prefix `/workspaces/{project_id}/design-versions/{version_id}/components` (serving `cfd-runs`, `cfd-mesh-runs`, `generic-cfd-runs`, `generic-cfd-runs/{run_id}/postprocess` via `repostprocess_component_generic_cfd_run`, and `light-history-runs`).
- `backend/app/core/config.py::Settings` and `backend/app/core/paths.py::JarvisPaths` own operator-configured runtime paths outside the repository.
- Validation harnesses (`e2e/generic_cfd_single_pipe_validation.py`, `e2e/euler_deen_validation.py`, `e2e/euler_airlift_validation.py`, `e2e/euler_diaz_validation.py`, `e2e/light_history_validation.py`) use temporary `JARVISOS_DATA_ROOT` dirs; `e2e/light_history_validation.py` deletes `beam*/postProcessing` after execution.

## Capability map entries touched

- `bluecad` (`cfd_pipe` archival, revision link, verified read/restore): `wired` via existing run read responses under `/workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/{cfd-runs,cfd-mesh-runs,generic-cfd-runs,light-history-runs}`.
- Restore action under the same existing `/workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/` prefix (exact route shape decided at `ready` and registered in `docs/MODULES.md`): `wired` from Design → CFD.

## Scope

In scope:
- Operator-configured external archive root outside repo and `data_root`; when unset, `archive_status="disabled"` with no archival deletion.
- Automatic archival when configured for finished `mesh`, `pipe`, `generic_flow` (single-phase and `twoPhaseEulerFoam`), and `light_history` runs plus `e2e/` validation harnesses (without changing physics or acceptance bands). Solver `state="finished"` stays independent of `archive_status` (`disabled` | `pending` | `archiving` | `verified` | `cleaning` | `failed` | `interrupted` | `restored`).
- Whole run capture including `processor[0-9]*`, reconstructed times, geometry, mesh, dicts, `postProcessing/`, `field_g_w_m2.npy`, logs/residuals, measures, and provenance; every omission listed in `omissions` with relative path/pattern, byte count, reason, and exact recomputation instructions.
- Streaming Python stdlib compression (`tarfile` with stdlib codec; format/codec recorded per revision, no fixed codec choice, no external dependency, no invented external reserve percentage).
- Immutable archive revisions (including new revisions after repostprocessing), atomic publication, durable cleanup intent, recoverable halfway-deletion cleanup, per-run concurrency control, and offline-safe local metadata with verified reads or explicit restore.

Out of scope (binding non-goals):
- Migrating or deleting legacy `cfd_runs` paths (read-only compatibility unchanged).
- External compression dependencies (`zstd`, `pigz`, `lz4`), cloud upload, or automatic archive retention/pruning (`AGENTS.md` first rule).
- Archiving non-CFD modules or replacing `scripts/backup.py`.
- Using OS symlinks for `case/` or `polyMesh`, weakening symlink-refusal checks, relaxing local disk safety limits, or adding runtime test bypass flags.

## Files likely touched

- `backend/app/core/config.py`, `backend/app/core/paths.py`
- `backend/app/modules/bluecad/cfd_pipe/archive.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/{case_runs,solver_execution,generic_flow_execution,euler_euler_execution,streamline_case,field_export}.py`
- `backend/app/modules/workspaces/{design_components,design_mesh,design_generic_cfd}.py`
- `backend/app/modules/bluecad/module.toml`
- `backend/tests/test_cfd_archive.py` (new), `backend/tests/test_cfd_disk_use.py`
- `e2e/{generic_cfd_single_pipe_validation,euler_deen_validation,euler_airlift_validation,euler_diaz_validation,light_history_validation}.py`

## Design constraints

- **Safe mounted destination, no bypass.** Archive root must be an absolute path outside the repo, git checkouts, and `data_root`, with no symlink components, verified mounted on a distinct device (`st_dev`) from `data_root` on every write, read, and restore. Never `mkdir` under an unmounted mountpoint. Reject `..`, absolute paths, NUL bytes, symlinks, hardlinks, FIFOs, and device nodes; enforce `resolved.is_relative_to(dest)`. Redact host mount paths from manifests, API responses, logs, and errors. No runtime/env/config flag may bypass mount, device, symlink, or verification checks.
- **Preserve parallel files; no parity deletion.** Never delete `processor[0-9]*` using filename/size parity checks (`reconstructPar` transforms them). When archiving is configured, preserve all `processor[0-9]*` files through full archive write, read-back, and SHA-256 verification; do not swallow deletion errors or follow symlinks.
- **Tight local disk, unchanged safety limits.** Stream directly to a temp file on the destination mount (metadata-only local overhead; no local archive staging or duplicate `case/`). Do not invent an external reserve percentage; enforce writability and handle `ENOSPC`/short writes cleanly without touching local files. Keep `mesh_limits.py::host_ceilings`, `RunLimits`, and `RLIMIT_FSIZE` unchanged: pre-archive solver peaks (`processor[0-9]*` + reconstructed dirs + `postProcessing/` + uncompressed ASCII, including multi-time `twoPhaseEulerFoam` runs) must fit within existing limits or refuse/stop cleanly rather than relaxing limits or discarding unarchived parallel files. Report measured `source_bytes`, `archive_bytes`, `compression_ratio`, and `freed_local_bytes`.
- **Atomic publication & recoverable cleanup.** Fsync temp archive and parent dir, reopen from disk to verify member list, sizes, per-file SHA-256, and whole-archive SHA-256, then atomically publish to a unique immutable revision path (never overwriting or deleting existing revisions). Persist and fsync `archive.json` and `run.json` (`archive_status="cleaning"` with the explicit verified removal list) before deleting any local file; delete only listed regular files/dirs (refusing symlinks/escapes). After a crash mid-cleanup, `recover_interrupted` keeps the verified archive authoritative and allows idempotent cleanup completion without data loss.
- **Concurrency, stale source & repostprocessing.** Serialize archival, cleanup, restore, repostprocess, case/field/mesh/velocity readers, and startup recovery per run. Re-verify source snapshot stability before publication; any change discards the temp archive, keeps local source intact, and sets `archive_status="failed"` (`source_changed_during_archive`). Repostprocessing reads verified inputs (or explicit restore) and publishes a new immutable archive revision without mutating prior revisions.
- **Offline summaries & reads.** Retain local metadata (`run.json`, `archive.json`, `setup.json`, `contract.json`, `geometry_spec.json`, `events.jsonl`) so listings, reports, and estimates work offline with clear mount-absent status. Field, mesh, velocity, and repostprocess readers use verified archive reads or explicit verified restore into a fresh local `case/`, returning typed `archive_mount_unavailable` (redacted paths) when unmounted. Solver `state="finished"` is never reverted by archive errors.

## Acceptance criteria

1. Unconfigured runs record `archive_status="disabled"`, perform no archival deletion, and leave outputs and legacy `cfd_runs` untouched.
2. Configured runs (`mesh`, `pipe`, `generic_flow`, `twoPhaseEulerFoam`, `light_history`) and `e2e/` validation harnesses automatically stream self-describing stdlib-compressed archives including `processor[0-9]*`, listing every omission with bytes, reason, and recomputation instructions.
3. No local heavy file or `processor[0-9]*` dir is removed before full disk read-back SHA-256 verification and durable `archive.json`/`run.json` cleanup-intent persistence; no deletion uses filename/size parity.
4. Corrupt read-back, `ENOSPC`, unmounted/same-device destination, unsafe tar members, or mid-archive source edits preserve local source, remove temp files, record redacted failure reasons, and keep solver `state="finished"`.
5. Crashes during `archiving` recover to `interrupted` with source intact; crashes halfway through `cleaning` keep the verified archive authoritative and allow idempotent cleanup retry.
6. Concurrent archival, cleanup, restore, repostprocess, and readers never observe partial deletion or partial restore.
7. Repostprocessing creates a new immutable verified archive revision without modifying or deleting prior revisions.
8. With the mount absent, listings, details, reports, and estimates remain readable with clear offline status; heavy reads and restore return `archive_mount_unavailable` with redacted paths.
9. Verified read or explicit restore reconstructs exact SHA-256-verified files without OS symlinks, refuses tampered/unsafe members, and passes `verify_checked_mesh`, `read_source_velocity`, field readers, and `repostprocess_generic_flow_run`.
10. `host_ceilings`, `RunLimits`, and `RLIMIT_FSIZE` remain unrelaxed; pre-archive peaks are bounded rather than bypassed; local archival overhead does not duplicate `case/`; byte metrics match measured values; no runtime test bypass flag or host path leak exists.

## Required tests

Offline unit/integration tests (`backend/tests/test_cfd_archive.py`, `backend/tests/test_cfd_disk_use.py`, using boundary doubles with no runtime bypass flag):
- Disabled no-op, legacy `cfd_runs` untouched, measured byte accounting, path redaction, and `e2e/` hook before cleanup.
- Full round-trip (archive → read-back verify → cleanup → offline metadata read → restore → byte-identical check) for `mesh`, `pipe`, `generic_flow`, and `light_history` including `processor[0-9]*` files differing in name/size from reconstructed files.
- Faults: corrupt byte, `ENOSPC`/short write, unmounted/same-device refusal, symlink/hardlink/`..`/absolute/NUL member, `source_changed_during_archive`, crash during `archiving`, halfway-`cleaning` recovery + retry, and hardened `drop_processor_copies` symlink/error handling.
- Repostprocess immutable second revision and concurrency serialization across archival, cleanup, restore, repostprocess, and readers.

Real-environment proof before merge:
1. Real distinct mounted filesystem (no mocked `st_dev` or `rmtree`) with real OpenFOAM artifacts (`mesh`, `pipe`, single-phase `generic_flow`, `twoPhaseEulerFoam`, `light_history`, parallel `processor[0-9]*`): prove full read-back verification, reclaimed space (`df`), offline summaries when unmounted, interrupted and halfway-cleanup recovery, repostprocess immutable revision, and full restore with existing readers passing.
2. Independent High-risk diff review by a second qualified session (another model family when available), clean-profile `e2e/` browser walk over Design → CFD archive status/offline notice/restore, and required CI checks green (`backend`, `gen-check`, `doc-paths`, `leak-guard`, `code-facts`, `spec-status`).

## Definition of done

Acceptance criteria 1–10 met, offline tests and real-mount proof green, independent High-risk diff review GO, browser walk evidence attached, CI green on exact head, `docs/MODULES.md` regenerated if routes changed, and `docs/specs/STATUS.md` updated to `merged`.
