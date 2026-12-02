# 395 — CLAUDE-QUOTA-RENEWAL-1

Status: ready
Depends on: 390

## Goal

After a long pause, the Claude quota reading recovers without a manual login. When the single Claude login has an
expired access token and still holds a refresh token, the continuity supervisor runs one bounded renewal check in
which Claude Code itself renews its login, then the panel reads fresh usage again. Until that happens, the panel
shows the last reading as a dated old reading with the reason "in attesa del prossimo uso di Claude", and it asks for
a new login only when Claude Code's own renewal fails with an authentication error.

## Why

Directive L20261130135907-f1f0. On 2026-11-28/30 the host login's access token expired while nothing used it. The
panel kept serving a two-day-old reading as `ok`, and its refresh path (`agent-relay --json limits --refresh`) only
retries the stored token and never renews it. A normal Claude turn renewed the token on its own and the next panel
read was fresh. This spec makes that renewal happen deliberately, once per expiry, at a safe moment.

### Reuse check (invariant 1)

- Spec 390 already has a single-login rule, an in-sandbox minimal Claude probe
  (`scripts/relay_continuity_supervisor.py::default_auth_probe`), credential fingerprints
  (`scripts/relay_continuity_supervisor.py::default_auth_cred_fingerprint`), the deterministic auth-error matcher
  (`scripts/relay_continuity_turns.py::AUTH_RE`) and the one-time Italian login notice. This spec reuses all four.
  It adds no new login path and no credentials copy.
- The supervisor is the only process that knows whether a Claude turn is active or starting (its `phase` and lock),
  so it owns the renewal check. The backend panel only reads.
- Claude Code 2.1.309 has `claude auth status`. Whether it renews an expired token is **not verified**, because no
  real expiry was available and the real credentials file must not be edited to force one. The check therefore
  tries it first and falls back to the spec 390 minimal turn, and records which step renewed (see Scope).

## Code facts checked at `58f86254`

- `backend/app/modules/coding/provider_quota.py::read_claude_limits` reads the credentials file, treats a past
  `expiresAt` as expired and, when a refresh token exists, calls `_attempt_claude_refresh`.
- `backend/app/modules/coding/provider_quota.py::_attempt_claude_refresh` runs `agent-relay --json limits --refresh`
  and on failure returns `{"status": "unavailable", "reason": "session_expired"}`. It never renews the token.
- `backend/app/modules/coding/provider_quota.py::_resolve_claude_credentials_path` resolves the single login file.
- `backend/app/modules/coding/provider_quota.py::normalize_window` marks a window `stale` when its reset time has
  passed, but keeps `used_percent` as if current.
- `backend/app/modules/coding/provider_quota.py::normalize_agent` maps auth statuses to `unauthenticated`.
- `scripts/relay_continuity_supervisor.py::default_auth_probe` runs `claude -p ok --model haiku --max-turns 1
  --no-session-persistence --tools ""` and fails on `AUTH_RE`.
- `scripts/relay_continuity_supervisor.py::Supervisor.set_cooldown` records the auth cooldown and the one-time notice.

## Scope

In scope:
- **Renewal check in the supervisor** (`scripts/relay_continuity_supervisor.py`, injectable through `Host` like the
  spec 390 probe):
  - Trigger: the supervisor is not in a launching or running phase, no Claude turn is active or starting, and the
    single login (the file `default_auth_cred_fingerprint("claude")` reads) has `expiresAt` in the past and a non-empty
    refresh token. Only those two fields and their presence are read. Token values are never read into logs, state,
    notes or notifications.
  - At most one check per expiry value (keyed by the expired `expiresAt`), never two at once (the supervisor lock
    plus an in-state `renewal_in_progress` flag), and exponential backoff after a transient failure (start 10 min,
    cap 6 h).
  - Step 1: `claude auth status` through the in-sandbox path (`jarvis-sandbox`), bounded timeout. If the file now
    shows a later `expiresAt`, the outcome is `renewed` with `via: "auth_status"`.
  - Step 2, only if step 1 did not renew: the spec 390 minimal probe, in-sandbox, on the cheapest model. If the file
    now shows a later `expiresAt`, the outcome is `renewed` with `via: "minimal_turn"`.
  - Classification: an `AUTH_RE` match or an explicit authentication failure → `auth_failed`, which raises the
    existing spec 390 auth cooldown and its single login notice. A timeout, network error, rate limit or exhausted
    quota → `transient`, with backoff and no login notice.
  - State: a small JSON file under the continuity work directory, holding the expired `expiresAt`, attempt time,
    outcome, `via` and next allowed attempt. Timestamps and outcomes only.
