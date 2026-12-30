# 521 — Automatic verified archival for completed CFD runs

Status: draft
Depends on: none
Per il maintainer: Ogni calcolo fluidodinamico completato viene compresso e salvato automaticamente su un archivio esterno configurato, verificato integralmente prima di liberare spazio sul disco locale, lasciando un collegamento funzionante per riaprirlo e controllarlo.

## Goal

Every completed CFD calculation (`mesh`, `pipe`, `generic_flow` including `twoPhaseEulerFoam`, and `light_history`, plus
opt-in `e2e/` validation harnesses) is automatically compressed to a configured external archive with its whole geometry,
mesh, parameters, final fields, residuals, logs, measures, and provenance. Every omission is listed in the archive
manifest with exact recomputation instructions. Only after the archive is read back in full and verified against the
source (member list, sizes, and SHA-256 of every file) does JarvisOS free local heavy directories and leave a durable,
archive-aware link so existing readers and reopening keep working.

## Why

Finished OpenFOAM runs write uncompressed ASCII fields (`writeCompression: off`) and can keep both reconstructed and
`processor[0-9]*` copies, filling the local or underlying host drive (`JARVISOS_HOST_DISK_PATH`). Deleting outputs loses
reproducibility; storing them raw exhausts local disk. Verified external archival keeps every completed calculation
recoverable and auditable without breaking existing readers or risking data loss on tight disks.

## Removes or replaces

Nothing is removed. `drop_processor_copies` is hardened (verify file parity and symlinks, report errors) rather than
replaced because it still prevents double-storage during `reconstructPar` before archiving. Existing symlink-refusal
guards in readers stay untouched.

## What you will see

Ogni calcolo fluidodinamico completato resta nell'elenco dei risultati in Design → CFD con lo stato dell'archivio, la dimensione compressa e lo spazio locale liberato.
Aprire i dettagli, i campi 3D o riavviare il post-processing di un calcolo archiviato usa il collegamento salvato e, se il disco esterno manca, mostra un avviso chiaro senza perdere i dati di sintesi.
Dalla scheda del calcolo puoi ripristinare in locale l'intero caso verificandone l'integrità rispetto all'archivio.

## Code facts checked at `5643210af`

- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::drop_processor_copies` removes `processor[0-9]*` once every entry name in each part exists as a directory in `case_dir`, using `shutil.rmtree(..., ignore_errors=True)` without file-level verification or symlink checks.
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::execute_solver` calls `drop_processor_copies` after `openfoam_reconstructpar` with `-latestTime`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::execute_generic_flow` calls `drop_processor_copies` after `openfoam_reconstructpar` with `-latestTime`, before 3D surface `openfoam_postprocess`, observable parsing, and `velocity_record`; sets `purgeWrite` to `1` and `writeCompression` to `"off"`.
- `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::execute_euler_euler` calls `drop_processor_copies` after `openfoam_reconstructpar` over all written times, before `openfoam_postprocess` and observable parsing.
- `backend/app/modules/bluecad/cfd_pipe/casegen.py::control_dict` writes `pipe` cases with `purgeWrite: 1` and `writeCompression: "off"`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::recover_interrupted` globs `*/design_cfd_runs/*/*/run.json` on startup via `backend/app/main.py::lifespan` and marks active runs interrupted.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_run_postprocess_lock` serializes `read_generic_flow_run_fields_3d` and `repostprocess_generic_flow_run` on a run directory.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` reads `run.json` and `contract.json`; `read_mesh_run` reads `run.json` and `setup.json`; `read_generic_flow_run` reads `run.json`; `read_light_history_run` reads `run.json`, `results.json`, and `field_g_w_m2.npy`; `read_events` reads `events.jsonl`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_fields` calls `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_field_slice` (`postProcessing/pipe_fields`); `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_fields_3d` calls `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_field_surfaces_3d` (`postProcessing/pipe_fields_3d`); `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_read_generic_flow_run_fields_3d` calls `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_generic_field_surfaces_3d` (`postProcessing/generic_fields_3d_flow` and `generic_fields_3d_wall`).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::repostprocess_generic_flow_run` delegates to `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::repostprocess_generic_flow`, which mutates `system/postProcess3dDict` and `postProcessing/` on `case_dir`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::measure_run` reads `<case>/postProcessing/pipe_probes/<time>/{p,U}` via `_probe_texts`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::rerun_light_history_threshold` reads `results.json` from the parent light-history run.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::verify_checked_mesh` reads `2/polyMesh` (`POLYMESH_FILES`) from `mesh_case_dir`, checks SHA-256 against `polymesh_sha256`, and refuses symlinks.
- `backend/app/modules/bluecad/cfd_pipe/streamline_case.py::read_source_velocity` reads `<final_time>/U` from `flow_case_dir` (called from `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_perform_light_history` and `backend/app/modules/workspaces/design_generic_cfd.py::_light_setup_staleness`), checks SHA-256, and refuses symlinks.
- `backend/app/modules/bluecad/cfd_pipe/mesh_limits.py::read_host` takes the scarcer free space between `data_root` and `JARVISOS_HOST_DISK_PATH`; `host_ceilings` reserves 10% of total disk.
- `backend/app/modules/coding/simulation_reports.py::_discover_workspace_runs` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::list_workspace_pipe_runs` discover runs via `design_cfd_runs/*/*/run.json` (also read by `backend/app/modules/agents/hermes/cfd_steps.py`, `backend/app/modules/project_knowledge/blocker_coverage.py`, and `backend/app/modules/process_stack/shear_exposure.py`); `backend/app/modules/engineering/runtime_estimator.py::_collect_cfd_samples` reads finished `run.json` files from `design_cfd_runs` and legacy `cfd_runs`.
- `backend/app/core/config.py::Settings` and `backend/app/core/paths.py::JarvisPaths` own operator-configured runtime paths outside the repository.
- Installed archival tools observed on this host: `tar` (GNU tar 1.35), `gzip` 1.12, `xz` 5.4.5, `bzip2` 1.0.8, `rsync` 3.2.8, `sha256sum` 9.4, `mksquashfs`/`unsquashfs`, `du`, `df`, `stat`, `findmnt`, `mountpoint`, and Python 3.12 stdlib (`tarfile`, `gzip`, `lzma`, `bz2`, `zipfile`). Absent: `zstd`, `pigz`, `lz4`, `b3sum`, `zfs`, Python `zstandard`/`lz4`/`py7zr`. Existing repo practice: `scripts/backup.py` (host restic with atomic status file), `scripts/benchmarks/openfoam/channel_benchmark.py` (stdlib `zipfile`), `scripts/host_ops.py` (member-validated `tarfile`).

## Capability map entries touched

- `bluecad` (`cfd_pipe` archival helper and reader fallback): `backend-only` until the restore route is wired, then `wired` for the archive status field on existing run reads and restore action in Design → CFD.
- `POST /workspaces/{workspace_id}/design/components/{component_id}/cfd-runs/{run_id}/restore` (exact route shape finalized at `ready`): `wired` from Design → CFD.

## Scope

