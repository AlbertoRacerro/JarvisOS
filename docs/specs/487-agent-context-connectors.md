# 487 — Context connectors for coordinator and worker turns, measured before adoption

Status: in_review
Depends on: none

Per il maintainer: misurare se strumenti di contesto aggiuntivi fanno risparmiare lavoro agli assistenti senza peggiorarne la qualità.

## Goal

Each coordinator or worker turn records which optional context connectors it ran with. One report compares turns
with and without a connector on measures that can be attributed to the same task: coordinator tokens per turn, quota
per accepted task, rework and failed reviews. Three externally installed MCP servers can then be tried one at a time,
each behind its own off switch, and adopted only if the report shows a saving without a quality loss.

## Why

Item 2a of the maintainer's 2026-12-14 queue change (`L20261214071923-156a`), kept by the 2026-12-15 addendum
(`L20261214232337-98c7`): save subscription quota on the supervisor side before Jarvis-side memory work (2b). The
directive asks for measurement on real turns and says the savings claimed by the projects' READMEs are claims, not
results; without a per-turn record of what was active, no comparison is possible.

## Removes or replaces

Nothing is replaced: the connectors are separate programs. The existing launch and outcome records are extended only
where necessary to attribute a turn to the configuration it actually received.

## Code facts checked at `ab7c688d`

