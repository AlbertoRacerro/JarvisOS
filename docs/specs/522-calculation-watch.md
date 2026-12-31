# 522 — Live Calculation Watch, Non-Destructive Time Integrity, and Safe Pause

Status: draft
Depends on: 490
Per il maintainer: mentre un calcolo lungo gira, Jarvis lo sorveglia senza mai ucciderlo per un timer scaduto o su iniziativa di un'AI, tiene traccia onesta del tempo trascorso, avvisa in italiano su Slack con prove e opzioni di recupero, e consente solo pause reversibili e verificabili.

## Request & Risk Classification

- Request id: `req-b8553e8c`
- Risk tier: **High** (lifecycle of durable jobs and solver subprocesses, race-resistant process signalling, orphan ownership, outbound Slack egress, and optional policy-gated AI pause proposals).
- Evidence before merge: offline tests, CI green on exact head, severe review plus second-session High-risk diff review, and isolated real-process / OpenFOAM proof (no live data root, no port 8000).

## Goal

Keep long-running calculations alive across retries, pauses, and wrapper/backend restarts by removing work-destroying time limits while retaining real safety protections (memory, disk, output limits, admission capacity) and explicit user cancellation. Pair honest elapsed/paused/gap reporting with deterministic early signals, entitlement-aware CPU-starvation checks, race-resistant whole-job pause/resume owned by one deterministic controller, policy-gated advisory AI pause proposals (never cancellation), and sanitized plain-Italian Slack alerts.

## Why

Today's stack destroys valid compute on arbitrary wall timers (`relay_jobs.py`, `registry.py`, worker scripts, `e2e/` harnesses), auto-kills surviving children when a wrapper dies, signals numeric PIDs without race resistance, and lacks a safe path from periodic advisory AI assessment to a reversible pause. Fixing ownership and time limits first yields immediate safety without blocking on unmerged specs.

## Removes or replaces

- Work-destroying solver/job/worker/harness deadline kills (replaced by elapsed reporting, soft warnings, or policy-gated reversible pause; see inventory below).
- Automatic `SIGKILL` of surviving children in `scripts/relay_jobs.py::_settle_dead_wrapper`.
- Unneeded timing infrastructure: drops cross-clock `remaining_budget_s`, speculative `phase_elapsed_s` sprawl, and mandatory edits to every worker/adapter in Slice 1.
- No existing run store, job register, or Slack notifier is replaced; no mandatory edits to reserved scripts (`scripts/relay_observe.py`, `scripts/commitments.py`).

## What you will see

1. Un calcolo lungo non viene più interrotto da un timer automatico: vedi il tempo attivo trascorso, eventuali pause e gli eventuali periodi non osservati, con avvisi invece che uccisioni.
2. Quando emergono anomalie (divergenza, Courant, deriva di conservazione, calo di `deltaT`, pressione disco/memoria, stallo o saturazione CPU), ricevi su Slack un avviso in italiano con prove misurate, azione eventualmente presa e opzioni di recupero.
3. Un calcolo può essere messo in pausa e ripreso in sicurezza (e, solo se la policy lo autorizza esplicitamente, su proposta AI validata dal controllore deterministico); nessuna AI può annullarlo o terminarlo.

## Review disposition (adversarial NO-GO)

| # | Finding | Disposition in this draft |
| --- | --- | --- |
| 1 | **P1 — Time limits still destroy work** | **Accepted.** Added full verified inventory of solver, suite, durable-job, worker, and harness deadlines (including `origin/impl/507-iate-bubble-size:e2e/euler_iate_validation.py`). Removed `remaining_budget_s` and replaced work-destroying expiry with elapsed reporting, soft warnings, or verified reversible pause; kept resource limits, explicit user cancellation, and short non-destructive request/observation timeouts. |
| 2 | **P1 — AI judgment cannot cause the requested pause** | **Accepted.** Added a typed, policy-gated handoff letting validated AI pause proposals (`pause_whole_job` / `pause_checkpoint`) reach the single deterministic owner, which independently verifies policy, fresh evidence, identity/ownership, pause support, and cooldown before acting. Zero cancel/kill/stop/settings authority for any model. |
| 3 | **P1 — Orphan handling can still kill live work** | **Accepted.** Reconciled explicitly with unmerged Spec 518: wrapper/backend loss is **never** permission to terminate a surviving calculation. Survivors stay `orphaned`, hold their admission slot, freeze `active_elapsed_s` at the last durable beat with `unobserved_gap_s`, remain observable read-only, and are stopped only by explicit user cancellation. Flagged conflict in Spec 518 (`docs/specs/518-freeform-fluid-journey.md:53`) for reconciliation before 518 merges. |
| 4 | **P1 — Process-tree check too weak for signalling** | **Accepted.** Replaced numeric-PID re-checks with race-resistant primitives verified on this host: per-job cgroup v2 `cgroup.freeze` (primary, atomic across forks) or `PR_SET_CHILD_SUBREAPER` + `os.pidfd_open`/`signal.pidfd_send_signal` with two-pass quiescent coverage check and rollback. Spec 518's `flock` is treated strictly as liveness evidence, never freeze proof. Pause refuses cleanly if coverage cannot be proved. |
| 5 | **P2 — CPU starvation evidence insufficient** | **Accepted.** Starvation checks compare solver progress and CPU ticks over a measured interval against effective CPU entitlement (`sched_getaffinity` / `Cpus_allowed_list` and cgroup v2 `cpu.max`), competing demand, and `state`/`wchan`, reporting `entitlement_source` and `uncertainty`. Observer/AI runs low-priority and skips when host pressure is critical. |
| 6 | **P2 — Delivery scope broader than first safe outcome** | **Accepted.** Replaced monolithic delivery with 5 incremental, independently testable slices starting independently of unmerged Spec 518 (`Depends on: 490` only). |

