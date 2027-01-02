"""Spec 244: host Slack questions and answers, using only fake transport and temporary state."""
from __future__ import annotations

import json
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.modules.coding import relay_monitor

ro = relay_monitor.observe()
rc = ro.rc
NOW = datetime(2026, 11, 5, 16, 0, tzinfo=UTC)
CONFIG = {"bot_token": "xoxb-FAKE-SECRET-1234567890123456", "channel_id": "C123", "maintainer_user_id": "U123"}


@pytest.fixture
def space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, repo = tmp_path / "continuity", tmp_path / "repo"
    root.mkdir()
    repo.mkdir()
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(tmp_path / "control"))
    monkeypatch.setattr(relay_monitor, "control_root", lambda: root)
    monkeypatch.setattr(relay_monitor, "relay_repo", lambda: repo)
    return root, repo


def question(repo: Path, text: str) -> dict:
    env = rc.devctx.default_env(repo)
    entry = rc.devctx.make_entry(env, "question", text)
    rc.devctx.append_entry(env, entry)
    return entry


def relay_prompt(repo: Path, text: str, when: datetime) -> None:
    prompt = repo / ".agent-relay" / "sessions" / f"directive-{when.strftime('%Y%m%d%H%M%S')}" / "turns" / "001" / "prompt.md"
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text(f"You are participating in a Relay-managed session.\n\n## Task\n{text}\n", encoding="utf-8")


def relay_directive(repo: Path, text: str, when: datetime) -> dict:
    relay_prompt(repo, text, when)
    env = rc.devctx.default_env(repo)
    env.now = when
    return rc.devctx.record_directive(env, text, source="relay", supersedes=None, author="maintainer")


def open_snap(repo: Path) -> dict:
    return {"state": "idle", "reason": None, "problems": [], "mission": None,
            "at": rc.iso(NOW), "open_questions": ro.parse_open_questions(ro._ledger(repo))}


class FakeSlack:
    def __init__(self):
        self.messages: list[dict] = []
        self.posts: list[dict] = []
        self.next_post_ts: str | None = None

    def api(self, method: str, _config: dict, params: dict) -> dict:
        if method == "chat.postMessage":
            self.posts.append(params.copy())
            ts = self.next_post_ts or f"1000.{len(self.posts):06d}"
            self.next_post_ts = None
            return {"ok": True, "ts": ts}
        if method == "conversations.history":
            return {"ok": True, "messages": [m for m in self.messages if not m.get("thread_ts")]}
        return {"ok": True, "messages": [m for m in self.messages if m.get("thread_ts") == params["ts"]]}

    def post(self, config: dict, text: str, *, thread_ts: str | None = None, api=None) -> str | None:
        return rc.slack_post(config, text, thread_ts=thread_ts, api=self.api)


def deliver(repo: Path, fake: FakeSlack, obs: dict) -> None:
    ro.observe_step(obs, open_snap(repo), NOW, send=lambda _k, _t: True,
                    digest_every=timedelta(hours=2), merges=lambda _s: [],
                    question_send=lambda qid, text: fake.post(CONFIG, rc.mention_urgent(f"question|{qid}", text, CONFIG)))


def test_delivery_once_and_generic_suppressed(space):
    _root, repo = space
    q = question(repo, "Come procedere?\n1. (consigliata) Prima — conseguenza: veloce\n2. Dopo — conseguenza: lento")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    assert len(fake.posts) == 1
    assert fake.posts[0]["text"].startswith("<@U123> ")
    assert "Come procedere?" in fake.posts[0]["text"]
    assert "1. Prima (consigliata) — conseguenza: veloce" in fake.posts[0]["text"]
    assert "2. Dopo — conseguenza: lento" in fake.posts[0]["text"]
    assert obs["sent_questions"][q["id"]] == "1000.000001"
    assert "U123" not in json.dumps(obs)
    deliver(repo, fake, json.loads(json.dumps(obs)))
    assert len(fake.posts) == 1
    paused = {**open_snap(repo), "state": "paused", "reason": "coordinator_blocked"}
    assert not any("rispondi a Claude in chat" in v for v in ro.incidents(paused, NOW).values())


def test_webhook_fallback_records_delivery_without_inbound(space):
    _root, repo = space
    q = question(repo, "Scelta?\n1. Sì — conseguenza: avanti")
    sent: list[str] = []
    obs: dict = {}

    def send(kind, text):
        if kind.startswith("question|"):
            sent.append(text)
        return True

    for _ in range(2):
        ro.observe_step(obs, open_snap(repo), NOW, send=send, digest_every=timedelta(hours=2), merges=lambda _s: [])
        obs = json.loads(json.dumps(obs))
    assert len(sent) == 1 and obs["sent_questions"][q["id"]] == "webhook"
    assert not sent[0].startswith("<@")


@pytest.mark.parametrize("bot", [CONFIG, None])
def test_incident_mentions_with_bot_but_digest_never_does(space, bot):
    _root, repo = space
    snapshot = {**open_snap(repo), "problems": ["hostops_down"]}
    sent: list[str] = []
    notifier = rc.Notifier(rc.default_state(), sender=lambda text: sent.append(text) or None, log=lambda _m: None)
    ro.observe_step({}, snapshot, NOW,
                    send=lambda kind, text: notifier.send_text(kind, rc.mention_urgent(kind, text, bot), NOW),
                    digest_every=timedelta(hours=2), merges=lambda _s: [])
    assert len(sent) == 2
    assert sent[0].startswith("<@U123> ") is (bot is not None)
    assert sent[1].startswith("*JarvisOS — aggiornamento")
    assert "<@U123>" not in sent[1]