In scope:
- Optional operator-configured external archive root (env/settings outside the repo and outside `data_root`). When unset, archiving is `disabled` with no local deletion.
- Automatic post-completion archival for every finished CFD run kind (`mesh`, `pipe`, `generic_flow`, `light_history`), preserving solver `state="finished"` independently of `archive_status` (`disabled` | `pending` | `archiving` | `verified` | `failed` | `interrupted` | `restored`).
- Whole run capture: geometry (`geometry_spec.json`, `constant/triSurface`, digests), mesh (`constant/polyMesh`, `2/polyMesh`, mesh logs), parameters (`contract.json`, `setup.json`, `0/`, `constant/`, `system/`, post-process settings, sources), final fields (all reconstructed time dirs, `postProcessing/`, `field_g_w_m2.npy`), residuals and logs (`events.jsonl`, `*.log`, `tool_runs`), measures and results (`run.json`, `results.json`, `measurement`, `observables`, `track_summaries`, `coverage`), and provenance (digests, `tool_versions`, lineage IDs).
- Explicit `omissions` array in the manifest for every excluded item (e.g. `processor[0-9]*` only after verified reconstruction; never silent drops), stating relative path/pattern, byte count, reason, and exact recomputation instructions from archived inputs.
- Stdlib-only archive format (`tar.xz` or `tar.gz`, no new dependency; exact choice recorded per archive in `archive.json`).
- Full read-back verification from the external archive against the live source tree (member list, sizes, per-file SHA-256, whole-archive SHA-256) before any local deletion.
- Durable local link (`archive.json` beside `run.json`, plus compact summary fields in `run.json`) preserving small metadata locally (`run.json`, `archive.json`, `setup.json`, `contract.json`, `geometry_spec.json`, `events.jsonl`) so run listing, reports, and estimates work even when the mount is absent.
- Archive-aware read/reopen path across existing readers (`verify_checked_mesh`, `read_source_velocity`, `read_field_slice`, `read_field_surfaces_3d`, `read_generic_field_surfaces_3d`, `repostprocess_generic_flow_run`, `measure_run`, `read_light_history_run`, `rerun_light_history_threshold`) without using OS symlinks.
- Hardening `drop_processor_copies` to verify file-level parity before removing `processor[0-9]*`, refuse symlinks, and surface errors instead of `ignore_errors=True`.
- Explicit opt-in helper call for `e2e/` validation scripts (`generic_cfd_single_pipe_validation.py`, `euler_*_validation.py`, `light_history_validation.py`).
- Startup recovery of interrupted archival (`archive_status == "archiving"` -> `"interrupted"`, leaving local source intact) and atomic retry.

Out of scope (binding non-goals):
- Archiving non-CFD modules (Process, FreeCAD FEM, Studio) or replacing `scripts/backup.py`.
- Adding external compression dependencies (`zstd`, `pigz`, `lz4`) or cloud/object-storage upload.
- Replacing `case/` or `polyMesh` with OS symlinks or breaking symlink-refusal checks.
- Automatically pruning/deleting external archives (no retention cap; per `AGENTS.md` first rule).
- Changing solver numerics, `purgeWrite`, or `writeCompression` behavior (tracked separately if needed).
- Re-running failed or interrupted calculations automatically.

## Files likely touched

- `backend/app/core/config.py`, `backend/app/core/paths.py`
- `backend/app/modules/bluecad/cfd_pipe/archive.py` (new, focused archival/verify/read/restore module)
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py` (`drop_processor_copies`)
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py` (`verify_checked_mesh`, `repostprocess_generic_flow`)
- `backend/app/modules/bluecad/cfd_pipe/streamline_case.py` (`read_source_velocity`)
- `backend/app/modules/bluecad/cfd_pipe/field_export.py`
- `backend/app/modules/workspaces/design_generic_cfd.py` (and CFD run route/panel for restore + status)
- `backend/app/modules/bluecad/module.toml`
- `backend/tests/test_cfd_archive.py` (new), `backend/tests/test_cfd_disk_use.py`
- `e2e/*validation*.py` (opt-in hook only, no runtime change to bands/maths)

## Design constraints