## Code facts checked at `ba7b97e94` (and `221e36517` for `origin/impl/507-iate-bubble-size`)

- `scripts/relay_jobs.py::MAX_WALL_HOURS` (`24.0`, line 64), `scripts/relay_jobs.py::start` (lines 439–440, 481), `scripts/relay_jobs.py::run_wrapper` (lines 585, 616–627), `scripts/relay_jobs.py::_is_stale_unknown` (lines 345–349): `deadline` triggers `_stop_tree` and terminates live compute/worker jobs.
- `scripts/relay_jobs.py::_settle_dead_wrapper` (lines 660–674) and `scripts/relay_jobs.py::_stop_tree` (lines 784–818): kill surviving children with numeric `os.kill(pid, ...)` after wrapper loss or stop.
- `scripts/relay_jobs.py::BEAT_EVERY` (`5.0`), `scripts/relay_jobs.py::BEAT_LIMIT` (`180.0`), `scripts/relay_jobs.py::RUNNER_BEAT_LIMIT` (`15.0`), `scripts/relay_jobs.py::effective_status` (line 299), `scripts/relay_jobs.py::live_roots` (line 352), `scripts/relay_jobs.py::cancel` (line 883), `scripts/relay_jobs.py::resume` (line 858): heartbeats write a single monotonic float to `.alive`; `cancel` is explicit user cancellation.
- `scripts/relay_diagnostics.py::snapshot` (line 84), `scripts/relay_diagnostics.py::delta` (line 119), `scripts/relay_diagnostics.py::compare` (line 138), `scripts/relay_diagnostics.py::journal_metadata` (line 73): read-only `/proc` deltas (`cpu_ticks_delta`, `io_delta`, `threads`, journal `size`/`mtime_ns`), with no CPU affinity/quota entitlement; hard-limited to 32 ancestors and 60 s CLI deadline.
- `scripts/relay_continuity_notify.py::Notifier` (line 455), `scripts/relay_continuity_notify.py::PAGER_EVENTS` (line 105), `scripts/relay_continuity_notify.py::QUIET_EVENTS` (line 108), `scripts/relay_continuity_notify.py::SLACK_MESSAGE_LIMIT` (`40_000`, line 442), `scripts/relay_continuity_notify.py::message_parts` (line 445), `scripts/relay_continuity_notify.py::mention_urgent` (line 222): fixed-endpoint Slack egress (no proxies/redirects), `0600`/`O_NOFOLLOW` bot creds, multi-part split, Spec 490 quiet-pager classification.
- `scripts/worker_routing.py::FREE_LISTS` (line 260), `scripts/worker_routing.py::below_reserve` (line 209), `scripts/worker_routing.py::read_pools` (line 2341), `scripts/worker_routing.py::decide` (line 2804): free/included pool metadata and reserve checks.
- `scripts/agy_worker.py::run_argv` (lines 368–370, 489–499), `scripts/copilot_worker.py` (lines 568–578), `scripts/local_worker.py` (lines 642, 693–695, 722–724), `scripts/opencode_worker.py` (lines 782–818): worker deadlines kill subprocess groups with `SIGKILL` (`opencode_worker.py` defaults `--timeout` to `None`).
- `backend/app/modules/bluecad/registry.py::_run_limited` (lines 440–441, 487), `backend/app/modules/bluecad/registry.py::run_tool` (lines 515–516, 549–597), `backend/app/modules/bluecad/registry.py::_ToolProcesses` (line 268), `backend/app/modules/bluecad/registry.py::_signal_tool` (lines 341–349): kills on `wall_seconds` or `timeout` using numeric `killpg`/`os.kill`; returns `usage=None` when `limits` is `None`. Keeps `memory_bytes`, `disk_bytes`/`RLIMIT_FSIZE`, and `output_bytes` limits.
- `backend/app/modules/bluecad/cfd_pipe/mesh_limits.py::LIMIT_FIELDS` (`wall_seconds` domain `10.0..43_200.0`, line 42), `backend/app/modules/bluecad/cfd_pipe/mesh_limits.py::read_host` (line 77), `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` (`wall_seconds` lines 240–243).
- `backend/app/modules/bluecad/cfd_pipe/residuals.py::ResidualStream` (line 45), `backend/app/modules/bluecad/cfd_pipe/residuals.py::converged` (line 130), `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::parse_euler_log` (line 401), `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::temperature_limit_counts` (line 232), `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::ALPHA_MIN` / `ALPHA_MAX` / `MAX_LIQUID_VOLUME_DRIFT` / `MAX_GAS_MASS_IMBALANCE` (lines 380–384), `backend/app/modules/bluecad/cfd_pipe/run_quality.py::run_quality` (line 90), `backend/app/modules/bluecad/fem_adapter_base.py::_ERROR_PATTERN` / `_DIVERGED_PATTERN` (lines 20–21).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::MAX_EVENTS` (`20000`), `MAX_EVENT_BYTES` (`8 MiB`), `MAX_LINE_CHARS` (`1000`), `request_stop` (line 1666), `_settled` (line 169), `recover_interrupted` (line 179): `keep_last_state` is refused for `twoPhaseEulerFoam`; events truncate past caps.
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::PARALLEL_STEP_TIMEOUT_S` (`600`, line 34) and `_ask_safe_stop` (line 120); `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::_ask_safe_stop` (line 1495); `backend/app/modules/bluecad/cfd_pipe/mesh_execution.py::prepare_checked_mesh` (`timeout=120`, line 79); `backend/app/modules/bluecad/cfd_pipe/snappy_execution.py::run_snappy_mesh` (lines 179, 193); `backend/app/modules/bluecad/cfd_pipe/light_execution.py::_Runner` (lines 117, 121); `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::execute_euler_euler` (lines 863, 869); `backend/app/modules/bluecad/cfd_adapter.py::OpenFoamEvaluator` (`request.deadline_at`, lines 204–270); `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` (`timeout_s` default `60`, line 79); `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` (`timeout_s=60.0`, line 40); `backend/app/modules/bluecad/freecad_fem/execution.py::make_limits` (line 116); `backend/app/modules/bluecad/freecad_fem/service.py` (lines 521–522).
- `backend/app/modules/ai/execution.py::run_ai_task` (line 956): sole product AI entrypoint creating an `ai_jobs` row (`route_class="auto"` never calls an external provider).
- `e2e/euler_deen_validation.py` (lines 78, 300–305, 345–350), `e2e/generic_cfd_single_pipe_validation.py` (lines 724–729): poll on `time.time()` and stop waiting at deadlines.
- `origin/impl/507-iate-bubble-size:e2e/euler_iate_validation.py` (`221e36517`): defines `SuiteBudget` (line 287), `SuiteBudgetExhausted` (line 263), `MeshRunTimeoutError` (line 275), `--suite-budget-s` / `--timeout-s` (lines 3266–3268), `_generation_fingerprint` (lines 1974–1989), `_nominal_run_values` (lines 2003–2013), `_expected_setup_digest` (lines 2016–2025), and `ResumeSource` (line 2075). Poll expiry stops waiting and calls `stop_component_generic_cfd_run` (lines 860–873).
- Host platform check: Linux kernel `6.18.33.2`, Python exposes `os.pidfd_open` and `signal.pidfd_send_signal`, cgroup v2 is mounted (`/sys/fs/cgroup/cgroup.controllers`).

