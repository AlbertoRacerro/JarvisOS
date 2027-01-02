# End-to-end browser walks

Seed of the end-to-end suite. Each script drives the real built frontend in Chromium (Playwright)
against a private backend running on a temporary copy of a data root, and writes screenshots plus a
JSON evidence file to the evidence directory you pass in.

**Intended use**

- Nightly e2e: run every walk against the example project and compare with the previous night.
- Required walk before human review for any pull request that changes the UI: run the walks that touch
  the changed surfaces and attach the evidence directory (screenshots included) to the PR.

**Status: seed, to develop.** The walks were written one spec at a time and are not wired to CI yet.
Known gaps: a shared runner/launcher, a single evidence format, an app path map generated from the walks
(so that Bubu can learn the app's paths), and pass/fail reporting. The walks that start from a populated
data root (`<source-data-root>`) need an example project; the example content is provided by the
optional pack, not by this repository.

| Walk | What it covers | Run |
|---|---|---|
| `backup_status_walk.mjs` | Spec 379 Settings > System backup lines for never/ok/failed/stale status files, and the AI tab's search-guard panel (fresh temporary data root; no backup or provider calls) | `node e2e/backup_status_walk.mjs <evidence-dir>` |
| `named_roles_walk.mjs` | Spec 260 named role chooser, unavailable models, Sheldon mode and Settings routes (fresh temporary data root; no provider calls) | `node e2e/named_roles_walk.mjs <evidence-dir>` |
| `design_discovery_walk.mjs` | A fresh profile reaches every Design capability through visible controls only (role + accessible name) | `node e2e/design_discovery_walk.mjs <evidence-dir> <source-data-root>` |
| `design_visual_walk.mjs` | Visual proof: Workshop, code and math rendering, CFD field inspection, charts, status language, Light/Dark at two viewports | `node e2e/design_visual_walk.mjs <evidence-dir> <source-data-root>` |
| `cfd_pipe_walk.mjs` | Smooth-tube CFD path with a real OpenFOAM toolchain (`cfd_operator_registry.py` builds the operator registry) | `node e2e/cfd_pipe_walk.mjs [evidence-dir]` |
| `cfd_field_3d_walk.mjs` | Clean-profile 3D field, computed and mirrored probes on a retained finished run | `node e2e/cfd_field_3d_walk.mjs <evidence-dir> <source-data-root>` |
| `grounding_walk.mjs` | Bubu grounding: pointer targets resolved against the real Design screens (uses `frontend/src/app/designTargets.ts`) | `node e2e/grounding_walk.mjs <evidence-dir> <source-data-root>` |
| `owner_predicate_walk.mjs` | Measures the Process owner surface after operator actions (uses `frontend/src/app/ownerPredicates.ts`) | `node e2e/owner_predicate_walk.mjs <evidence-dir> <source-data-root>` |
| `requirement_edit_walk.mjs` | Edit, approve and reconcile a requirement from a fresh temporary data root | `node e2e/requirement_edit_walk.mjs <evidence-dir>` |
| `literature_datum_walk.mjs` | Literature: check datums against markdown lines and generated PDF pages, including matching and wrong locations, and, when `JARVISOS_DOCLING_PYTHON`, `JARVISOS_DOCLING_ARTIFACTS` and `JARVISOS_WALK_TABLE_PDF` are set, local table extraction and cell selection (fresh temporary data root) | `node e2e/literature_datum_walk.mjs <evidence-dir>` |
| `freshness_invalidation_walk.mjs` | Replacement freshness detail and read-only inspection (fresh temporary data root) | `node e2e/freshness_invalidation_walk.mjs <evidence-dir>` |
| `sensitivity_review_walk.mjs` | Selected source sensitivity: current, stale and no label, with read-only inspection (fresh temporary data root) | `node e2e/sensitivity_review_walk.mjs <evidence-dir>` |
| `design_feature_inspector_walk.mjs` | Spec 235 feature inspector: add a tube, rebuild, 3D preview, change length, revision lineage, client refusal, undo (fresh temporary data root) | `node e2e/design_feature_inspector_walk.mjs <evidence-dir>` |
| `bubu_guided_tour_walk.mjs` | Spec 242 Bubu guided tour: Next through every stop (route, pointed target or "Not available here"), Back, Exit, Escape, and no POST/PUT/DELETE during the tour (fresh temporary data root, or a copy with the C1 case study) | `node e2e/bubu_guided_tour_walk.mjs <evidence-dir> [<source-data-root>]` |
| `llama_runtime_panel_walk.mjs` | Coding → Runtime local model status, confirmed stop and failure using intercepted controls (fresh temporary data root) | `node e2e/llama_runtime_panel_walk.mjs <evidence-dir>` |
| `coding_supervisor_walk.mjs` | Spec 419 Coding → Runtime supervisor controls (Italian UI, network-wait label, RESTART without STOP, confirmed Stop, coherent resume) and open maintainer question answers | `node e2e/coding_supervisor_walk.mjs <evidence-dir>` |
| `coding_closed_specs_walk.mjs` | Spec 456 Coding → Runtime visible titles and Merged state for two 2026-12-07 impl merges, plus an older Closed spec through the coordinator plan (fresh temporary data root and control-root plan) | `node e2e/coding_closed_specs_walk.mjs <evidence-dir>` |
| `provider_quota_walk.mjs` | Coding → Runtime provider usage columns, quota rings, Claude windows, and failed-refresh retention | `node e2e/provider_quota_walk.mjs <evidence-dir>` |
| `sim_results_requirement_verification_walk.mjs` | Spec 253 simulation result ingestion, red-dot exceptions, single batch notification, resolution (correct + confirm), requirement verdicts and unvalidated markers | `node e2e/sim_results_requirement_verification_walk.mjs <evidence-dir>` |
| `cad_verdict_lights_walk.mjs` | Spec 301 CAD verdict lights: solid, mesh and static FEM evidence with shared verdict lights, Italian labels and check table (fresh temporary data root) | `node e2e/cad_verdict_lights_walk.mjs <evidence-dir>` |
| `freecad_bridge_walk.mjs` | Spec 326 FreeCAD document listing, typed numeric preview/apply and rolled-back failure against a fake peer | `node e2e/freecad_bridge_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `readiness_process_compare_walk.mjs` | Spec 320 Prontezza: a converged Process-editor run turns Calcolo and Confronto green, the comparison names the flowsheet, and a verdict is recorded on it (fresh temporary data root, temporary pack copy) | `node e2e/readiness_process_compare_walk.mjs <evidence-dir>` |
| `process_dynamic_physics_walk.mjs` | Spec 325 Dynamic physics UI: thermal, carbonate/pH and optics/fouling controls save and persist on a photobioreactor draft (fresh temporary data root) | `node e2e/process_dynamic_physics_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `case_walk.mjs` | Spec 328 CASE-WALK-1: one readiness case from seven red cells to seven green through visible controls only (workspace, source with paper file, located datum, accept, parameter, card run, verdict, decision, retrieval check). After the backend starts the script only GETs the board; it never writes through the API. A step with no visible control fails the walk and `summary.json` names the step and control. Evidence: `board.jsonl`, one screenshot per step, `summary.json` | `node e2e/case_walk.mjs <evidence-dir> [--pack <pack-dir>] [--case <case-id>] [--data-root-copy <dir>]` |
| `process_latency_walk.mjs` | Spec 481 PROCESS-LATENCY-1: click → response (`Server-Timing`) → next paint for native DWSIM case create, native edit and a draft steady run, 3 repeats each, on the real DWSIM MCP (`JARVISOS_DWSIM_MCP_PATH`, `JARVISOS_DWSIM_MCP_SHA256`; exits non-zero when unset). Evidence: `latency.json`, `latency.md`, screenshots, `backend.log` | `node e2e/process_latency_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `process_profiles_walk.mjs` | Spec 454 PROCESS-PROFILES-SERVER-1: two steady draft runs on the real DWSIM MCP (`JARVISOS_DWSIM_MCP_PATH`, `JARVISOS_DWSIM_MCP_SHA256`; exits non-zero when unset) with one input changed between them; on each run's results the "Profili lungo il flowsheet" section arrives with the results (no `/runs/*/profiles` request), shows per-basis gas worst points or the backend reason, shows a visible reason for every missing value, and matches that run's `/results` JSON. Evidence: `walk.json` (pass/fail per check), screenshots, `backend.log` | `node e2e/process_profiles_walk.mjs <evidence-dir>` |
| `process_limiting_scan_walk.mjs` | Spec 473 PROCESS-LIMITING-SCAN-1: create a Process draft and a photobioreactor through visible controls, set the screening-hydraulics parameters, open "Vincoli", enter draft-wide scan settings and Save; the binding check is first with "vincolante" and its margin, the oxygen check without a pinned Biology card shows "manca: model_card" and is never shown as passed, the numbers match `GET .../drafts/{id}/limiting-scan`, and Clear returns every check to missing (fresh temporary data root; no DWSIM needed). Evidence: `walk.json` (pass/fail per check), screenshots, `backend.log` | `node e2e/process_limiting_scan_walk.mjs <evidence-dir>` |
| `environment_weather_fetch_walk.mjs` | Spec 482 WEATHER-FETCH-1: from `/`, open Design → Process → Environment through visible controls, save a generic public site, perform a live NASA POWER hourly weather fetch, and verify the immutable profile and its provenance (source, rounded grid cell, downloaded timestamp, raw response SHA-256) with zero page or HTTP 5xx errors. Evidence: `evidence.json`, screenshots, `backend.log` | `node e2e/environment_weather_fetch_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `evidence_linked_lessons_walk.mjs` | Spec 489 EVIDENCE-LINKED-LESSONS-1: from `/`, Attività → Rapporti shows each run's cause class (Risultato, Errore di calcolo) and the detail its reason; Memory → Review shows the run an assumption came from, refuses to promote one from a run without a result with the reason shown, and promotes one from a run with a result (fresh temporary data root; seeded runs and proposals). Evidence: `summary.json`, screenshots, `backend.log` | `node e2e/evidence_linked_lessons_walk.mjs <evidence-dir>` |
| `quantity_limits_walk.mjs` | Spec 471 QUANTITY-LIMITS-1: navigate from `/` via visible controls to Process editor & Biology model library, edit a Biology parameter-set limit and re-pin the model card, set a Process unit limit on a Photobioreactor, generate an Environment profile, run a Dynamic simulation, and verify `within`, `exceeded`, and red `Limite non inserito: tolleranza non verificata` on run results with zero page errors and zero HTTP 5xx | `node e2e/quantity_limits_walk.mjs <evidence-dir>` |
| `freecad_static_fem_walk.mjs` | Spec 503 PR 2 "Analisi statica (FreeCAD)" in Design → Motion/Mechanics on a fresh temporary data root with NO FreeCAD runtime: section reached from `/`, FreeCAD-unavailable status, every editable setting with its source, a chat proposal whose confirm is disabled (reason shown for an unsaved edit), saving a setting turns its source to utente, run refused (409) with no run record. Does not prove inspection, solver runs or results (needs Linux FreeCAD, Gmsh, CalculiX). Seeds one fake part, a setup and a proposal. Evidence: `summary.json`, screenshots, `backend.log` | `JARVISOS_PROOF_PORT=<port> node e2e/freecad_static_fem_walk.mjs <evidence-dir>` |
| `506_single_body_cfd_walk.mjs` | Spec 506 criterion 5 (fresh temporary data root; real OpenFOAM v2412): from `/`, a one-cylinder draft body (D 10 mm, L 300 mm; the agent's sketch is seeded, every later step is a visible control) is saved, attached in Design, and shown in CFD → Mesh as "No internal body" with only inlet, outlet and enclosure wall; mesh run; Physics solid-wall controls not applicable; laminar flow run with `solid_*` observables "not applicable: no internal body"; change a setting and rerun. Evidence: `summary.json` (steps), screenshots, `backend.log` | `JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/506_single_body_cfd_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `505_cfd_process_link_walk.mjs` | Spec 505 criterion 12 (fresh temporary data root; real OpenFOAM v2412 mesh and two `simpleFoam` runs; only the agent's one-cylinder sketch is seeded): from `/`, Process → Valve pressure drop → "Collega a risultato CFD" → unvalidated value with run, settings and sources, unmodelled effects, gates and log → link to CFD → Physics → change the inlet velocity → the parameter is "non aggiornato" and Run is blocked → rerun → newer-run notice → rebind → the Design Parameters node names the source → after following the link, a version chosen in the selector stays active. DWSIM is not run. Evidence: `summary.json` (steps, each marked real, seeded or none), screenshots, `backend.log` | `JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/505_cfd_process_link_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `504_light_history_walk.mjs` | Spec 504 Slice 2 Light History Design UI (fresh temporary data root; real OpenFOAM v2412 mesh and laminar `simpleFoam` run; nothing seeded): from `/`, create workspace, component and cylinder filled body, mesh and run `simpleFoam`, configure/save Light History (track seeds, `nSubCycle`, `Reset`, window patch, beam, absorption, dark threshold), run Light History, inspect distribution/dose/dark-spell results and log, then trigger a threshold-only rerun without re-running OpenFOAM. Evidence: `summary.json`, screenshots, `backend.log` | `JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/504_light_history_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `design_filled_body_walk.mjs` | Spec 508 criterion 9 (fresh temporary data root; real OpenFOAM v2412; nothing seeded): from `/`, a new component gets "Add filled body" (cylinder D 10 mm, L 300 mm), rebuilt with the viewer and the "You" badge, length changed, direction (1, 0, 1), Undo, then the CFD half of the 506 walk (shared `single_body_cfd_common.mjs`); last, unapplied edits on a second component keep their own history when other geometry is attached. Evidence: `summary.json` (steps), screenshots, `backend.log` | `JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/design_filled_body_walk.mjs <evidence-dir> [<data-root-copy>]` |
| `generic_cfd_single_pipe_validation.py` | Spec 506 criterion 1: empty cylinder pipe (D = 10 mm, L = 30 D) mapped with no internal body, three meshes, laminar `simpleFoam` at Re 100 against Hagen–Poiseuille (section dp and wall shear, Roache GCI, predeclared bands; real OpenFOAM v2412, exits 0/1/2 for met/not met/error). Evidence: `summary.json`, per-mesh logs | `PYTHONPATH=backend backend/.venv/bin/python e2e/generic_cfd_single_pipe_validation.py <evidence-dir> --registry <operator registry yaml>` |
| `525_supervisor_wake_proof.py` | Spec 525 isolated real-owner supervisor wake proof: verified `local-chat` wake in < 5 s with `new_directives_block` delivery and `delivered_directive_ids`, unverified directive ignored over 4 s real clock, `running`/`held` never interrupted, `maintainer_stop` never auto-resumed (fresh temporary data/control/continuity roots; no live `~/jarvis-control` or port 8000). Evidence: `wake_proof.json` | `backend/.venv/bin/python e2e/525_supervisor_wake_proof.py --evidence-dir <evidence-dir>` |
| `525_local_directive_intake_walk.mjs` | Spec 525 clean-profile Chromium walk from `/` with visible controls only: composer pairing via `Seleziona file` (`200 /ai/composer-session`, `Sessione verificata`), `X-Jarvis-Composer-Token` attachment + SQLite `direct_human_composer` SHA-256 provenance, full non-authorizing directive receipt (verbatim vs advisory split, conflicts, supervisor/wake state, `Annulla`), safe undo + 409 conflict alert preserving later edits, and `Coding → Runtime → Richieste e regole` observed progress matching `events.jsonl` (zero proof-less `done`). Evidence: `evidence.json`, screenshots, `backend.log` | `node e2e/525_local_directive_intake_walk.mjs <evidence-dir>` |

**Private vault (spec 377).** Walks and agent-eval runs use fresh roots or copies of non-vault roots only. When `JARVISOS_VAULT_PATH` is set, every walk that reads a source data root first runs `scripts/vault_guard.py check` and stops if the root is inside or contains the vault.

**`case_walk.mjs` walk input.** Defaults: the fake pack (`backend/tests/fixtures/packs/zephyr`), case `generic-literature-1`,
a fresh empty temporary data root; `--data-root-copy` runs on a temporary copy and never touches the original. The case
comes from `<pack>/readiness_cases.toml`; what it does not say comes from `<pack>/case_walks/<case-id>.toml`
(read by the walk only, never by the product):

```toml
paper_file = "paper.md"            # text file in case_walks/ attached to the literature source
[[facts]]                          # one per case fact
quantity = "density"               # case fact name
reported = "density is 997 kg/m^3" # text typed as the reported value
value = 997.0
unit = "kg/m^3"
line_from = 2                      # location in the paper file
line_to = 2
input = "material_density"         # case input this fact binds to
[run]                              # Runs card whose output named like compare.quantity is compared
card_title = "..."
fields = { Temperatura = 298.15 }  # field label -> value
options = { Fluido = "Water" }     # option label -> choice
[verdict]
rationale = "..."
[decision]
title = "..."
text = "..."
rationale = "..."
[answer]                           # retrieval check over a folder holding the paper text
question = "..."
expected = "..."
```

Prerequisites: `(cd frontend && VITE_API_BASE_URL= npm run build)`, a backend virtualenv
(`JARVISOS_PROOF_PYTHON`, default `backend/.venv/bin/python`), and Playwright
(`npm i playwright`, or point `PLAYWRIGHT_MODULE` at an existing install). Every walk accepts `--help`.
Ports are configurable (`JARVISOS_PROOF_PORT`); each walk refuses to start if its port is in use.