- **Panel** (`backend/app/modules/coding/provider_quota.py`):
  - The panel never renews or writes credentials. On an expired token it no longer reports `session_expired` as if
    the login were lost. It returns the last good reading with `status: "waiting_renewal"`, `as_of` of that reading
    and the reason code `waiting_next_claude_use`. It returns `unauthenticated` only when the renewal state file says
    `auth_failed` for the current expiry.
  - `normalize_window`: a window whose reset time has passed is returned as an old reading
    (`used_percent: null`, `last_used_percent`, `last_as_of`) and is never counted as exhausted.
- **Frontend quota panel**: shows "Ultima lettura <date> · in attesa del prossimo uso di Claude" for
  `waiting_renewal`, and dated old values for windows past their reset. Copy is in Italian like the existing notice.
- **Runbook** (`docs/implementation/relay-continuity-runbook.md`): one paragraph on the renewal check and on what
  the panel shows meanwhile.

Out of scope (binding non-goals):
- Any code that calls the OAuth token endpoint, or reads, writes, copies or renews credentials itself.
- A second credentials file, or reading credentials outside the single spec 390 path.
- Running the check on panel refresh, during or around a Claude turn, or more than once per expiry.
- Codex, agy and Copilot quota paths.

## Files likely touched

- `scripts/relay_continuity_supervisor.py`, `backend/tests/test_relay_continuity.py` (or a new focused test file)
- `backend/app/modules/coding/provider_quota.py`, its tests
- the frontend quota panel component and its `.mjs` test
- `docs/implementation/relay-continuity-runbook.md`

## Design constraints

- High risk (supervisor and auth): second-session full diff review and a host proof are required before merge.
- No token values anywhere: logs, ledger notes, notifications, UI responses, test fixtures (fixtures use obviously
  fake strings and assert they never appear in outputs).
- Deterministic classification; no model judges the outcome.
- No new dependency; no paid usage. The minimal turn runs at most once per expiry, with backoff.

## Acceptance criteria

1. Expired token with a refresh token, supervisor idle: exactly one check runs; when the fake Claude Code rewrites
   the file with a later expiry, the outcome is `renewed` with its `via`, and the next panel read is fresh.
2. Renewal refused with an auth error: outcome `auth_failed`, one spec 390 login notice, and the panel reports
   `unauthenticated`. Repeated reads produce no further notice.
3. Network error, timeout or exhausted quota: outcome `transient`, backoff set, no login notice, and the panel keeps
   `waiting_renewal`.
4. A Claude turn active or starting: no check runs.
5. Many panel reads and supervisor ticks within one expiry: at most one check per expiry (plus backoff retries for
   `transient` only).
6. A window past its reset time is shown as a dated old reading and is never `exhausted`.
7. No token value appears in any output, state file, log line or notification in the tests.

## Required tests

- Offline supervisor tests with fake credentials and a fake `claude` binary for criteria 1–5 and 7.
- Provider-quota tests for `waiting_renewal`, `unauthenticated` after `auth_failed`, and criterion 6.
- Frontend static test for the waiting copy and the dated old window.
- Host proof after a real expiry, with no manual login and no edit of the real credentials file: record only
  timestamps, expiry times, the outcome and `via`, and the panel status before and after.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, second-session review recorded, host proof recorded,
STATUS row moved to `merged`.
