# 490 — Slack digest that says what the work is for; a pager only for what needs the maintainer

Status: in_review
Depends on: none
Per il maintainer: avvisi su Slack solo quando devi fare o decidere qualcosa, e un riepilogo ogni due ore che dice a
cosa serve il lavoro.

## Goal

Slack sends the maintainer a message on its own only when he must do or decide something. Everything else goes into a
digest every two hours, sent only when work is running or something changed since the last one. The digest's
"Sto facendo" and "Fatto" lines say in one short plain-Italian sentence what each piece of work is for, read
deterministically from a sentence the coordinator wrote once per spec; they never show spec or PR numbers, English PR
titles, SHAs, ids or file names. A free Slack message with no open question gets a reply that points him to the
coordinator chat in the Claude app.

## Why

Item 3 of the maintainer's 2026-12-14 queue change, replaced on 2026-12-15 (`L20261214232337-98c7` §1): phone
conversation now happens through Claude Code Remote Control, so Slack becomes a semantic digest plus a quiet pager.
Today every merge sends "Una modifica è stata integrata in JarvisOS", which tells him nothing, and the digest lists
English PR titles. Directive 8329 (plain Italian for the maintainer) still applies.

## What exists (checked 2026-12-15 at `97eae64f`)

- `scripts/relay_continuity_notify.py`: `EVENTS` fixed templates; `Notifier.send` posts every event that renders;
  `poll_slack_questions` reads the maintainer's messages every 30 s, records answers to open questions, and answers a
  free message with "Non ci sono domande aperte." (kept as is, except that reply).