def test_inbound_answer_replay_and_filters(space):
    root, repo = space
    q = question(repo, "Scelta?\n1. Sì — conseguenza: fatto")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    bad = [
        {"user": "UOTHER"}, {"user": "U123", "bot_id": "B1"}, {"user": "U123", "subtype": "message_changed"},
        {"user": "U123", "channel": "COTHER"}, {"user": "U123", "text": "a" * 1001},
        {"user": "U123", "text": "xoxb-FAKE-SECRET-1234567890123456"},
    ]
    for i, row in enumerate(bad, 2):
        fake.messages.append({"ts": f"1000.{i:06d}", "channel": "C123", "text": "no", **row})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fake.post)
    assert len(fake.posts) == 1 and len(ro.parse_open_questions(ro._ledger(repo))) == 1
    fake.messages.append({"ts": "1000.000008", "channel": "C123", "user": "U123", "text": "fammi x e y"})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=31), api=fake.api, post=fake.post)
    decisions = [e for e in ro._ledger(repo) if e["kind"] == "decision"]
    assert len(decisions) == 1
    assert rc.human_input_after(ro._ledger(repo), "2026-01-01T00:00:00Z", control=rc.devctx.default_env(repo).control)
    assert decisions[0]["author"] == "maintainer (slack)"
    assert decisions[0]["supersedes"] == [q["id"]]
    assert decisions[0]["text"] == f"Maintainer answer to question {q['id']} (via Slack): fammi x e y"
    assert len(fake.posts) == 2 and "Ricevuto" in fake.posts[1]["text"]
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=62), api=fake.api, post=fake.post)
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1
    assert len(fake.posts) == 2
    assert CONFIG["bot_token"] not in json.dumps(ro._ledger(repo))
    assert CONFIG["bot_token"] not in json.dumps(obs)
    assert CONFIG["bot_token"] not in json.dumps(fake.posts)


@pytest.mark.parametrize("delivery", ["slack", "webhook"])
def test_old_top_level_answer_does_not_answer_new_question(space, delivery):
    root, repo = space
    first = question(repo, "Prima?\n1. Sì — conseguenza: a")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    fake.messages.append({"ts": "1000.000010", "channel": "C123", "user": "U123", "text": "risposta alla prima"})
    assert ro.record_answer(root, repo, first["id"], "risposta in Jarvis", source="Jarvis UI",
                            author="maintainer")["state"] == "ok"
    second = question(repo, "Seconda?\n1. Sì — conseguenza: b")
    fake.next_post_ts = "1000.000020"
    deliver(repo, fake, obs)
    if delivery == "webhook":
        obs["sent_questions"][second["id"]] = "webhook"
    posts_before = len(fake.posts)
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fake.post)
    assert [q["id"] for q in ro.parse_open_questions(ro._ledger(repo))] == [second["id"]]
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1
    assert len(fake.posts) == posts_before
    assert obs["slack_cursors"]["history"] == "1000.000010"


def test_failed_confirmation_retries_without_recording_answer_again(space):
    root, repo = space
    q = question(repo, "Scelta?\n1. Sì — conseguenza: avanti")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    fake.messages.append({"ts": "1000.000010", "channel": "C123", "user": "U123", "text": "sì"})
    attempts: list[str] = []

    def fail_once(config, text, *, thread_ts=None, api=None):
        attempts.append(text)
        if len(attempts) == 1:
            return None
        return fake.post(config, text, thread_ts=thread_ts, api=api)

    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fail_once)
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1
    assert obs["slack_cursors"]["history"] == "1000.000010"
    assert obs["slack_pending_confirmations"][0]["qid"] == q["id"]
    obs = json.loads(json.dumps(obs))  # the watcher persists obs between polls
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=31), api=fake.api, post=fail_once)
    assert len(attempts) == 2
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1
    assert "Ricevuto" in fake.posts[-1]["text"]
    assert fake.posts[-1]["thread_ts"] == "1000.000010"
    assert obs["slack_pending_confirmations"] == []


def test_failed_confirmation_keeps_retrying_until_delivered(space):
    root, repo = space
    q = question(repo, "Scelta?\n1. Sì — conseguenza: avanti")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    fake.messages.append({"ts": "1000.000010", "channel": "C123", "user": "U123", "text": "sì"})
    attempts = []
    fail = True

    def flaky_post(config, text, *, thread_ts=None, api=None):
        attempts.append((text, thread_ts))
        if fail:
            return None
        return fake.post(config, text, thread_ts=thread_ts, api=api)

    offsets = [timedelta(seconds=31 * i) for i in range(6)] + [timedelta(hours=25)]
    for offset in offsets:
        rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + offset, api=fake.api, post=flaky_post)
        obs = json.loads(json.dumps(obs))
    assert len(attempts) == len(offsets)
    assert len(obs["slack_pending_confirmations"]) == 1
    assert obs["slack_pending_confirmations"][0]["qid"] == q["id"]
    assert obs["slack_pending_confirmations"][0]["attempts"] == len(offsets)
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1

    fail = False
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(hours=26), api=fake.api, post=flaky_post)
    assert len(attempts) == len(offsets) + 1
    assert obs["slack_pending_confirmations"] == []
    assert fake.posts[-1]["thread_ts"] == "1000.000010"
    assert "Ricevuto" in fake.posts[-1]["text"]
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1


def test_thread_mapping_and_ambiguous_top_level(space):
    root, repo = space
    first = question(repo, "Prima?\n1. Sì — conseguenza: a")
    second = question(repo, "Seconda?\n1. Sì — conseguenza: b")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    fake.messages.append({"ts": "1000.000003", "channel": "C123", "user": "U123", "text": "ok"})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fake.post)
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 0
    assert "thread" in fake.posts[-1]["text"]
    fake.messages.append({"ts": "1000.000005", "channel": "C123", "user": "U123", "text": "seconda scelta",
                          "thread_ts": obs["sent_questions"][second["id"]]})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=31), api=fake.api, post=fake.post)
    decisions = [e for e in ro._ledger(repo) if e["kind"] == "decision"]
    assert len(decisions) == 1 and decisions[0]["supersedes"] == [second["id"]]
    assert first["id"] in [q["id"] for q in ro.parse_open_questions(ro._ledger(repo))]


def test_slack_answer_wakes_no_progress_and_closed_question_gets_one_reply(space):
    root, repo = space
    q = question(repo, "Procedere?\n1. Sì — conseguenza: via")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "no_progress",
                                                 "paused_at": rc.iso(NOW - timedelta(minutes=1)),
                                                 "wake_at": rc.iso(NOW + timedelta(days=5)), "no_progress": 3})
    fake.messages.append({"ts": "1000.000002", "channel": "C123", "user": "U123", "text": "sì",
                          "thread_ts": obs["sent_questions"][q["id"]]})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fake.post)
    assert rc.load_roadmap(root)["paused"] is None
    assert len([e for e in ro._ledger(repo) if e["kind"] == "decision"]) == 1
    fake.messages.append({"ts": "1000.000004", "channel": "C123", "user": "U123", "text": "ancora"})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=31), api=fake.api, post=fake.post)
    assert "Non ci sono domande aperte" in fake.posts[-1]["text"]
    count = len(fake.posts)
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=62), api=fake.api, post=fake.post)
    assert len(fake.posts) == count