- **Stream directly to archive mount; never stage locally.** Write temporary archive `<archive-root>/.../.<run_id>.<nonce>.tmp` on the target filesystem, fsync file and parent dir, verify by reopening from disk, then atomically `os.replace` to the final archive path. Peak extra local disk usage is bounded to metadata files only.
- **Honest tight disk budget.** Before writing, check free space on the archive filesystem (reserving 10% total disk per `mesh_limits.host_ceilings`, or explicit configured reserve) and report `ENOSPC` / insufficient space cleanly without touching local files. Report exact `source_bytes`, `archive_bytes`, `compression_ratio`, and `freed_local_bytes` (measured after deletion, never estimated).
- **Missing mount fails closed.** Require an absolute archive root outside the repo and outside `data_root`, not a symlink component or git checkout. Verify it is mounted and on a distinct device (`st_dev`) from `data_root` (explicit opt-in flag for same-device isolated offline tests only). Never `mkdir` under an unmounted mountpoint and silently write to the local drive. When unmounted during read/restore, return typed `archive_mount_unavailable` without leaking machine paths.
- **Path safety.** Build archive relative paths strictly from validated IDs (`workspace_id`, `component_id`, `run_id` matching `RUN_RE`). Reject `..`, absolute paths, NUL bytes, symlinks, hardlinks, FIFOs, and device nodes in both source walks and tar member extraction. Enforce `resolved.is_relative_to(dest)` on extract/restore. Redact archive filesystem paths from API responses, logs, and errors.
- **Stale source and concurrency.** Hold `_run_postprocess_lock(run_dir)` across source snapshotting, archiving, read-back verification, source re-stat/re-hash, manifest commit, and local cleanup. If any source file changed, appeared, or disappeared during archiving (e.g. concurrent post-process or external edit), discard the temp archive, preserve local source, and record `archive_status = "failed"` with `source_changed_during_archive`.
- **Failure, interrupt, and recovery.** Solver completion is never reverted by an archive failure. Crash during `archiving` leaves the local source intact; `recover_interrupted` sets `archive_status = "interrupted"` so retry can run cleanly. Never delete local source until `archive.json` and `run.json` are atomically written and fsynced. Never overwrite an existing archive for the same run unless its SHA-256 matches identically.
- **Usable link without OS symlinks.** `archive.json` stores format, relative archive key, archive SHA-256, per-file SHA-256 table, `omissions`, timestamps, and byte counts. When local `case/` is absent, readers resolve requested files via verified read-through or explicit restore into a fresh local `case/` directory (verified per-file before replacing). No existing symlink-refusal check is weakened.
- **No machine paths or private data.** Manifests and repo files store archive-relative keys only, never host mount paths.

## Acceptance criteria

1. When unconfigured, archiving records `archive_status = "disabled"`, performs no deletion, and changes no existing run output.
2. When configured on a mounted external filesystem, every finished `mesh`, `pipe`, `generic_flow` (single-phase and `twoPhaseEulerFoam`), and `light_history` run is automatically compressed into a single archive containing geometry, mesh, parameters, final fields, residuals/logs, measures, and provenance, with every omission listed alongside recomputation instructions.
3. Local heavy directories are deleted only after full disk read-back confirms exact member list, byte sizes, and SHA-256 of every archived file plus whole-archive SHA-256, and after `archive.json` and `run.json` are durably persisted.
4. Any mismatch, corrupt read-back, `ENOSPC`, missing/unmounted target, same-device target (without test flag), symlink member, path traversal, or stale/modified source leaves the local source completely intact, removes temporary archive parts, records a truthful `failed`/`interrupted` status with reason code, and keeps solver `state == "finished"`.
5. Restart recovery (`recover_interrupted`) converts in-flight `archive_status == "archiving"` to `"interrupted"` without deleting local files or fabricating success; retry succeeds cleanly.
6. After local freeing, metadata/discovery/report/estimate readers continue working with the mount absent; field/mesh/velocity/repostprocess readers either read verified archived content or restore cleanly without weakening symlink checks, and fail with `archive_mount_unavailable` (redacted paths) when the mount is absent.
7. Restore reconstructs the exact original local layout, verifies every file SHA-256 against `archive.json`, refuses corrupted/extra/unsafe tar members, and allows downstream `verify_checked_mesh`, `read_source_velocity`, `read_generic_flow_run_fields_3d`, and `repostprocess_generic_flow_run` to pass identically.
8. `drop_processor_copies` verifies matching file presence/size (and refuses symlinks) before removing `processor[0-9]*`, never silently swallows errors on missing/unreconstructed data, and reports any failure cleanly.
9. `source_bytes`, `archive_bytes`, `compression_ratio`, and `freed_local_bytes` match measured values before and after cleanup; peak local disk overhead during archiving does not duplicate the case directory.
10. Opt-in archival helper works for `e2e/` validation scripts without altering declared physics or GCI bands.
11. Independent review and real-environment proof gates (below) pass on the exact implementation head.