- `scripts/relay_observe.py`: `incidents()` (edge-triggered alerts), `digest_text()` (the digest), `observe_step()`
  (questions, alerts, digest every `--digest-hours`, 1–4, set in `scripts/relay_continuity.py`). Open questions
  already count as a need in the digest (`L20261214234341-3a25`, merged in #598). "Sto facendo" comes from the latest
  free-text maintainer-lane ledger note (`_maintainer_update`); "Fatto" lists merged PRs with their cleaned English
  titles (`merges_since`).
- Event emitters: `relay_continuity_supervisor.py` `notify()`, `relay_continuity.py` (`master_advanced`,
  `repl_*`), `relay_continuity_roadmap.py` (`roadmap_paused`).

## Code facts

- `scripts/relay_continuity_notify.py::EVENTS`, `scripts/relay_continuity_notify.py::Notifier.send`,
  `scripts/relay_continuity_notify.py::poll_slack_questions`
- `scripts/relay_observe.py::snapshot`, `scripts/relay_observe.py::incidents`,
  `scripts/relay_observe.py::digest_text`, `scripts/relay_observe.py::merges_since`,
  `scripts/relay_observe.py::observe_step`
- `scripts/relay_continuity_supervisor.py::Supervisor.hold`
- `scripts/devctx.py::_freshness` (claim verdict: TTL and holder pid)
- `scripts/check_spec_status.py::parse_registry`

## What you will see

- Su Slack arriva un messaggio da solo solo quando devi fare o decidere qualcosa: una domanda, una pausa, un arresto,
  il supervisore spento, un login scaduto.
- Ogni due ore, solo se c'è lavoro in corso o qualcosa è cambiato, un riepilogo dice "Sto facendo" e "Fatto" con una
  frase che spiega a cosa serve ogni lavoro, senza numeri, codici o titoli in inglese.
- Se scrivi su Slack quando non c'è nessuna domanda aperta, la risposta ti indica di parlarne con il coordinatore
  dall'app Claude.

## Removes or replaces

- The Slack post for events that ask nothing, or that duplicate an observer alert: see the pager table in Scope 1.
  The digest covers them through delivered tasks, merges and the owner state; no new event store.
- The PR links and English titles in the digest's "Fatto" list, replaced by purpose sentences.
- The free-text "Sto facendo" from maintainer-lane notes as first source; it stays as fallback.

## Scope

In scope:
1. **Pager allowlist.** `Notifier.send` posts only events in a fixed `PAGER_EVENTS` set; every other event returns
   `False` before rendering, with no new counter or state key. The allowlist lives only in `Notifier.send`:
   `send_text`, `_post`, the question path and `retry_pending` are unchanged (a quiet event is never queued, so a
   retry cannot post one). A test asserts every `EVENTS` key is classified exactly once.
   Accepted gaps, stated: a hold while the maintainer's stop is active shows as `stopped` and is paged only by the
   observer's 30-minute `stopped` incident (the stop is his own action); all observer pages need the watcher process
   running, and a watcher that is down is out of scope here (`supervisor_stopped` with `reason=error` still pages).

   | Event | Class | Reason |
   | --- | --- | --- |
   | `provider_auth_expired` | pager | only the maintainer can log in again |
   | `provider_model_invalid` | pager | a wrong model name in his configuration; the agent stays paused for hours |
   | `release_withheld` | pager | an update waits for his decision |
   | `repl_claude_dont_ask` | pager | the interactive session cannot run commands until he changes its permission |
   | `supervisor_stopped` | pager only when `reason=error` | `idle`, `waiting`, `held`, `stop_requested`, `signal` are normal or his own action; a stop that lasts is already paged by the observer (`owner_down`, `stopped` after 30 min) |
   | `test` | pager | explicit test |
   | `hold`, `circuit_open` | pager, but `Supervisor.hold` calls it only when no mission is active | with a mission, one hold today posts `hold`/`circuit_open`, `mission_held` and the observer's `held` incident; the observer incident (edge-triggered, survives restarts) becomes the single page. Without a mission `snapshot` never reports `held`, so the supervisor's own post stays the page |
   | `mission_held` | quiet | duplicate of the above, emitted in the same call |
   | `roadmap_paused` | quiet | the observer's `paused` incident pages the same state; a pause on job waits (`jobs_recoverable`, `job_observation_uncertain`) is reported as `waiting` on jobs and is not paged on purpose: a lost or uncertain job returns to the coordinator for diagnosis, not to the maintainer |
   | `repl_turn_failed` | quiet | he is already in that chat and sees the failure there |
   | `effects_parked` | quiet | the parked operation is in the ledger for the next coordinator turn; if it blocks the work, a hold follows and pages |
   | `all_exhausted`, `mission_waiting`, `provider_exhausted`, `provider_switched`, `turn_failed` | quiet | the work resumes by itself; a wait over six hours is paged by the observer's `waiting` incident |
   | `supervisor_started`, `turn_completed`, `task_completed`, `mission_completed`, `master_advanced` | quiet | progress, reported in the digest |

2. **Purpose sentence.** Each spec file carries a header line `Per il maintainer: <frase>` (one sentence, Italian,
   at most 160 characters). `scripts/check_spec_status.py` fails a spec whose registry row is open (`planned`,
   `ready`, `in_progress`, `in_review`, `blocked`; `merged` and `cancelled` are exempt) and links a spec file
   without that line (an open row with no spec file has nowhere to carry it and is skipped; the digest falls back), or whose
   sentence contains `#<digits>`, `Spec <digits>`, a hex run of 7+ characters or a path/file name. The gate stays
   stdlib-only and self-contained: it copies these small regexes and imports nothing from the relay scripts. This
   spec backfills the line on every open spec that has a file (nine at implementation time). The format rule is not a quality check: the second-session
   reviewer reads every backfilled sentence. Queue items without a spec need nothing new: a maintainer-queued task is
   already shown in his own wording (`_task_label`, unchanged) and the roadmap cycle label is already silent.
3. **Digest content.**
   - **Fatto.** `merges_since` returns `(pr, branch, title, sha)` (the SHA for the changed-files lookup; branch from `Merge pull request #N from owner/<branch>`);
     callers `relay_continuity.py` (two), `relay_observe.py` `main`, the `observe_step` `merges` type, `digest_text`'s
     signature and `test_merges_since_reads_merge_commits` change with it. The spec id is read from the branch by
     `^[a-z]+/(\d{3}[a-z]?)-` (the registry's id form, so lettered specs map too; any
     prefix: `impl/`, `spec/`, `docs/`, `fix/`). The changed files of each merge come from
     `git diff --name-only <merge>^1 <merge>` (timeout 10 s, at most 20 merges per digest; the rest become "e altre
     N modifiche"). A merge that changes only `docs/specs/STATUS.md` is dropped. A merge whose branch names a spec
     shows that spec's sentence, read once per distinct spec per digest with `git show origin/master:<spec file>`
     (timeout 10 s); a `spec/` branch reads "piano pronto: <frase>". Merges with no spec, or with an unreadable
     sentence, are counted in one line "N correzioni". Merges whose changed files are all supervisor paths
     (`scripts/relay_*`, `scripts/devctx.py`, `scripts/worker_routing.py` and their tests
     `backend/tests/test_relay_*`, `backend/tests/test_devctx*`, `backend/tests/test_worker_routing*`) are grouped
     into one line "Supervisore: <frasi>"; sentences that would push it past 300 characters are dropped whole and the
     line ends with "e altro". Lines are deduplicated.
   - **Merge-method dependency.** The mapping reads first-parent merge commits; this repository merges with merge
     commits. If the merge method changed, such PRs would be silently missing from "Fatto", as they are today.
   - **Sto facendo.** The distinct specs named by ledger claims that devctx's own freshness rule reports `current`
     (TTL not passed and holder pid alive, the same verdict `devctx.py recover` prints) and whose STATUS row on
     `origin/master` is still open, newest claim first, at most three, each shown by its sentence. `refs.spec` is
     free text: it is normalised with `^\s*(?:spec\s*)?(\d{3}[a-z]?)\b` (case-insensitive); a claim without a match
     is ignored. This holds with or without an active mission, so it also works in roadmap mode, where the mission
     label is generic. With none, the current fallback (maintainer-lane note, queued task label, roadmap label).
   - The digest builder never receives PR titles for its text; no spec or PR number, SHA, id, file name or English
     title reaches it.
4. **Quiet digest.** Every `--digest-hours` (already default 2, unchanged) the watcher evaluates the digest. It is
   sent only when the owner state is `running`, `checkpointed`, `queued` or `waiting`, or something was delivered or
   merged since the last digest, or an ask is new since the last digest (an incident key or an open question not
   present at the last digest), or a Slack delivery failed since the last digest. Otherwise nothing is sent; `last_digest` (the `since` of the next digest) is not
   advanced, and a new `digest_checked_at` in the observer record stops the evaluation from running on every loop
   step until the next interval.
5. **Free message reply.** With no open question, the reply to a free message is "Non ci sono domande aperte. Per
   parlarne, scrivi al coordinatore dall'app Claude." With two or more open questions the reply stays "Rispondi nel
   thread della domanda." The reply is posted directly, once per free message, outside the alert rate window, as today.

Out of scope (binding non-goals):
- No Socket Mode listener, no model call per message, no new inbox (directive §1).
- No model call to write or translate sentences at digest time; sentences are written by the coordinator when a spec is
  created and read as text.
- No change to the question path, answer recording, rate limit, dedupe, secret checks or the webhook/bot transport.
- No new state file. PARK: carrying the sentence in the merge commit body instead of reading the spec file.

## Files likely touched

- `scripts/relay_continuity_notify.py` (pager set, free-message reply)
- `scripts/relay_continuity_supervisor.py` (`Supervisor.hold`: no `hold`/`circuit_open` post with an active mission)
- `scripts/relay_continuity.py` (`merges_since` callers only)
- `scripts/relay_observe.py` (digest content, quiet rule, `merges_since`, merge-to-spec mapping)
- `scripts/check_spec_status.py` (purpose line rule), `docs/specs/*.md` (backfill), `docs/specs/SPEC_TEMPLATE.md`
- `docs/PROCESS.md` (one line: a new spec carries its purpose sentence)
- `backend/tests/test_relay_observe.py`, `backend/tests/test_relay_notify.py`, the `check_spec_status` test

## Design constraints

- Deterministic: the same ledger, master history and spec files give the same digest text.
- The allowlist is closed: an unclassified event fails a test, not production.
- The digest never fails because a spec file, a line or a git call is missing or times out; it falls back.
- Fixed templates and existing secret checks still guard every outgoing text.
- Each announcement is also journaled as an `"event": "notify"` record in the supervisor's attempt journal (rendered
  fields only, after the post), so the digest and tests can read what was announced; it is an audit line, not a new
  event store, and existing journal readers filter it out by event name.

## Acceptance criteria

1. A merge produces no Slack post; the next digest lists its purpose sentence, "piano pronto: …", or counts it in
   "N correzioni"; a STATUS-only merge is absent.
2. Notifier: `provider_auth_expired`, `supervisor_stopped` with `reason=error` and `hold` post; `mission_held`,
   `supervisor_stopped` with any other reason, `turn_completed`, `task_completed`, `provider_switched`,
   `supervisor_started` do not. Supervisor: a hold with an active mission sends no `hold`/`circuit_open`, a hold
   without one sends it. Observer: a held mission snapshot pages once through `observe_step`; an open question posts
   immediately.
3. Driven through `observe_step` with a clock: with the owner `idle` and nothing new, no digest is sent and the next
   digest's `since` is unchanged; with `running`, `checkpointed`, `queued` or `waiting`, one digest per interval; an
   open question already reported does not by itself trigger another digest.
4. With a unique sentinel title and branch on every merge, the digest output contains neither, and no line matches
   the existing `_MACHINE_RE`, `#<n>` or `Spec <n>` patterns (fixed fixture of merge subjects in the shape master uses:
   `impl/`, `spec/`, `docs/`, `fix/`, a lettered spec id).
5. Two supervisor-only PRs in one interval produce one "Supervisore:" line.
6. "Sto facendo" with two current claims on different open specs shows both sentences; an expired claim, a claim
   whose holder pid is gone, one on a merged spec, or one without a spec is ignored.
7. `check_spec_status.py` fails an open spec without the purpose line or with a forbidden token; every open spec on
   master has one.
8. A free Slack message with no open question gets the new reply; with two open questions, the old one.
9. Done for the maintainer (directive §1): he reads one digest and one question notification on the phone and
   understands both without opening the PC. This is his confirmation after merge, asked through the normal question
   path; it is not a merge gate.

## Required tests

- Pager classification (every `EVENTS` key exactly once; quiet events do not call the sender; `supervisor_stopped` per
  reason).
- Digest table tests: purpose mapping by prefix, STATUS-only drop, spec-PR wording, fallback count, supervisor grouping,
  sentinel scan, "Sto facendo" claim rule, quiet rule both ways with `since` kept.
- `check_spec_status.py` purpose-line rule.
- Free-message reply (zero and two open questions).

## Risk

High (supervisor/relay code). Full diff review by a second qualified session; the mutation proven on the live
watcher: one real digest and one real question received on Slack.

## Definition of done

Test gate green, acceptance criteria 1–8 met with the live proof above, STATUS row updated; criterion 9 asked.