def test_top_level_with_no_question_gets_one_reply(space):
    root, repo = space
    fake, obs = FakeSlack(), {}
    ts = f"{int(NOW.timestamp()) + 1}.000001"
    fake.messages.append({"ts": ts, "channel": "C123", "user": "U123", "text": "Ci sono domande?"})
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=fake.post)
    assert len(fake.posts) == 1 and "Non ci sono domande aperte" in fake.posts[0]["text"]
    assert "scrivi al coordinatore dall'app Claude" in fake.posts[0]["text"]
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(seconds=31), api=fake.api, post=fake.post)
    assert len(fake.posts) == 1


def test_ui_answer_wakes_no_progress(space):
    root, repo = space
    q = question(repo, "Proceed?")
    paused = rc.iso(NOW - timedelta(days=1))
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "no_progress",
                                                 "paused_at": paused, "no_progress": 3})
    assert relay_monitor.answer_question(q["id"], custom_text="Yes")["state"] == "ok"
    assert rc.load_roadmap(root)["paused"] is None
    assert rc.maintainer_or_hostops_after(repo, paused)


def test_no_progress_requires_verified_directive_or_receipt(space, monkeypatch):
    root, repo = space
    host_paths = rc.host_ops.Paths
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: host_paths(root))
    q = question(repo, "Procedi?\n1. Sì — conseguenza: vai")
    paused = rc.iso(NOW - timedelta(days=1))
    road = {"enabled": True, "paused": "no_progress", "paused_at": paused,
            "wake_at": rc.iso(NOW + timedelta(days=5)), "no_progress": 3}
    rc.write_json_atomic(rc.roadmap_path(root), road)
    assert not rc.maintainer_or_hostops_after(repo, paused)
    assert ro.record_answer(root, repo, q["id"], "sì", source="Jarvis UI",
                            author="maintainer (jarvis-ui)")["state"] == "ok"
    assert rc.load_roadmap(root)["paused"] == "no_progress"
    assert not rc.maintainer_or_hostops_after(repo, paused)
    env = rc.devctx.default_env(repo)
    directive = rc.devctx.make_entry(env, "directive", "Procedere", author="maintainer")
    rc.devctx.append_entry(env, directive)
    assert not rc.maintainer_or_hostops_after(repo, paused)
    relay_directive(repo, "Proceed", NOW)
    assert rc.maintainer_or_hostops_after(repo, paused)
    monkeypatch.setattr(rc.devctx, "read_ledger", lambda _env: [])
    class Paths:
        receipts = root / "receipts"
    Paths.receipts.mkdir()
    (Paths.receipts / ("a" * 32 + ".json")).write_text("{}")
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: Paths)
    monkeypatch.setattr(rc.host_ops, "load_receipt", lambda _paths, _id: (
        {"outcome": "ok", "finished_at": rc.iso(NOW + timedelta(seconds=1))}, ""))
    assert rc.maintainer_or_hostops_after(repo, paused)


def test_roadmap_step_wakes_for_new_directive_or_receipt(space, monkeypatch):
    root, repo = space
    paused = rc.iso(NOW - timedelta(days=1))
    road = {"enabled": True, "paused": "no_progress", "paused_at": paused,
            "wake_at": rc.iso(NOW + timedelta(days=5)), "no_progress": 3,
            "authority": "L20261105160000-abcd", "fingerprint": "same", "job_states": {}, "pr_ids": []}
    rc.write_json_atomic(rc.roadmap_path(root), road)
    monkeypatch.setattr(rc, "roadmap_job_states", lambda _root: {})
    monkeypatch.setattr(rc, "roadmap_job_ids", lambda _root: [])
    monkeypatch.setattr(rc, "roadmap_pr_ids", lambda _repo: [])
    monkeypatch.setattr(rc, "roadmap_ci_fingerprint", lambda _repo: "same")
    paths = rc.host_ops.Paths
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: paths(root))
    def submit(_authority, _tasks, mid):
        return {"id": mid}, None

    def step():
        return rc.roadmap_step(root, repo, fingerprint=lambda: "same", submit=submit, now=lambda: NOW)
    assert step() == "roadmap:paused:no_progress"
    env = rc.devctx.default_env(repo)
    rc.devctx.append_entry(env, rc.devctx.make_entry(env, "directive", "Agente", author="agent"))
    assert step() == "roadmap:paused:no_progress"
    relay_directive(repo, "Procedere", NOW)
    assert step().startswith("roadmap:submitted:")
    rc.write_json_atomic(rc.roadmap_path(root), road)
    monkeypatch.setattr(rc.devctx, "read_ledger", lambda _env: [])
    receipts = paths(root).receipts
    receipts.mkdir(parents=True)
    (receipts / ("a" * 32 + ".json")).write_text("{}")
    monkeypatch.setattr(rc.host_ops, "load_receipt", lambda _paths, _id: (
        {"outcome": "failed", "finished_at": rc.iso(NOW)}, ""))
    assert step().startswith("roadmap:submitted:")