## Capability map entries touched

- `backend/app/modules/bluecad`: extended (keeps `live` / `in-development` states) — non-destructive elapsed-time reporting in `registry.py` and CFD/FEM callers, uncapped log-tail diagnostics, deterministic signals, race-resistant pause/resume, and optional `run_ai_task` advisory proposals.
- Control-plane scripts (`scripts/relay_jobs.py`, `scripts/relay_diagnostics.py`, `scripts/relay_continuity_notify.py`): not backend rows in `docs/MODULES.md`. No mandatory edits to `scripts/relay_observe.py` or `scripts/commitments.py` (reserved in Specs 495/496).

## Scope

In scope:
- Complete deadline inventory and non-destructive replacement (retaining safety limits, explicit user cancel, and short request/observation timeouts).
- Minimal honest timing sidecars (`active_elapsed_s`, `paused_elapsed_s`, `unobserved_gap_s`, `started_at`, `last_observed_at`, `ended_at`, `clock_basis`).
- Orphan handling reconciled with unmerged Spec 518 (no auto-kill on wrapper/backend death).
- Race-resistant whole-job pause/resume (cgroup v2 `cgroup.freeze` primary; `PR_SET_CHILD_SUBREAPER` + `pidfd` fallback with coverage proof and rollback).
- Entitlement-aware CPU starvation evidence and low-overhead observation.
- Deterministic signals, uncapped solver-log tailing, policy-gated advisory AI pause proposals routed to the single deterministic owner, and Italian Slack alerts via `Notifier`.
- `e2e/euler_iate_validation.py` (`origin/impl/507-iate-bubble-size`) digest and `ResumeSource` compatibility contract.