- `scripts/relay_continuity_supervisor.py::Supervisor._settle` writes one `settle` journal event per turn with
  `agent`, `outcome`, `usage` and `coordinator_tokens` (the turn's `total_tokens` when the agent reports it).
- `scripts/relay_continuity_probes.py::turn_context_tokens` reads the context size of a finished Claude turn.
- `scripts/relay_continuity_adapters.py::RelayAdapter.start` launches every coordinator turn through the external
  `agent-relay` binary; no MCP server is configured by this repository today (checked with `git grep -i mcp scripts/`:
  only turn-log parsing in `scripts/relay_continuity_turns.py` mentions MCP).
- `scripts/worker_routing.py::candidate_measured_cost` already computes a median quota per accepted task from worker
  outcome records; it is the measure reused for workers.
- Installed `agent-relay` 0.7.7 forwards no MCP configuration: the installed package's `_build_agent_command` (module `agent_relay.converse`, outside this repository) runs
  `claude -p … --output-format stream-json --verbose` plus model and hook flags, and `codex … exec --json …`; `relay
  run` has no flag for extra CLI arguments (checked on the installed package, 2026-12-15).
- Mission turns already reach Claude through an in-repo shim: `scripts/relay_continuity_roadmap.py` puts
  `scripts/relay_mission_bin/` first on the relay `PATH` and passes the real binary in `RELAY_CLAUDE_REAL_BIN`;
  `scripts/relay_mission_bin/claude` rewrites the arguments and `execv`s the real CLI. Codex has no shim yet. Both CLIs
  take per-run MCP servers: `claude --mcp-config <file>` and `codex -c mcp_servers.<name>.command=…` (checked with
  `--help` on the installed CLIs).
- Mission turns run inside the JarvisOS sandbox with their own `CLAUDE_CONFIG_DIR`
  (`scripts/relay_continuity_roadmap.py::sandbox_provider_env`), so a connector must be installed where the sandbox can run it;
  a host-only install counts as `missing`.

## Capability map entries touched

none

## Scope

In scope:
1. **Switches.** One environment switch per connector (`JARVISOS_CONNECTOR_CONTEXT_MODE`,
   `JARVISOS_CONNECTOR_CODEBASE_MEMORY`, `JARVISOS_CONNECTOR_HEADROOM`), default off. When a switch is on and its
   program is found inside the sandbox, the mission shim adds that MCP server to the CLI call: `scripts/relay_mission_bin/claude`
   appends `--mcp-config <generated file>`, and a new `scripts/relay_mission_bin/codex` shim (same guards, real binary in
   `RELAY_CODEX_REAL_BIN`) inserts `-c mcp_servers.<name>.…` before `exec`. When the program is missing, the turn runs
   without it and the record says `missing`. The launcher must determine the effective selection before starting the
   turn and persist that exact selection in its pending record; the shim must consume the same selection, never make an
   unreported independent choice. Concretely: the mission owner (`command_serve`, which already runs inside the sandbox)
   reads the switches once at start, resolves each switched-on connector's command with `shutil.which`, and passes the
   resolved list to the shims through one variable, `JARVISOS_CONNECTORS_ACTIVE` (absent when empty); the shims add
   exactly that list and check nothing themselves. Changing a switch therefore takes an owner restart, which is
   acceptable because each trial runs for many turns. A connector that offers no stdio MCP server mode is out of this
   spec: the trial records it as `unsupported` and skips it. No change to `agent-relay` itself.
2. **Record.** Persist connector selection with the launch intent, then copy it into the `settle` event as the sorted
   list of connectors actually configured for that turn (empty list when none). Record unavailable or failed connectors
   separately, with the reason; never count them as active. Worker outcome records gain the same fields only when their
   launch path actually configures the connectors. Worker launch paths outside the mission shim need their own
   attribution; an unsupported worker is reported as such and excluded from connector comparisons. A resumed turn
   inherits its original selection.
3. **Report.** `python3 scripts/connector_report.py [--since DATE]` groups settled turns and worker records by agent and
   connector set and prints, per group: turns, median and mean coordinator tokens per turn, quota per accepted task,
   task-level rework and failed-review share when a stable task or PR key exists. Report the sample count and missing
   observations for each measure; do not convert missing usage or an unjoinable review to zero. A group with fewer than
   10 comparable tasks is printed as `insufficient`, never as a saving.
   *Implementation note (2026-12-20, answering the full-diff review):* the journal joins turns to a stable
   (mission, task) key, so task-level rework is the share of a group's tasks that needed more than one settled turn.
   It holds no per-task quota reading or review outcome, so quota per accepted task and failed-review share are
   printed as not observable and compared by task in the ledger. Workers started inside a turn run without
   connectors (the shims give them only to the relay's own call), so they carry no connector field and are excluded.
4. **Trial order.** codebase-memory-mcp (MIT), then headroom (Apache-2.0), then context-mode (Elastic License 2.0, only
   if its licence permits this internal use; the check and its result are written in the PR). One connector on at a
   time, for at least 10 coordinator turns each, against the same period's turns with all off.
5. **Adoption.** A connector stays on only if comparable work shows lower median tokens per turn or quota per accepted
   task and no higher rework or failed-review share. If attribution or sample size is insufficient, the result stays
   inconclusive. The decision and its numbers go in a ledger note, not in the repository.

Out of scope (binding non-goals):
- No connector code, binary or configuration copied into this repository; installation is by the connector's own
  installer, in a location the sandbox can run (a host-only install is `missing`).
- No change to Jarvis runtime (item 2b), worker routing order, cooldowns or the turn prompt.
- No connector on by default in code; no saving claimed from a README or another assistant.

## Files likely touched

- `scripts/relay_mission_bin/claude`, `scripts/relay_mission_bin/codex` (new)
- `scripts/relay_continuity_roadmap.py` (`RELAY_CODEX_REAL_BIN`)
- `scripts/relay_continuity_adapters.py`
- `scripts/relay_continuity_supervisor.py`
- `scripts/worker_routing.py` (worker outcome record field only)
- `scripts/connector_report.py` (new)
- `backend/tests/test_agent_context_connectors_487.py` (new)
- `docs/implementation/relay-continuity-runbook.md` (one paragraph: switches and report)

## Design constraints

- Off is the default and the safe state; a missing or failing connector never fails a turn.
- MCP tool calls stay counted as external effects as today (`scripts/relay_continuity_turns.py`).
- Risk High (supervisor/relay code): review by another model family than the author's, and the record proven on a real
  owner turn after merge.

## Acceptance criteria

1. With every switch off, launch arguments and the turn prompt are byte-identical to today (the new Codex shim is a
   pure pass-through), and `settle` records
   `connectors: []`.
2. With one switch on and its program present, the launch carries that server and `settle` records it; with the program
   absent, the turn launches without it and records `missing` separately from the active connector list.
3. The report on a fixture journal prints the documented columns, marks groups under 10 comparable tasks `insufficient`, and
   never divides by zero.
4. After merge, one real owner turn shows `connectors` in its `settle` event.

## Required tests

- Offline tests with a fake relay binary: switch off/on/missing for each connector, `settle` field, worker record
  field, report on a fixture journal including an empty and an insufficient group.

## Definition of done

Test gate green, acceptance criteria met, STATUS row updated, real-turn record checked after merge.