@pytest.mark.parametrize("answer", ["blocker", "question", "directive", "maintainer_answer"])
def test_coordinator_blocked_wakes_for_recorded_answer(space, monkeypatch, answer):
    root, repo = space
    paused = rc.iso(NOW)
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "coordinator_blocked",
                                                "paused_at": paused, "authority": "L20261105160000-abcd",
                                                "cycle": 1})
    monkeypatch.setattr(rc, "roadmap_pr_ids", lambda _repo: [])
    env = rc.devctx.default_env(repo)

    def record(kind, text, when, **fields):
        entry = rc.devctx.make_entry(env, kind, text, **fields)
        entry["ts"] = rc.iso(when)
        rc.devctx.append_entry(env, entry)
        return entry

    def step():
        return rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                               submit=lambda _authority, _tasks, mid: ({"id": mid}, None), now=lambda: NOW)

    assert step() == "roadmap:paused:coordinator_blocked"
    if answer in ("blocker", "question"):
        target = record(answer, "Need a host answer", NOW - timedelta(minutes=1))
        assert step() == "roadmap:paused:coordinator_blocked"
        answer_entry = record("decision", f"Host install done, answering host request {target['id']}",
                              NOW + timedelta(minutes=1), author="unknown", status="accepted")
    elif answer == "directive":
        relay_directive(repo, "Proceed", NOW + timedelta(minutes=1))
    else:
        target = record("question", "Proceed?", NOW - timedelta(minutes=1))
        answer_entry = record("decision", f"Maintainer answer to question {target['id']} (via Slack): proceed",
                              NOW + timedelta(minutes=1), author="maintainer (Slack)", status="accepted")
    if answer != "directive":
        assert step() == "roadmap:paused:coordinator_blocked"
        relay_prompt(repo, answer_entry["text"], NOW + timedelta(minutes=1))
    assert step().startswith("roadmap:submitted:")
    assert rc.load_roadmap(root)["paused"] is None
    events = [json.loads(line)["event"] for line in (root / "missions" / "journal.jsonl").read_text().splitlines()]
    assert events.count("roadmap_answer_resumed") == 1


@pytest.mark.parametrize("invalid", ["unknown", "note", "claim", "before_pause", "later_target",
                                      "codex pid 123", "claude pid 9", "relay-continuity pid 2"])
def test_answering_decision_requires_earlier_blocker_or_question_after_pause(space, monkeypatch, invalid):
    root, repo = space
    paths = rc.host_ops.Paths
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: paths(root))
    paused = rc.iso(NOW)
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "coordinator_blocked",
                                                "paused_at": paused, "authority": "L20261105160000-abcd"})
    env = rc.devctx.default_env(repo)

    def record(kind, text, when, **fields):
        entry = rc.devctx.make_entry(env, kind, text, **fields)
        entry["ts"] = rc.iso(when)
        rc.devctx.append_entry(env, entry)
        return entry

    if invalid == "unknown":
        target_id = "L20261105155900-abcd"
    elif invalid == "later_target":
        target = rc.devctx.make_entry(env, "blocker", "Need answer")
        target["ts"] = rc.iso(NOW + timedelta(minutes=2))
        target_id = target["id"]
    else:
        target_id = record("blocker" if invalid == "before_pause" or " pid " in invalid else invalid,
                           "Need answer", NOW - timedelta(minutes=1))["id"]
    record("decision", f"Answering {target_id}",
           NOW - timedelta(seconds=1) if invalid == "before_pause" else NOW + timedelta(minutes=1),
           author=invalid if " pid " in invalid else "unknown")
    if invalid == "later_target":
        rc.devctx.append_entry(env, target)
    assert not rc.maintainer_or_hostops_after(repo, paused)
    assert rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                           submit=lambda *_: pytest.fail("must stay paused"), now=lambda: NOW) == (
                               "roadmap:paused:coordinator_blocked")


def test_answering_decision_wakes_no_progress_but_receipt_does_not_wake_coordinator(space, monkeypatch):
    root, repo = space
    paused = rc.iso(NOW)
    road = {"enabled": True, "paused": "coordinator_blocked", "paused_at": paused,
            "authority": "L20261105160000-abcd"}
    rc.write_json_atomic(rc.roadmap_path(root), road)
    paths = rc.host_ops.Paths
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: paths(root))
    receipts = paths(root).receipts
    receipts.mkdir(parents=True)
    (receipts / ("a" * 32 + ".json")).write_text("{}")
    monkeypatch.setattr(rc.host_ops, "load_receipt", lambda _paths, _id: (
        {"outcome": "ok", "finished_at": rc.iso(NOW + timedelta(minutes=1))}, ""))
    assert rc.maintainer_or_hostops_after(repo, paused)
    assert rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                           submit=lambda *_: pytest.fail("receipt must not submit"), now=lambda: NOW) == (
                               "roadmap:paused:coordinator_blocked")
    env = rc.devctx.default_env(repo)
    blocker = rc.devctx.make_entry(env, "blocker", "Need answer")
    blocker["ts"] = rc.iso(NOW - timedelta(minutes=1))
    rc.devctx.append_entry(env, blocker)
    decision = rc.devctx.make_entry(env, "decision", f"Answering {blocker['id']}", author="unknown", status="accepted")
    decision["ts"] = rc.iso(NOW + timedelta(minutes=1))
    rc.devctx.append_entry(env, decision)
    relay_prompt(repo, decision["text"], NOW + timedelta(minutes=1))
    monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: paths(root / "empty"))
    assert rc.maintainer_or_hostops_after(repo, paused)
    road.update(paused="no_progress", no_progress=3, wake_at=rc.iso(NOW + timedelta(days=1)),
                fingerprint="same", job_states={}, pr_ids=[])
    rc.write_json_atomic(rc.roadmap_path(root), road)
    monkeypatch.setattr(rc, "roadmap_job_states", lambda _root: {})
    monkeypatch.setattr(rc, "roadmap_job_ids", lambda _root: [])
    monkeypatch.setattr(rc, "roadmap_pr_ids", lambda _repo: [])
    assert rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                           submit=lambda _authority, _tasks, mid: ({"id": mid}, None),
                           now=lambda: NOW).startswith("roadmap:submitted:")


@pytest.mark.parametrize("wait", ["hostops_wait", "job_wait"])
def test_a_new_directive_wakes_a_coordinator_that_also_waits(space, monkeypatch, wait):
    root, repo = space
    paused = rc.iso(NOW)
    wait_id = "a" * 32 if wait == "hostops_wait" else "j-20261105T160000Z-aaaaaa"
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "coordinator_blocked", "authority": "L1",
                                                "paused_at": paused, wait: [wait_id]})
    relay_directive(repo, "Proceed", NOW + timedelta(minutes=1))
    monkeypatch.setattr(rc.host_ops, "load_receipt", lambda _paths, _id: (None, ""))
    assert rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                           submit=lambda *_: ({"id": "m"}, None), now=lambda: NOW).startswith("roadmap:submitted:")
    assert wait not in rc.load_roadmap(root)