Out of scope (binding non-goals):
- AI-initiated cancellation, killing, `SIGTERM`/`SIGKILL`, `controlDict` mutation, settings edits, or automatic reruns.
- Paid/metered external AI calls for watch assessments.
- Modifying `docs/specs/STATUS.md`, `docs/specs/518-freeform-fluid-journey.md`, or reserved scripts (`scripts/relay_observe.py`, `scripts/commitments.py`).
- Depending on unmerged Spec 518 for Slice 1.
- A second run store, job registry, or Slack client.

## Design constraints

### 1. Inventory and replacement of work-destroying deadlines (P1 #1)

| Layer & location | Current enforced limit | Replacement contract |
| --- | --- | --- |
| `scripts/relay_jobs.py` (`MAX_WALL_HOURS`, `deadline`, `_stop_tree`, `_is_stale_unknown`) | `24.0 h` start bound; wrapper kills tree at `deadline` | Keep `elapsed_s` reporting and optional `warn_after_s` alert (no kill). No default terminating `deadline`; explicit caller-selected `pause_after_s` triggers verified reversible pause only. |
| `backend/app/modules/bluecad/registry.py` (`_run_limited`, `run_tool`) | Kills on `wall_seconds` / `timeout` (all three branches) | Add non-terminating mode (`wall_seconds=None` / `timeout=None` allowed) that reports monotonic `elapsed_seconds` even without `limits` and emits soft-warning callback instead of killing. Keep `memory_bytes`, `disk_bytes`/`RLIMIT_FSIZE`, `output_bytes`, and `cancel` Event intact. |
| `backend/app/modules/bluecad/cfd_pipe/` (`solver_execution.py` `PARALLEL_STEP_TIMEOUT_S=600`, `mesh_execution.py` `timeout=120`, `snappy_execution.py`, `light_execution.py`, `generic_flow_execution.py`, `euler_euler_execution.py`) | Hard step/run wall kills | Default to elapsed reporting + warning; retain explicit user cancel (`cancel` Event / `request_stop`). Keep `mesh_limits.py` / `generic_flow_settings.py` `wall_seconds` schema field readable for legacy runs and digests. |
| `cfd_adapter.py`, `fem_adapter.py`, `mesh_adapter.py`, `freecad_fem` | `deadline_at`, `timeout_s=60`, `solver_timeout_s` | Report monotonic elapsed time and preserve `usage` on all outcomes; move destructive expiry to soft warning / optional reversible pause. |
| `scripts/agy_worker.py`, `copilot_worker.py`, `local_worker.py`, `opencode_worker.py` | `proc.communicate` / wall `deadline` → `SIGKILL` | Slice 5: default to non-terminating elapsed tracking + warning (`opencode_worker.py` already defaults to `None`); retain explicit user cancel and `QUOTA_TIMEOUT` / HTTP probe timeouts. |
| `e2e/euler_deen_validation.py`, `e2e/generic_cfd_single_pipe_validation.py` | `time.time()` poll deadline stops waiting | Replace with `time.monotonic()` elapsed reporting and periodic status prints; stop only on terminal run state, explicit interrupt, or opt-in `--pause-after-s`. |
| `origin/impl/507-iate-bubble-size:e2e/euler_iate_validation.py` (`221e36517`) | `SuiteBudget`, `--suite-budget-s`, `--timeout-s` call `stop_component_generic_cfd_run` on expiry | Make `--suite-budget-s` opt-in warn-or-pause (never calls `stop_component_generic_cfd_run` by default); replace `time.time()` assumptions with `time.monotonic()` elapsed reporting. |

**Retained protections (do not remove):**
- OS/resource safety limits: `memory_bytes`, `disk_bytes`, `RLIMIT_FSIZE`, `output_bytes`, `PR_SET_CHILD_SUBREAPER`, admission caps (`MAX_CORES`, `MAX_GPUS`, `MAX_RUNNING`, `MAX_WORKERS`).
- Explicit user cancellation: `relay_jobs.cancel`, `case_runs.request_stop`, UI Stop button, `KeyboardInterrupt`.
- Short non-destructive request/observation timeouts: HTTP/API probes (`local_worker.py` `timeout=1.5`/`2.0`), `QUOTA_TIMEOUT`, `reader.join(timeout=5.0)`, Slack POST (`timeout=10.0`), poll sleeps, lock waits.

