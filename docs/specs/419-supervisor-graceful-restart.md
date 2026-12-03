# 419 — Supervisor graceful restart that restarts

Status: in_review
Depends on: none

## Goal

The Coding → Runtime "Graceful restart" button restarts the mission owner. The owner exits at the same safe points
as a stop, then comes back by itself, and no `STOP` marker is left behind. A separate "Stop" control with a confirmation
keeps the current stop behaviour. The panel tells waiting, held, paused and stopped apart in plain Italian and says what
happens next. A stop or hold that lasts more than 30 minutes becomes a Slack incident that says why and what to press.

## Why

Directive L20261203071716-4576. The button today only writes `continuity/STOP`. The owner exits with code 0, so the
`Restart=on-failure` unit never restarts it. The marker then survives a Windows Update reboot, and the owner refuses to
start (`serve --clear-stop` message). One press from the maintainer stopped development all night. A network wait also
looked like a stop in the panel, and that is why he pressed the button in the first place.

## Code facts checked at `6ff29e6f`

- `backend/app/modules/coding/relay_monitor.py::control_supervisor` handles `graceful_restart` by writing
  `Store.stop_path` (`continuity/STOP`) and journalling `owner_stop_requested`. No restart marker exists.
- `scripts/relay_continuity_roadmap.py::command_serve` returns 0 without serving when `STOP` exists and
  `--clear-stop` is absent. Its loop exits at `STOP` (between steps and during the idle sleep) and returns 0.
- `scripts/host_ops.py` writes the owner unit with `Restart=on-failure`, `RestartPreventExitStatus=2 3` and
  `RestartSec=120`. Exit code 0 is never restarted. Any other nonzero code except 2 and 3 is restarted.
- `scripts/relay_continuity_supervisor.py::Supervisor.stop_requested` is `signalled or stop_path.exists()`. It is the
  safe-point check used inside a mission.
- `scripts/relay_continuity_missions.py::mission_store` points every mission store's `stop_path` at the one
  `continuity/STOP`.
- `scripts/relay_observe.py::snapshot` reports `stop` as the existence of `STOP` and maps it to state `stopped` with
  reason `maintainer_stop`. A mission in phase `waiting` gets reason `None`, even when the supervisor state has
  `network_outage` or active `cooldowns`.
- `scripts/relay_observe.py::incidents` produces the Italian incident texts that `scripts/relay_continuity.py::command_watch`
  sends to Slack. `held` is reported at once. There is no incident for a maintainer stop, and `waiting` is reported only
  after `WAIT_ALERT_AFTER` (6 h).
- `frontend/src/components/coding/RelayMonitorPanel.tsx::RelayMonitorView` shows English `STATE_LABELS` and the
  "Graceful restart" button. `frontend/tests/coding-relay-monitor.mjs` asserts its strings.

## Scope

In scope:
1. **Restart marker.** `graceful_restart` writes `continuity/RESTART` (ISO time), not `STOP`, and journals
   `owner_restart_requested`. A new `stop` action writes `STOP` exactly as `graceful_restart` does today. It is
   journalled `owner_stop_requested` and is refused unless the request carries `confirm: true`.
2. **Owner honours it.** `Supervisor.stop_requested` is also true when `RESTART` exists, so a running mission stops at
   the same safe points as for `STOP`. The `command_serve` loop also breaks on `RESTART`. When it leaves the loop because
   of `RESTART` and `STOP` is absent, it journals `owner_restart_exiting` and returns a dedicated exit code
   `EXIT_RESTART = 75`, which the existing unit restarts after `RestartSec`. `STOP` always wins over `RESTART`.
3. **Consume on start.** At start, `command_serve` deletes `RESTART` and journals `owner_restarted` after it takes the
   serve lock. A leftover `RESTART` never blocks a start, so a reboot between the exit and the restart is harmless.
4. **Panel.** Labels in Italian: in corso, in coda, in attesa della rete, in attesa della quota, in attesa di lavori
   lunghi, in attesa (generic), fermo per una verifica (held), in pausa, fermato da te, riavvio richiesto, sconosciuto.
   Each state has one line on what happens next (for example "riprende da solo quando torna la rete"). The snapshot
   gains `wait_kind` `network` (supervisor state `network_outage`) or `quota` (an active cooldown), as it already does
   for `jobs`. It also gains `restart: bool` and `stop_since`, read from the `STOP` file timestamp. Buttons:
   "Riavvia supervisore" (graceful restart, disabled while `restart` is pending) and "Ferma supervisore", which opens
   a confirmation before sending `stop`.