def test_unreadable_ledger_does_not_wake_coordinator(space, monkeypatch):
    root, repo = space
    paused = rc.iso(NOW)
    rc.write_json_atomic(rc.roadmap_path(root), {"enabled": True, "paused": "coordinator_blocked",
                                                "paused_at": paused})

    def unreadable(_env):
        raise OSError("unreadable ledger")

    monkeypatch.setattr(rc.devctx, "read_ledger", unreadable)
    assert not rc.maintainer_or_hostops_after(repo, paused)
    assert rc.roadmap_step(root, repo, fingerprint=lambda: "same",
                           submit=lambda *_: pytest.fail("must stay paused"), now=lambda: NOW) == (
                               "roadmap:paused:coordinator_blocked")


def test_config_and_client_reject_unsafe_transport(tmp_path: Path):
    config_file = tmp_path / "slack_bot.json"
    config_file.write_text(json.dumps(CONFIG))
    config_file.chmod(0o644)
    assert rc.load_slack_bot(config_file) is None
    config_file.chmod(0o600)
    assert rc.load_slack_bot(config_file) == CONFIG
    link = tmp_path / "slack_bot_link.json"
    link.symlink_to(config_file)
    assert rc.load_slack_bot(link) is None
    class Opener:
        def __init__(self):
            self.called = False
        def open(self, _request, timeout):
            self.called = True
            raise urllib.error.HTTPError("https://slack.com/api/chat.postMessage", 302, "redirect", {}, None)
    opener = Opener()
    assert rc.slack_api("chat.postMessage", CONFIG, {}, opener=opener, base_url="https://evil.example/api/") is None
    assert not opener.called
    assert rc.slack_api("chat.postMessage", CONFIG, {}, opener=opener) is None
    assert opener.called
    assert CONFIG["bot_token"] not in json.dumps(rc.default_state())
    assert not any(isinstance(handler, rc.urllib.request.ProxyHandler) and handler.proxies
                   for handler in rc._SLACK_OPENER.handlers)
    assert any(isinstance(handler, rc._RejectRedirects) for handler in rc._SLACK_OPENER.handlers)


# ---------------------------------------------------------------------------
# The conversation (maintainer, 2026-12-22): every message gets a reply and nothing written is lost

def _message(ts: str, text: str, thread: str | None = None) -> dict:
    return {"user": "U123", "ts": ts, "text": text, **({"thread_ts": thread} if thread else {})}


def _poll(space, fake, obs, talk, minutes: int = 0) -> None:
    root, repo = space
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(minutes=minutes), api=fake.api, post=fake.post,
                            talk=talk)


def _directives(repo: Path) -> list[str]:
    return [Path(e["directive"]["path"]).read_text() for e in ro._ledger(repo) if e.get("kind") == "directive"]


def test_a_free_message_gets_a_reply_and_reaches_the_coordinator_word_for_word(space) -> None:
    _root, repo = space
    fake, obs, words = FakeSlack(), {}, "Vorrei il tubo vuoto. " * 120  # dictated messages are long
    ts = f"{NOW.timestamp() + 5:.6f}"
    fake.messages.append(_message(ts, words))
    seen: list = []

    def talk(*, history, questions):
        seen.append(history)
        return {"reply": "Intendi senza corpo interno?", "answers": [], "hand_over": True, "understood": "tubo vuoto"}
    _poll(space, fake, obs, talk)
    assert seen == [[("Maintainer", words.strip())]]
    assert fake.posts[-1]["text"] == "Intendi senza corpo interno?" and fake.posts[-1]["thread_ts"] == ts
    [text] = _directives(repo)
    assert words.strip() in text and "not the maintainer's words): tubo vuoto" in text
    env = rc.devctx.default_env(repo)
    ledger = ro._ledger(repo)
    assert rc.human_input_after(ledger, "2026-01-01T00:00:00Z", control=env.control)
    block, ids = rc.new_directives_block(ledger, delivered_ids=set(), control=env.control)
    assert words.strip() in block and "tubo vuoto" not in block.replace(words.strip(), "")
    fresh, fields = rc.session_context_block(env.control, env, ids[0])
    assert words.strip() in fresh and "tubo vuoto" not in fresh.replace(words.strip(), "")
    assert fields["directives"] == ids
    assert not rc.human_input_after(ledger, "2026-01-01T00:00:00Z", control=repo)
    _poll(space, fake, obs, talk, 1)
    assert len(seen) == 1  # answered once


def test_the_thread_goes_on_with_its_history(space) -> None:
    _root, repo = space
    fake, obs = FakeSlack(), {}
    ts, later = f"{NOW.timestamp() + 5:.6f}", f"{NOW.timestamp() + 90:.6f}"
    fake.messages.append(_message(ts, "Come va?"))
    seen: list = []

    def talk(*, history, questions):
        seen.append(history)
        return {"reply": "Bene.", "answers": [], "hand_over": False, "understood": ""}
    _poll(space, fake, obs, talk)
    fake.messages += [{"user": "UBOT", "bot_id": "B", "ts": f"{NOW.timestamp() + 30:.6f}", "text": "Bene.", "thread_ts": ts},
                      _message(later, "E la simulazione?", ts)]
    _poll(space, fake, obs, talk, 2)
    assert seen[-1] == [("JarvisOS", "Bene."), ("Maintainer", "E la simulazione?")] and _directives(repo) == []


@pytest.mark.parametrize("outcome, still_open", [
    ({"reply": "Chiaro.", "answers": "asked", "hand_over": False, "understood": ""}, False),
    ({"reply": "Ti spiego meglio.", "answers": [], "hand_over": False, "understood": ""}, True),
    (None, False),  # the model call failed: the words are recorded as the answer, as before
])
def test_a_question_closes_only_when_the_message_answers_it(space, outcome, still_open) -> None:
    root, repo = space
    q = question(repo, "Che cosa intendi per percorso completo?")  # open question: no options needed
    rc.devctx.validate_question(q["text"])
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    root_ts = obs["sent_questions"][q["id"]]
    fake.messages.append(_message(f"{float(root_ts) + 5:.6f}", "Dalla chimica al costo.", root_ts))
    if outcome:
        outcome = {**outcome, "answers": [q["id"]] if outcome["answers"] else []}
    _poll(space, fake, obs, lambda **_: outcome)
    assert bool(ro.parse_open_questions(ro._ledger(repo))) is still_open and len(fake.posts) == 2