### 2. IATE harness digest & resume compatibility (`origin/impl/507-iate-bubble-size`, `221e36517`)

- `ResumeSource` reuses a Criterion 4 run **only** when all three digests (`candidate_digest`, `mesh_setup_digest`, `setup_digest`) **and** `_generation_fingerprint()` (SHA-256 of `backend/app/modules/bluecad/**/*.py`, `workspaces/{design_components,design_mesh,design_generic_cfd}.py`, and `JARVISOS_BLUECAD_TOOL_REGISTRY`) match exactly.
- `_nominal_run_values` and `_expected_setup_digest` include `wall_seconds` in `setup_digest`, and `check_wall_time_domain` checks `SETTING_FIELDS["wall_seconds"].domain` (`10..43_200 s`).
- **Contract:**
  1. Do **not** alter `ResumeSource` to ignore digest or `_generation_fingerprint()` mismatches (fail-closed reuse honesty).
  2. Keep `SETTING_FIELDS["wall_seconds"]` valid and present for recorded-run digestion and `check_wall_time_domain`; control non-terminating enforcement via a separate runtime option (default: warn, do not kill) outside `setup_digest` where legacy run comparison requires identical `setup_digest`.
  3. Explicitly document that any edit under `backend/app/modules/bluecad/**/*.py` changes `_generation_fingerprint()`, so resuming a pre-522 Criterion 4 evidence directory after backend changes must **honestly refuse** reuse with the existing reason string rather than silently mixing code versions.
  4. Re-add tests covering both matching reuse and honest refusal when `wall_seconds`, `setup_digest`, or `_generation_fingerprint()` differs.

### 3. Minimal honest timing contract

Persist one additive JSON sidecar (`<id>.timing.json`, atomic temp + `fsync` + `os.replace`) alongside existing records (leaving `relay-jobs.v1` and `run.json` readable by older code):
- `clock_basis`: `"CLOCK_MONOTONIC"` for durations; UTC ISO timestamps (`started_at`, `last_observed_at`, `ended_at`) for display only (never subtracted for active time).
- `active_elapsed_s`: monotonic duration accumulated across executed legs and pauses (updated on each heartbeat / progress tick).
- `paused_elapsed_s`: verified frozen/checkpoint-paused duration.
- `unobserved_gap_s`: delta between `last_observed_at` and discovery/recovery time when a wrapper, backend, or host restart creates an unmonitored gap (never added to `active_elapsed_s`).
- Legacy records without a sidecar report `timing_source: "legacy_wall_clock_estimate"` and `active_elapsed_s: null` (never fabricated).

### 4. Orphan handling reconciled with unmerged Spec 518 (P1 #3)

- **Conflict noted:** `scripts/relay_jobs.py::_settle_dead_wrapper` currently `SIGKILL`s surviving children, and unmerged Spec 518 (`docs/specs/518-freeform-fluid-journey.md:53`) plans to stop lock-holding survivors during backend recovery.
- **522 contract:** loss of a wrapper or backend is **never** permission to terminate a surviving calculation.
  1. Surviving verified processes transition to `orphaned` (not `interrupted`, not `failed`), preserve their admission slot (`MAX_CORES`/`MAX_GPUS`/`MAX_RUNNING` or `MAX_ACTIVE_GLOBAL`), freeze `active_elapsed_s` at the last durable beat, and accumulate `unobserved_gap_s`.
  2. Restored owners attach **read-only** (diagnostics, log tail, disk/memory) and emit an Italian Slack alert with evidence and recovery choices (keep observing, pause safely if race-resistant coverage holds, or manually cancel).
  3. An orphan is terminated **only** by explicit user cancellation. Releasing its slot happens automatically once verified exit occurs (dead `pidfd` / released `flock` / empty cgroup).
  4. Slice 1 implements this without depending on unmerged Spec 518. Before Spec 518 merges, reconcile its recovery clause (`518:53`) with this rule.

### 5. Race-resistant identity, whole-job coverage, and pause/resume (P1 #4)