## Required tests

Offline unit/integration tests in `backend/tests/test_cfd_archive.py` and `backend/tests/test_cfd_disk_use.py`:
- Unconfigured (`disabled`) no-op behavior and solver state isolation.
- Full round-trip archive → full read-back verify → local free → metadata read (mount absent) → restore → byte-identical check for `mesh`, `pipe`, `generic_flow`, and `light_history` fixtures.
- Omission manifest completeness (including `processor[0-9]*` with recomputation command; refusing omission when a time exists only in processor dirs).
- Injected faults: corrupted archive byte during read-back, truncated write/`ENOSPC`, missing/unmounted root, same-device refusal, symlink/hardlink/`..`/absolute tar member injection, source file modified mid-archive (`source_changed_during_archive`), and crash/restart recovery (`archiving` → `interrupted`).
- Concurrency test: `_run_postprocess_lock` prevents `repostprocess_generic_flow_run` from racing with archival.
- Existing reader parity tests on archived runs (`verify_checked_mesh`, `read_source_velocity`, `read_field_slice`, `read_field_surfaces_3d`, `read_generic_field_surfaces_3d`, `measure_run`, `read_light_history_run`, `rerun_light_history_threshold`, `_discover_workspace_runs`).
- Path redaction check on errors and `archive.json` (no host mount path leaked).
- Hardened `drop_processor_copies` tests (partial time, mismatched file, symlink refusal).

## Risk & proof gates

**Risk: High** (irreversible local deletion, external mount boundary, path safety, lock/restart recovery).
Before moving `planned` → `ready`: independent adversarial spec review (`docs/PROCESS.md` §3 rule 9) resolving the open items below.
Before merging implementation:
1. Full diff review by a second qualified session (another model family when available).
2. Real-environment proof on an isolated real external mount (or distinct mounted filesystem, never mocking `st_dev` or `shutil.rmtree`) using real OpenFOAM case artifacts (single-phase, Euler-Euler, mesh, and light history): prove full read-back SHA-256 verification, actual disk space reclaimed (`df`), missing-mount failure/recovery, interrupted-archive recovery, and full restore with existing readers passing.
3. UI change browser walk (`e2e/`) over Design → CFD archive status and restore action from a clean profile.
4. All required CI checks green (`backend`, `gen-check`, `doc-paths`, `leak-guard`, `code-facts`, `spec-status`).

## Unresolved issues

1. **Compression codec (`tar.xz` vs `tar.gz`)**: `zstd` and `pigz` are absent on the host; benchmark stdlib `lzma` (`tar.xz`, smallest) vs `gzip` (`tar.gz`, faster, lower CPU on shared 8 cores) on real cases before locking default.
2. **External archive read path**: decide whether readers read individual members on demand (e.g. `U`, `2/polyMesh`, VTK) into a temporary verified buffer, or always require an explicit restore to local `case/` (simpler, predictable disk usage, avoids repeated decompression of solid `tar.xz`).
3. **Free-space check threshold**: confirm whether 10% total disk reserve (matching `mesh_limits.host_ceilings`) applies on the external archive mount as well, or a configurable byte reserve for very large external drives.
4. **Validation run root**: confirm whether `e2e/` validation scripts (which currently run under `tempfile.mkdtemp`) should archive automatically when `JARVISOS_CFD_ARCHIVE_ROOT` is set or only via explicit CLI flag, and whether `purgeWrite: 1` remains acceptable for steady cases or needs an optional full-history mode.
5. **Pre-existing `runtime_estimator.py` legacy path**: `_collect_cfd_samples` also globs `cfd_runs/<workspace_id>/*/*/run.json` with no active writer in `backend/app/modules/`; confirm whether to ignore or migrate read-only legacy data.

## Definition of done

Acceptance criteria 1–11 met, offline tests and real-environment proof green, independent High-risk diff review GO, CI green on exact head, `docs/specs/STATUS.md` updated to `merged`, `docs/MODULES.md` regenerated if routes changed, and summary written.