def test_a_failed_model_call_still_records_a_free_message(space) -> None:
    _root, repo = space
    fake, obs = FakeSlack(), {}
    fake.messages.append(_message(f"{NOW.timestamp() + 5:.6f}", "Prima il prototipo."))
    _poll(space, fake, obs, lambda **_: None)
    assert "Prima il prototipo." in _directives(repo)[0] and "parola per parola" in fake.posts[-1]["text"]


def test_the_model_answer_is_parsed_and_unknown_questions_are_dropped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    talk = rc.load_sibling("slack_talk", "slack_talk.py")
    monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(tmp_path / "missing-exclusions.json"))
    pools = {"claude": rc.worker_routing.Pool("claude", {"5h": 0.9}, 0.9)}

    class Done:
        returncode = 0
        stdout = json.dumps({"result": 'Ecco:\n{"reply": " ciao ", "answers": ["L1", "X"], "hand_over": false}'})
    out = talk.converse(tmp_path, tmp_path, history=[("Maintainer", "ciao")], questions=[{"id": "L1", "prompt": "?"}], state="",
                        ask=lambda prompt, repo: talk.ask(prompt, repo, run=lambda *a, **k: Done, pools=pools))
    assert out == {"reply": "ciao", "answers": ["L1"], "hand_over": False, "understood": ""}
    Done.returncode = 1
    assert talk.ask("p", tmp_path, run=lambda *a, **k: Done, pools=pools) is None


def test_the_digest_sees_squash_merges_and_is_rewritten_safely(tmp_path: Path) -> None:
    log = "\x1e".join(f"{'a' * 40}\x1f{s}\x1f" for s in ("feat(506): empty tube (#660)", "docs(507): bubbles (#656)",
                                                         "fix(jobs): lost job (#657)", "direct push")) + "\x1e"
    found = ro.merges_since(tmp_path, "2026-12-22T00:00:00Z", run=lambda *a, **k: (0, log))
    assert [(m.pr, m.branch) for m in found] == [("657", "impl/squash"), ("656", "spec/507-squash"), ("660", "impl/506-squash")]
    fixed = "*JarvisOS — aggiornamento*\n*Fatto:*\n  • una correzione\n*Serve il tuo intervento:* no."
    good = ro.readable_update(lambda _f: "Ora puoi simulare un tubo vuoto.", fixed, None, None)
    assert good == "*JarvisOS — aggiornamento*\nOra puoi simulare un tubo vuoto.\n*Serve il tuo intervento:* no."
    assert ro.readable_update(lambda _f: "Fusa la PR #660.", fixed, None, None) is None
    assert ro.readable_update(lambda _f: None, fixed, None, None) is None


FAKE_KEY = "xoxb-" + "1234567890-" * 3 + "abcdefghijkl"


def test_a_secret_in_a_thread_does_not_block_the_messages_after_it(space) -> None:
    _root, repo = space
    fake, obs = FakeSlack(), {}
    ts = f"{NOW.timestamp() + 5:.6f}"
    fake.messages.append(_message(ts, f"la chiave e' {FAKE_KEY}"))
    seen: list = []

    def talk(*, history, questions):
        seen.append(history)
        return {"reply": "Ok.", "answers": [], "hand_over": True, "understood": f"key {FAKE_KEY}"}
    _poll(space, fake, obs, talk)
    assert seen == [] and "non l'ho registrato" in fake.posts[-1]["text"]
    fake.messages.append(_message(f"{NOW.timestamp() + 60:.6f}", "Prima il prototipo.", ts))
    _poll(space, fake, obs, talk, 2)
    [text] = _directives(repo)
    assert "Prima il prototipo." in text and FAKE_KEY not in text + json.dumps(seen)


@pytest.mark.parametrize("reply, posted", [
    ("Ciao <!channel>\n\nvedi https://example.com/x", "Ciao &lt;!channel&gt;\n\nvedi [link]"),
    (f"La chiave: {FAKE_KEY}", "Ricevuto. L'ho passato al coordinatore parola per parola."),
])
def test_the_model_reply_is_scrubbed_like_every_other_message(space, reply, posted) -> None:
    fake = FakeSlack()
    fake.messages.append(_message(f"{NOW.timestamp() + 5:.6f}", "Come va?"))
    _poll(space, fake, {}, lambda **_: {"reply": reply, "answers": [], "hand_over": True, "understood": ""})
    assert fake.posts[-1]["text"] == posted


def test_a_crash_a_backlog_and_a_voice_note(space) -> None:
    _root, repo = space
    fake, obs = FakeSlack(), {}

    def crash(**_):
        raise TypeError("unhashable")
    fake.messages += [_message(f"{NOW.timestamp() + i:.6f}", f"messaggio {i}") for i in range(1, 5)]
    _poll(space, fake, obs, crash)
    assert len(_directives(repo)) == 3  # bounded per poll, none lost
    _poll(space, fake, obs, crash, 1)
    assert len(_directives(repo)) == 4
    fake.messages.append({**_message(f"{NOW.timestamp() + 70:.6f}", ""), "subtype": "file_share", "files": [{}]})
    _poll(space, fake, obs, crash, 2)
    assert "a parole" in fake.posts[-1]["text"]


def test_a_busy_roadmap_retries_without_a_second_directive(space, monkeypatch) -> None:
    _root, repo = space
    q = question(repo, "Che cosa intendi?")
    fake, obs = FakeSlack(), {}
    deliver(repo, fake, obs)
    root_ts = obs["sent_questions"][q["id"]]
    fake.messages.append(_message(f"{float(root_ts) + 5:.6f}", "Tutto il percorso.", root_ts))
    real = ro.record_answer
    monkeypatch.setattr(ro, "record_answer", lambda *a, **k: {"state": "refused", "reason": "roadmap_busy"})

    def talk(**_):
        return {"reply": "Chiaro.", "answers": [q["id"]], "hand_over": True, "understood": ""}
    _poll(space, fake, obs, talk)
    assert _directives(repo) == []
    monkeypatch.setattr(ro, "record_answer", real)
    _poll(space, fake, obs, talk, 1)
    assert len(_directives(repo)) == 1 and not ro.parse_open_questions(ro._ledger(repo))