- **No numeric-PID signalling for pause:** existing `scripts/relay_jobs.py::_stop_tree` and `backend/app/modules/bluecad/registry.py::_signal_tool` use numeric PIDs / `killpg`. Pause **must** use a race-resistant mechanism:
  - **Primary — cgroup v2 freeze:** run the child tree inside a dedicated per-job leaf cgroup (excluding wrapper/backend/`serve`). Pause writes `1` to `cgroup.freeze` and confirms `frozen 1` in `cgroup.events` (atomic across concurrent forks). Resume writes `0` and confirms `frozen 0`.
  - **Fallback — `PR_SET_CHILD_SUBREAPER` + `pidfd`:** open each member with `os.pidfd_open(pid)`, verify identity (`starttime`, `pid_namespace`, `boot_id`) on that descriptor's `/proc/<pid>`, and send `SIGSTOP`/`SIGCONT` exclusively via `signal.pidfd_send_signal(fd, sig)`. Repeat descendant discovery + pin + `SIGSTOP` until **two consecutive scans** find zero unpinned live descendants and every pinned fd reports state `T` in `/proc/<pid>/stat`.
  - **Fail-closed rollback:** if any member escapes, cannot be pinned, or fails to settle, immediately resume all pinned fds (`pidfd_send_signal(fd, SIGCONT)`) and refuse pause with `pause_unsupported_reason`.
  - **Run lock limitation:** Spec 518's inherited `flock` (`pass_fds`) is liveness evidence only, **never** proof that all ranks/processes are frozen.
- **Checkpoint pause (Slice 4 only):** cooperative `writeNow` + SHA-256 `checkpoint_manifest.json` + completeness/finiteness check + `latestTime` resume only for proven solvers (`simpleFoam`, `buoyantBoussinesqSimpleFoam`). `twoPhaseEulerFoam` stays `unsupported` until restart-field continuity is proved; static `calculix`/`gmsh`/`freecad_fem` stay `unsupported`.
- Warn operators that `SIGSTOP`/`cgroup.freeze` retains full RSS and long pauses may trigger MPI/TCP timeouts on resume (classified honestly as `failed` / `paused_resume_mpi_drop`, preserving elapsed time and files).

### 6. Entitlement-aware CPU starvation evidence & low overhead (P2 #5)

- Compare measured solver deltas (`relay_diagnostics.delta` over interval `Δt`) against:
  1. **Effective CPU entitlement:** `os.sched_getaffinity` / `/proc/<pid>/status` `Cpus_allowed_list` and cgroup v2 `cpu.max` (`quota/period` when readable).
  2. **Competing demand:** `/proc/loadavg` and active jobs/processes sharing the host/cgroup.
  3. **Solver forward progress:** iteration / simulated-time advance or log/journal `size`/`mtime_ns` deltas (distinguishing deliberate waits or between-sample progress from stalls).
  4. **Thread wait state:** `R` (runnable/contention) vs `D` (I/O wait) and `wchan`.
- Every starvation assessment records `entitlement_source` (`cgroup_cpu_max` | `affinity` | `unavailable`) and `uncertainty` (`low` | `medium` | `high`). When entitlement or demand is unavailable, report `inconclusive` / high uncertainty — never assert starvation from low ticks + load avg alone.
- Observer/diagnostic sampling runs low-priority (`os.nice(10)` or dedicated bounded pass), never blocks solver stdout draining, and skips AI calls when host memory/CPU pressure is already critical.

### 7. Deterministic signals, AI pause proposal handoff (P1 #2), and Italian Slack alerts

- **Deterministic signals** (evaluated without AI, reading solver logs directly by byte offset so `case_runs.py` caps of 20,000 events / 8 MiB / 1,000 chars never hide late divergence): `solver_fatal_or_nonfinite`, `alpha_bound_violation`, `temperature_clamp_active`, `residual_divergence`, `residual_stalled`, `courant_spike`, `conservation_drift`, `dt_collapse`, `disk_pressure`, `memory_pressure`, `output_pressure`, `heartbeat_stall`, `cpu_starvation_suspected`, `ownership_anomaly`.
- **AI assessment & pause proposal handoff:**
  - Free/included capacity only: control plane checks `scripts/worker_routing.py` (`FREE_LISTS`, `below_reserve`); product calls `backend/app/modules/ai/execution.py::run_ai_task` (`ai_jobs` row, `route_class="auto"` or explicitly free/included local route). Paid AI stays disabled, budget zero, default provider mode `fake`.
  - Inputs are sanitized, structured numeric summaries (raw solver logs treated as untrusted prompt-injection surface).
  - Strictly validated JSON output: `classification`, `confidence`, `evidence_refs` (must match actual input keys/values), `reasoning_it`, `proposed_action` (`none` | `monitor` | `pause_whole_job` | `pause_checkpoint` | `reduce_host_load` | `review_settings_and_rerun`), `advisory_only: true`.
  - **Deterministic owner gate:** when `proposed_action` is `pause_whole_job` or `pause_checkpoint`, the validated proposal is delivered to the single deterministic owner, which independently verifies:
    1. Explicit policy enables AI-proposed reversible pause for this job/run (default: off / record-only).
    2. Current measured deterministic evidence still corroborates the proposal (reject stale or ungrounded proposals).
    3. Race-resistant identity, ownership, and pause support (cgroup/`pidfd` coverage or proven checkpoint) pass.
    4. State is `running` and pause-resume cooldown has elapsed (anti-thrash).
  - Records outcome (`executed` | `refused` + failing gate | `policy_off`) without ever granting the model signal, stop, cancel, kill, `controlDict`, or settings authority.
