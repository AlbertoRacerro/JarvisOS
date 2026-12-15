# 490 — Slack digest that says what the work is for; a pager only for what needs the maintainer

Status: planned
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

## What you will see

- Su Slack arriva un messaggio da solo solo quando devi fare o decidere qualcosa: una domanda, una pausa, un arresto,
  il supervisore spento, un login scaduto.
- Ogni due ore, solo se c'è lavoro in corso o qualcosa è cambiato, un riepilogo dice "Sto facendo" e "Fatto" con una
  frase che spiega a cosa serve ogni lavoro, senza numeri, codici o titoli in inglese.
- Se scrivi su Slack quando non c'è nessuna domanda aperta, la risposta ti indica di parlarne con il coordinatore
  dall'app Claude.

## Removes or replaces

- The Slack post for events that ask nothing: `supervisor_started`, `provider_switched`, `provider_exhausted`,
  `all_exhausted`, `turn_failed`, `effects_parked`, `turn_completed`, `master_advanced`, `task_completed`,
  `mission_completed`, `mission_waiting`, `provider_model_invalid`. The digest already covers
  them through delivered tasks, merges and the owner state; no new event store.
- The PR links and English titles in the digest's "Fatto" list, replaced by purpose sentences.
- The free-text "Sto facendo" from maintainer-lane notes, replaced by the purpose sentence of the spec being worked on;
  the free text stays only as fallback when no spec is named.

## Scope

In scope:
1. **Pager allowlist.** `Notifier.send` posts only events in a fixed `PAGER_EVENTS` set: `hold`, `circuit_open`,
   `supervisor_stopped`, `mission_held`, `roadmap_paused`, `release_withheld`, `provider_auth_expired`,
   `repl_turn_failed`, `repl_claude_dont_ask`, `test`. Questions and observer incidents (held, stopped, owner down,
   long wait, unreadable state) keep their current path. Any other event returns without posting and increments a
   `quiet` counter in the notifier state; a test asserts every `EVENTS` key is classified exactly once (pager or
   quiet), so a new event cannot slip into the pager unnoticed.
2. **Purpose sentence.** Each spec file carries a header line `Per il maintainer: <frase>` (one sentence, Italian,
   ≤ 160 characters, no digits-with-#, no file names). `scripts/check_spec_status.py` fails a spec whose registry row
   is open (`planned`, `ready`, `in_review`, `blocked`) without that line, or whose sentence matches the existing
   `machine_marker` / issue-reference rules. This spec adds the line to every open spec in the registry (backfill).
3. **Digest content.**
   - "Fatto": each PR merged since the last digest is mapped to its spec by the branch in the merge subject
     (`impl/<NNN>-…`, `spec/<NNN>-…`); the line is that spec's purpose sentence read from `origin/master`
     (`git show`), deduplicated; a spec PR reads "piano pronto: <frase>". A PR with no spec, or a spec without the
     line, becomes "una correzione". PRs whose changed files are all under the supervisor's own paths
     (`scripts/relay_*`, `scripts/devctx.py`, `scripts/worker_routing.py`) are grouped into one line
     "Supervisore: <frasi>".
   - "Sto facendo": the purpose sentence of the spec named (`spec=`) by the latest coordinator claim or note; else the
     current fallback.
   - No spec or PR number, SHA, id, file name or English title reaches the text; a test feeds titles, branches and
     sentences with such content and asserts the output has none.
4. **Quiet digest.** The digest is sent at most every `--digest-hours` (default 2), and only when the owner state is
   running or waiting, or something was delivered or merged since the last digest, or an ask (incident, open
   question, delivery failure) is present. Otherwise the interval passes silently and `last_digest` is not advanced.
5. **Free message reply.** With no open question, the reply to a free message is "Non ci sono domande aperte. Per
   parlarne, scrivi al coordinatore dall'app Claude." Everything else in `poll_slack_questions` is unchanged.

Out of scope (binding non-goals):
- No Socket Mode listener, no model call per message, no new inbox (directive §1).
- No model call to write or translate sentences at digest time; sentences are written by the coordinator when a spec is
  created and read as text.
- No change to the question path, answer recording, rate limit, dedupe, secret checks or the webhook/bot transport.
- No new state file; the quiet counter lives in the existing notifier state.

## Files likely touched

- `scripts/relay_continuity_notify.py` (pager set, free-message reply)
- `scripts/relay_observe.py` (digest content and quiet rule, merge-to-spec mapping)
- `scripts/relay_continuity.py` (default `--digest-hours` 2)
- `scripts/check_spec_status.py` (purpose line rule), `docs/specs/*.md` (backfill), `docs/specs/SPEC_TEMPLATE.md`
- `docs/PROCESS.md` (one line: a new spec carries its purpose sentence)
- `backend/tests/test_relay_observe.py`, `backend/tests/test_relay_notify.py` (existing observer and notifier tests)

## Design constraints

- Deterministic: the same ledger, master history and spec files give the same digest text.
- The allowlist is closed: an unclassified event fails a test, not production.
- The digest never fails because a spec file or line is missing; it falls back to "una correzione" / the current
  fallback.
- Fixed templates and existing secret checks still guard every outgoing text.

## Acceptance criteria

1. A merge produces no Slack post; the next digest lists its purpose sentence (or "una correzione").
2. `hold`, `mission_held`, `supervisor_stopped`, `provider_auth_expired` and an open question still produce an
   immediate post; `turn_completed`, `task_completed`, `provider_switched`, `supervisor_started` produce none.
3. With the owner idle and nothing merged or delivered since the last digest, no digest is sent; with work running,
   one is sent per interval.
4. Digest text contains no `#<n>`, `Spec <n>`, hex SHA, file name or English PR title (table test).
5. Two supervisor-only PRs in one interval produce one "Supervisore:" line.
6. `check_spec_status.py` fails an open spec without the purpose line; every open spec on master has one.
7. A free Slack message with no open question gets the new reply.
8. Done for the maintainer (directive §1): he reads one digest and one question notification on the phone and
   understands both without opening the PC. This is his confirmation after merge, asked through the normal question
   path; it is not a merge gate.

## Required tests

- Pager classification (every `EVENTS` key exactly once; quiet events do not call the sender).
- Digest table tests: purpose mapping, spec-PR wording, fallback, supervisor grouping, forbidden-content scan, quiet
  rule both ways.
- `check_spec_status.py` purpose-line rule.
- Free-message reply.

## Risk

High (supervisor/relay code). Full diff review by a second qualified session; the mutation proven on the live
watcher: one real digest and one real question received on Slack.

## Definition of done

Test gate green, acceptance criteria 1–7 met with the live proof above, STATUS row updated; criterion 8 asked.