def test_the_rewritten_digest_keeps_the_fixed_tail_and_survives_a_crash() -> None:
    fixed = "*Testa*\n*Fatto:*\n*Serve il tuo intervento:* no.\n*Registro richieste:*\n  • una voce"
    long = ro.readable_update(lambda _f: "\n".join(["parola " * 50] * 40), fixed, None, None)
    assert long.endswith("no.\n*Registro richieste:*\n  • una voce")

    def crash(_facts):
        raise OSError
    assert ro.readable_update(crash, fixed, None, None) is None


def test_a_hung_model_call_ends_at_its_timeout(tmp_path: Path) -> None:
    talk = rc.load_sibling("slack_talk", "slack_talk.py")
    started = datetime.now(UTC)
    with pytest.raises(talk.subprocess.TimeoutExpired):
        talk._bounded(["sh", "-c", "sleep 30 & sleep 30"], input="", timeout=0.3, env={"PATH": "/usr/bin:/bin"})
    assert datetime.now(UTC) - started < timedelta(seconds=5)


def test_long_conversational_reply_splits_losslessly_at_4000_chars(space) -> None:
    assert rc.SLACK_POST_MESSAGE_LIMIT == 4_000
    fake, obs = FakeSlack(), {}
    ts = f"{NOW.timestamp() + 5:.6f}"
    paragraph = "Dettaglio tecnico italiano con accenti èàòù " * 60
    unbroken = "Z" * 4_500
    reply = f"{paragraph.strip()}\n\n{paragraph.strip()}\n{unbroken}\nFine."
    fake.messages.append(_message(ts, "Spiegami tutto nel dettaglio."))
    _poll(space, fake, obs, lambda **_: {"reply": reply, "answers": [], "hand_over": False, "understood": ""})
    assert len(fake.posts) >= 3
    assert all(p["thread_ts"] == ts for p in fake.posts)
    assert all(1 <= len(p["text"]) <= rc.SLACK_POST_MESSAGE_LIMIT for p in fake.posts)
    assert "".join(p["text"] for p in fake.posts) == reply
    assert obs.get("slack_pending_confirmations", []) == []

    # Exact boundary: 4000 stays in one post, 4001 splits into two.
    fake2 = FakeSlack()
    fake2.messages.append(_message(f"{NOW.timestamp() + 60:.6f}", "esatto"))
    _poll(space, fake2, {}, lambda **_: {"reply": "a" * 4_000, "answers": [], "hand_over": False, "understood": ""})
    assert len(fake2.posts) == 1 and fake2.posts[0]["text"] == "a" * 4_000
    fake3 = FakeSlack()
    fake3.messages.append(_message(f"{NOW.timestamp() + 90:.6f}", "oltre"))
    _poll(space, fake3, {}, lambda **_: {"reply": "a" * 4_001, "answers": [], "hand_over": False, "understood": ""})
    assert len(fake3.posts) == 2 and "".join(p["text"] for p in fake3.posts) == "a" * 4_001
    assert all(len(p["text"]) <= rc.SLACK_POST_MESSAGE_LIMIT for p in fake3.posts)


def test_long_conversational_reply_scrubs_before_splitting(space) -> None:
    # A secret past character 4000 replaces the entire reply: no earlier chunk leaks.
    fake, obs = FakeSlack(), {}
    ts = f"{NOW.timestamp() + 5:.6f}"
    leaky = ("parola " * 700).strip() + f"\nsegreto {FAKE_KEY}"
    fake.messages.append(_message(ts, "Dimmi."))
    _poll(space, fake, obs, lambda **_: {"reply": leaky, "answers": [], "hand_over": False, "understood": ""})
    assert [p["text"] for p in fake.posts] == ["Ricevuto. L'ho passato al coordinatore parola per parola."]
    assert FAKE_KEY not in json.dumps(fake.posts) and FAKE_KEY not in json.dumps(obs)

    # Escaping/redaction expands across the 4000-char boundary BEFORE splitting.
    fake2, obs2 = FakeSlack(), {}
    ts2 = f"{NOW.timestamp() + 60:.6f}"
    raw_line = ("a" * 3_990) + " <!channel> " + ("b" * 30) + " https://example.com/path"
    expected = ("a" * 3_990) + " &lt;!channel&gt; " + ("b" * 30) + " [link]"
    fake2.messages.append(_message(ts2, "Avvisa."))
    _poll(space, fake2, obs2, lambda **_: {"reply": raw_line, "answers": [], "hand_over": False, "understood": ""})
    assert len(fake2.posts) == 2
    assert all(len(p["text"]) <= rc.SLACK_POST_MESSAGE_LIMIT for p in fake2.posts)
    joined = "".join(p["text"] for p in fake2.posts)
    assert joined == expected
    assert "<!channel>" not in joined and "https://example.com" not in joined


def test_long_reply_partial_failure_preserves_sent_parts_and_completes_in_order(space) -> None:
    root, repo = space
    fake, obs = FakeSlack(), {}
    ts = f"{NOW.timestamp() + 5:.6f}"
    reply = "\n".join([f"Parte {i}: " + ("testo " * 550).strip() for i in range(1, 4)])
    expected_parts = rc._reply_parts(reply)
    assert len(expected_parts) == 3
    fake.messages.append(_message(ts, "Lungo."))

    sent: list[str] = []
    fail_on: set[int] = {1}  # fail part index 1 (second part) on poll 1

    def partial_post(config, text, *, thread_ts=None, api=None):
        idx = expected_parts.index(text)
        if idx in fail_on:
            return None
        sent.append(text)
        return fake.post(config, text, thread_ts=thread_ts, api=api)

    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=partial_post,
                            talk=lambda **_: {"reply": reply, "answers": [], "hand_over": False, "understood": ""})
    assert sent == expected_parts[:1]
    assert obs["slack_pending_confirmations"][0]["parts"] == expected_parts[1:]

    obs = json.loads(json.dumps(obs))
    fail_on = {2}  # part 2 succeeds, part 3 fails
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(minutes=1), api=fake.api, post=partial_post,
                            talk=lambda **_: pytest.fail("must not rerun talk"))
    assert sent == expected_parts[:2]
    assert obs["slack_pending_confirmations"][0]["parts"] == expected_parts[2:]

    obs = json.loads(json.dumps(obs))
    fail_on = set()
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(hours=30), api=fake.api, post=partial_post,
                            talk=lambda **_: pytest.fail("must not rerun talk"))
    assert sent == expected_parts
    assert "".join(p["text"] for p in fake.posts) == reply
    assert obs["slack_pending_confirmations"] == []