- **Italian Slack alerts:** routed through `scripts/relay_continuity_notify.py::Notifier` (`send_text`, `message_parts`, `mention_urgent`), classified in `PAGER_EVENTS` (critical/actionable/pause executed) or `QUIET_EVENTS` (digest/healthy), scrubbed of secrets, paths, private IP, and Slack markup. Contains: titolo/stato, cosa succede (AI labelled *"valutazione automatica consultiva — non annulla il calcolo"*), prove misurate (active/paused/gap time, progress, residuals/Co/`dt`/disk/mem/CPU entitlement), azione già presa, e opzioni di recupero numerate.

### 8. Failure modes & in-flight compatibility

- Additive sidecars only: legacy `relay-jobs.v1` and `run.json` records stay untouched and readable; legacy live processes are observed read-only and never interrupted.
- No SQLite migration required (sidecars live under existing job/run dirs). If any later slice adds SQLite columns, follow `docs/MIGRATIONS.md`.
- Failed/corrupt beat, PID mismatch, unfreezable `D`-state child, full disk, AI outage/malformed JSON/injection, and Slack rate limit all fail closed without destroying live compute.
- No new caps (`AGENTS.md` first rule); existing `SLACK_MESSAGE_LIMIT = 40_000` remains justified by Slack's API limit via `message_parts`.

## Incremental slices (P2 #6)

1. **Slice 1 — Non-destructive deadlines, orphan preservation & minimal timing (independent of 518):** remove work-destroying deadlines in `registry.py`, `relay_jobs.py`, and initial CFD callers (keeping resource limits & user cancel); stop `_settle_dead_wrapper` from killing survivors; add minimal `.timing.json` sidecar; verify `e2e/euler_iate_validation.py` `ResumeSource` digest honesty.
2. **Slice 2 — Race-resistant whole-job pause/resume:** implement and prove cgroup v2 `cgroup.freeze` primary + `PR_SET_CHILD_SUBREAPER`/`pidfd` fallback with two-pass coverage and rollback on real multi-process/MPI-like trees.
3. **Slice 3 — Signals, AI pause proposal gate & Italian alerts:** add uncapped log-tail deterministic signals (including entitlement-aware CPU starvation), validated AI pause proposal handoff to the deterministic owner (default policy off), and sanitized `Notifier` alerts. Zero mandatory edits to `scripts/relay_observe.py` or `scripts/commitments.py`.
4. **Slice 4 — Proven checkpoint pause/resume:** cooperative `writeNow` + SHA-256 manifest + `latestTime` resume for `simpleFoam` / `buoyantBoussinesqSimpleFoam` first; `twoPhaseEulerFoam` only after restart-field continuity proof; static FEM/mesh remain `unsupported`.
5. **Slice 5 — Remaining workers & harnesses:** align `agy_worker.py`, `copilot_worker.py`, `local_worker.py`, `opencode_worker.py`, `freecad_fem` `_usage` preservation, `e2e/euler_deen_validation.py`, `e2e/generic_cfd_single_pipe_validation.py`, and UI controls.

## Files likely touched (by slice)

- Slice 1: `scripts/relay_jobs.py`, `backend/app/modules/bluecad/registry.py`, `backend/app/modules/bluecad/cfd_pipe/case_runs.py`, `solver_execution.py`, `generic_flow_execution.py`, `euler_euler_execution.py`, `e2e/euler_iate_validation.py` (when merged from `origin/impl/507-iate-bubble-size`).
- Slice 2: `scripts/relay_jobs.py`, `backend/app/modules/bluecad/registry.py`.
- Slice 3: `scripts/relay_diagnostics.py`, `scripts/relay_continuity_notify.py`, `backend/app/modules/bluecad/cfd_pipe/` (watch/signal helper), `backend/app/modules/ai/execution.py` caller.
- Slice 4: `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`, `euler_euler_execution.py`.
- Slice 5: `scripts/agy_worker.py`, `copilot_worker.py`, `local_worker.py`, `opencode_worker.py`, `backend/app/modules/bluecad/freecad_fem/`, `e2e/euler_deen_validation.py`, `e2e/generic_cfd_single_pipe_validation.py`.

## Acceptance criteria