5. **Slack.** `incidents` adds a stopped-by-maintainer incident once `STOP` is older than 30 minutes, measured from
   `stop_since`. It says, in Italian, why the supervisor is stopped and which button to press. The held incident is
   already raised at once, so it stays as it is. Its text gains the next step. `owner_down` keeps its current
   behaviour.

Out of scope (binding non-goals):
- Directive point 5 (a turn that fails before starting because of an invalid agent model name should fail over, and the
  `agy` model names need fixing). It needs the real `agy` error output and the installed model list. That is the next
  slice, as a separate spec.
- Changing the systemd unit text, `RestartSec`, `RestartPreventExitStatus`, Windows launchers or Windows Update
  settings.
- Changing the `resume` action, roadmap pause semantics, or the effects rules for a turn cut by a reboot.

## Files likely touched

- `backend/app/modules/coding/relay_monitor.py`, `backend/app/modules/coding/runtime_routes.py`
- `scripts/relay_continuity_state.py`, `scripts/relay_continuity_supervisor.py`, `scripts/relay_continuity_roadmap.py`,
  `scripts/relay_continuity_common.py` (exit code constant, journal events)
- `scripts/relay_observe.py`
- `frontend/src/api/coding.ts`, `frontend/src/components/coding/RelayMonitorPanel.tsx`,
  `frontend/tests/coding-relay-monitor.mjs`, generated contracts via `scripts/generate_frontend_contracts.py`
- Tests: `backend/tests/` (relay monitor routes), `scripts/tests/` or the existing relay continuity test files

## Design constraints

- `EXIT_RESTART` must not be 0, 2 or 3. Use 75 and name it in one constant shared by `command_serve` and its tests.
- Only `jarvis_ui` may write `RESTART` through the backend. The owner never writes it.
- `stop` without `confirm: true` is refused with reason `confirmation_required` and writes nothing.
- The snapshot stays bounded and secret-checked by `_checked`. No new free text from state files reaches the panel.
- Every new user-facing string is Italian, in plain words, with no internal codes.

## Acceptance criteria

1. `graceful_restart` creates `RESTART`, never `STOP`. `stop` with `confirm: true` creates `STOP`, and without it is
   refused.
2. With a fake control root and clock, a serve loop that sees `RESTART` exits with code 75 and journals
   `owner_restart_exiting`. A loop that sees `STOP` (alone or together with `RESTART`) returns 0.
3. `command_serve` started with `RESTART` present deletes it, journals `owner_restarted` and serves. Started with
   `STOP` present, it still refuses as today.
4. `Supervisor.stop_requested` is true with `RESTART` present, so a mission turn loop stops at its safe point.
5. The snapshot reports `wait_kind` `network` while `network_outage` is set, `quota` while a cooldown is active,
   `restart` while `RESTART` exists, and `stop_since` from `STOP`.
6. `incidents` reports a stopped incident only when `STOP` is older than 30 minutes. Its Italian text names the button
   to press. Held incidents are still reported at once.
7. The panel shows the Italian labels and next-step lines, the two buttons, and the stop confirmation. Its `.mjs` test
   asserts them.

## Required tests

- Offline backend tests for `control_supervisor` (restart, confirmed stop, unconfirmed stop) on a fake control root.
- Offline tests for `command_serve` exit codes and restart consumption, using the existing serve test harness with fake
  host and clock.
- `relay_observe` snapshot and incident tests for network wait, quota wait, restart pending, and stop under and over
  30 minutes.
- `frontend/tests/coding-relay-monitor.mjs` updated for labels, buttons and confirmation.

## Definition of done

High risk (supervisor/relay code): CI green on the exact head, a coordinator severe review and a second qualified
session's full diff review. One browser walk of the Runtime panel covering waiting, restart and stop confirmation.
Host proof: after the owner release containing this change is installed, pressing "Riavvia supervisore" in the live app
leaves the owner running again within a few minutes, with no `continuity/STOP`. Record the timestamps only.