def test_thread_order_preserved_under_retries_without_starving_other_threads(space) -> None:
    root, repo = space
    fake, obs = FakeSlack(), {}
    ts_a = f"{NOW.timestamp() + 5:.6f}"
    ts_b = f"{NOW.timestamp() + 6:.6f}"
    reply_a1 = "\n".join([f"A{i}: " + ("alfa " * 700).strip() for i in range(1, 4)])
    parts_a1 = rc._reply_parts(reply_a1)
    assert len(parts_a1) == 3
    fake.messages.append(_message(ts_a, "Prima domanda in A"))
    block_a_tail = True

    def post_fn(config, text, *, thread_ts=None, api=None):
        if block_a_tail and thread_ts == ts_a and text == parts_a1[1]:
            return None
        return fake.post(config, text, thread_ts=thread_ts, api=api)

    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=post_fn,
                            talk=lambda **_: {"reply": reply_a1, "answers": [], "hand_over": False, "understood": ""})
    assert [p["text"] for p in fake.posts if p["thread_ts"] == ts_a] == [parts_a1[0]]

    # A second reply in thread A must queue behind A1's unsent tail, while thread B proceeds immediately.
    fake.messages.append(_message(f"{NOW.timestamp() + 40:.6f}", "Seconda domanda in A", ts_a))
    fake.messages.append(_message(ts_b, "Domanda in B"))
    obs = json.loads(json.dumps(obs))
    rc.poll_slack_questions(
        obs, CONFIG, root, repo, ro, NOW + timedelta(minutes=1), api=fake.api, post=post_fn,
        talk=lambda *, history, **_: {
            "reply": "A-seconda" if any("Seconda" in t for _, t in history) else "B-prima",
            "answers": [], "hand_over": False, "understood": "",
        },
    )
    assert [p["text"] for p in fake.posts if p["thread_ts"] == ts_b] == ["B-prima"]
    assert [p["text"] for p in fake.posts if p["thread_ts"] == ts_a] == [parts_a1[0]]
    assert len(obs["slack_pending_confirmations"]) == 2
    assert obs["slack_pending_confirmations"][1]["attempts"] == 0

    block_a_tail = False
    obs = json.loads(json.dumps(obs))
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(minutes=2), api=fake.api, post=post_fn,
                            talk=lambda **_: pytest.fail("must not rerun talk"))
    assert [p["text"] for p in fake.posts if p["thread_ts"] == ts_a] == [*parts_a1, "A-seconda"]
    assert [p["text"] for p in fake.posts if p["thread_ts"] == ts_b] == ["B-prima"]
    assert obs["slack_pending_confirmations"] == []


def test_pending_confirmations_preserve_legacy_data_and_never_evict_or_expire(space) -> None:
    root, repo = space
    fake, obs = FakeSlack(), {}
    old_ts = rc.iso(NOW - timedelta(days=10))
    legacy_long = ("L1 " + "parola " * 600).strip() + "\n" + ("L2 " + "coda " * 600).strip()
    legacy_parts = rc._reply_parts(legacy_long)
    assert len(legacy_parts) >= 2

    seeded = [
        {"qid": "L20261001000000-aaaa", "thread_ts": "900.000001", "attempts": 9, "first_failed_at": old_ts},
        {"thread_ts": "900.000002", "attempts": 7, "first_failed_at": "not-a-timestamp", "text": "vecchio invalido"},
        {"thread_ts": "900.000003", "attempts": 6, "first_failed_at": old_ts, "text": legacy_long},
    ] + [{"thread_ts": f"900.{i:06d}", "attempts": 8, "first_failed_at": old_ts, "text": f"p-{i}"} for i in range(4, 102)]
    obs["slack_pending_confirmations"] = seeded

    fake.messages.append(_message(f"{NOW.timestamp() + 5:.6f}", "Nuovo."))
    mode = "fail_second_legacy_part"

    def post_fn(config, text, *, thread_ts=None, api=None):
        if mode == "fail_second_legacy_part" and (thread_ts == "900.000003" and text != legacy_parts[0]):
            return None
        if mode == "fail_second_legacy_part" and thread_ts != "900.000003":
            return None
        return fake.post(config, text, thread_ts=thread_ts, api=api)

    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW, api=fake.api, post=post_fn,
                            talk=lambda **_: {"reply": "nuova-risposta", "answers": [], "hand_over": False, "understood": ""})
    assert len(obs["slack_pending_confirmations"]) == 102  # 101 seeded + 1 new reply, zero count eviction
    by_thread = {item["thread_ts"]: item for item in obs["slack_pending_confirmations"]}
    assert by_thread["900.000001"]["qid"] == "L20261001000000-aaaa"
    assert by_thread["900.000002"]["text"] == "vecchio invalido"
    assert by_thread["900.000003"]["parts"] == legacy_parts[1:]
    assert "text" not in by_thread["900.000003"]

    mode = "ok"
    obs = json.loads(json.dumps(obs))
    rc.poll_slack_questions(obs, CONFIG, root, repo, ro, NOW + timedelta(days=2), api=fake.api, post=post_fn,
                            talk=lambda **_: pytest.fail("must not rerun talk"))
    assert obs["slack_pending_confirmations"] == []
    delivered: dict[str, list[str]] = {}
    for post in fake.posts:
        delivered.setdefault(post["thread_ts"], []).append(post["text"])
    assert delivered["900.000001"] == ["Ricevuto, l'ho registrato come tua risposta."]
    assert delivered["900.000002"] == ["vecchio invalido"]
    assert "".join(delivered["900.000003"]) == legacy_long
    assert delivered["900.000003"] == legacy_parts  # part 1 was never re-sent
    for i in range(4, 102):
        assert delivered[f"900.{i:06d}"] == [f"p-{i}"]
    assert delivered[f"{NOW.timestamp() + 5:.6f}"] == ["nuova-risposta"]