1. **No work-destroying deadlines:** `relay_jobs.py`, `registry.py`, and Slice 1 CFD callers report elapsed time and emit warnings/optional reversible pause instead of killing on expiry; `memory_bytes`, `disk_bytes`/`RLIMIT_FSIZE`, `output_bytes`, explicit user cancel, and short request/observation timeouts stay enforced.
2. **Orphans preserved:** killing a wrapper leaves its verified child tree alive, marked `orphaned`, reserving its slot, with `active_elapsed_s` frozen at last beat and `unobserved_gap_s` recorded; only explicit user cancel terminates it.
3. **Race-resistant pause/resume:** cgroup v2 `cgroup.freeze` or `PR_SET_CHILD_SUBREAPER` + `pidfd_open`/`pidfd_send_signal` freezes the full child tree (excluding wrapper/backend), rolls back and refuses pause if coverage fails, never relies on `flock` as freeze proof, and never signals bare numeric PIDs.
4. **Policy-gated AI pause handoff:** validated AI `pause_whole_job`/`pause_checkpoint` proposals reach the single deterministic owner, which independently checks policy, fresh evidence, identity/ownership, pause support, and cooldown before acting and recording the decision; zero cancel/kill/stop/settings authority exists for any model.
5. **Entitlement-aware CPU starvation:** starvation evaluation compares solver progress and CPU ticks against effective affinity/cgroup quota, competing demand, and `state`/`wchan`, emitting `entitlement_source` and `uncertainty`; observer/AI skips under critical pressure and never blocks solver log draining.
6. **IATE digest/resume compatibility:** `e2e/euler_iate_validation.py` (`origin/impl/507-iate-bubble-size`) does not terminate runs on default expiry, keeps `ResumeSource` fail-closed on `(candidate_digest, mesh_setup_digest, setup_digest)` and `_generation_fingerprint()` mismatches, and passes reuse/refusal tests.
7. **Italian Slack alerts & no new caps:** sanitized alerts via `Notifier` respect Spec 490 `PAGER_EVENTS`/`QUIET_EVENTS`, split cleanly past 40,000 chars, include active/paused/gap times, and catch late divergence past 20,000 events / 8 MiB via direct solver-log tailing.
8. **Independent Slice 1 & no reserved-script mandate:** Slice 1 delivers standalone value with zero dependency on unmerged Spec 518 and zero mandatory edits to `scripts/relay_observe.py` or `scripts/commitments.py`.

## Required tests

- **Offline unit/integration (fake tools, providers, Slack, isolated roots):**
  - Deadlines removed while `memory_bytes`/`disk_bytes`/`output_bytes`/user-cancel stay enforced (`relay_jobs.py`, `registry.py`, CFD callers).
  - Wrapper death leaves harmless child tree alive (`orphaned`), slot reserved, `active_elapsed_s` frozen, `unobserved_gap_s` accurate; explicit cancel kills cleanly.
  - Real harmless process tree with `setsid` / forking child: cgroup v2 freeze (where delegated) and `pidfd` fallback freeze all members without freezing wrapper, roll back on injected escape/unpinnable child, refuse PID-reuse fixture.
  - AI pause proposal handoff: policy-off records only; policy-on + corroborated evidence + verified tree executes reversible pause; stale proposal, fabricated `evidence_refs`, prompt injection, malformed JSON, or paid-only pool are rejected safely with zero cancellation. Static check proves AI module imports no kill/cancel/stop helpers.
  - CPU starvation fixtures (affinity-limited, cgroup-quota-limited, I/O wait `D`, between-sample progress, missing entitlement → `uncertainty: high`).
  - `e2e/euler_iate_validation.py` `ResumeSource` fixtures: unchanged digests + fingerprint reuse cleanly; changed `wall_seconds`, `setup_digest`, or `_generation_fingerprint()` refuse honestly.
  - Deterministic signals past 20,000 events / 8 MiB via log tailing; Italian Slack payload sanitization, dedupe, `PAGER_EVENTS`/`QUIET_EVENTS`, and multi-part split.
  - Legacy `relay-jobs.v1` / `run.json` without `.timing.json` render `legacy_wall_clock_estimate` without crashing or interrupting live processes.
- **Real-environment proof (isolated roots, never port 8000):**
  - Real `relay_jobs.py` job surviving simulated wrapper death, paused/resumed safely, then explicitly cancelled.
  - Real OpenFOAM v2412 steady `simpleFoam` whole-job pause/resume (and checkpoint pause/resume in Slice 4) plus contention vs divergence signal capture.
  - Captured sanitized Italian Slack alert preview (mocked egress unless explicitly approved).

## Definition of done

Each slice meets its acceptance criteria with offline tests, lint, `test_no_new_caps.py`, `check_code_facts.py`, CI green on exact head, severe review plus second-session High-risk diff review, and isolated real-process/solver proof before merging. `docs/specs/STATUS.md` updated only at merge time; Spec 518 recovery clause reconciled before 518 merges.
