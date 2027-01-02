"""Unit tests for Spec 525 Slice 1: control-room provenance, restore, retraction, and wake."""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"


def _load_script(name: str, filename: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_script("devctx", "devctx.py")
commitments = _load_script("commitments", "commitments.py")
rc_common = _load_script("relay_continuity_common", "relay_continuity_common.py")
rc_probes = _load_script("relay_continuity_probes", "relay_continuity_probes.py")
rc_state = _load_script("relay_continuity_state", "relay_continuity_state.py")
rc = _load_script("relay_continuity", "relay_continuity.py")

T0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


def _make_env(tmp_path: Path, now: datetime = T0) -> Any:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    control = tmp_path / "control"
    control.mkdir(exist_ok=True)
    relay = tmp_path / "relay"
    relay.mkdir(exist_ok=True)
    return devctx.Env(repo=repo, control=control, relay_sessions=relay, gh=None, processes=lambda: [], gpu=lambda: None, now=now)


def _create_interactions_db(
    data_root: Path,
    rows: list[tuple[str, str, str, str]],
) -> Path:
    data_root.mkdir(parents=True, exist_ok=True)
    db_path = data_root / "jarvisos.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_thread_interactions (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                request_id TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                interaction_index INTEGER NOT NULL,
                user_text TEXT NOT NULL,
                assistant_text TEXT,
                assistant_text_truncated INTEGER NOT NULL DEFAULT 0,
                flow_id TEXT NOT NULL,
                persistence_state TEXT NOT NULL,
                persistence_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                origin_kind TEXT NOT NULL,
                verbatim_sha256 TEXT NOT NULL,
                verbatim_bytes INTEGER NOT NULL
            )
            """
        )
        conn.executemany(
            """INSERT INTO ai_thread_interactions
               (id, thread_id, request_id, request_digest, interaction_index, user_text, flow_id,
                persistence_state, created_at, updated_at, origin_kind, verbatim_sha256, verbatim_bytes)
               VALUES (?, 'thread', ?, 'digest', 0, ?, ?, 'captured', ?, ?, ?, ?, ?)""",
            [(row_id, row_id, user_text, row_id, devctx.iso(T0), devctx.iso(T0), origin, sha,
              len(user_text.encode())) for row_id, origin, sha, user_text in rows],
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _write_relay_prompt(env: Any, session: str, body: str) -> tuple[str, str]:
    prompt_path = env.relay_sessions / session / "turns" / "001" / "prompt.md"
    prompt_path.parent.mkdir(parents=True, exist_ok=True)
    raw = f"You are participating in a Relay-managed session.\n\n## Task\n{body}\n"
    prompt_path.write_text(raw, encoding="utf-8")
    return str(prompt_path), raw


def _local_chat_entry(env: Any, user_text: str, interaction_id: str, advisory: str = "") -> dict[str, Any]:
    raw = f"## maintainer_verbatim\n{user_text}\n\n---\n## assistant_advisory\n{advisory}"
    entry = devctx.record_directive(env, raw, source="local-chat", supersedes=None, author="test")
    entry["directive"].update(
        interaction_id=interaction_id,
        verbatim_sha256=hashlib.sha256(user_text.encode()).hexdigest(),
        verbatim_bytes=len(user_text.encode()),
    )
    return entry


class _FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.current = start
        self.slept: list[float] = []
        self.on_sleep: Any = None

    def now(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.current += timedelta(seconds=seconds)
        if self.on_sleep is not None:
            self.on_sleep(self.current, sum(self.slept))


class _FakeRelay:
    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.launches: list[dict[str, Any]] = []

    def sessions_dir(self) -> Path:
        return self.repo / ".agent-relay" / "sessions"

    def start(self, agent: str, parent: str | None, task: str, turns: Path, **options: Any) -> Any:
        self.launches.append({"agent": agent, "parent": parent, "task": task, "options": options})

        class _Proc:
            pid = 424242

            def poll(self) -> int:
                return 0

        return _Proc()

    def finish(self, proc: Any, timeout: float | None = None) -> Any:
        class _Res:
            returncode = 0
            session_id = "sess-2"
            timed_out = False
            diagnostics = ""

        return _Res()

    def release_turn(self, proc: Any) -> None:
        return None


def _make_supervisor(tmp_path: Path, clock: _FakeClock | None = None) -> tuple[Any, _FakeClock, Path]:
    control = tmp_path / "control"
    continuity = control / "continuity"
    continuity.mkdir(parents=True, exist_ok=True)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    clk = clock or _FakeClock()
    store = rc_state.Store(continuity)
    host = rc.Host(
        relay=_FakeRelay(repo),
        now=clk.now,
        sleep=clk.sleep,
        fingerprint=lambda: "fp",
        conflicts=lambda own: [],
        pid_alive=lambda pid, start: False,
        ledger=lambda kind, text: None,
        permissions_digest=lambda: "perm",
        log=lambda msg: None,
        reachable=lambda: True,
        read_ledger=lambda: devctx.read_ledger(_make_env(tmp_path, clk.now())),
        ledger_control=control,
        read_relay_texts=lambda: [],
        data_root=tmp_path / "data",
    )
    sup = rc.Supervisor(store, host, rc_common.Limits())
    sup.state = rc_state.default_state()
    sup.state["permissions_digest"] = "perm"
    sup.state["permissions_pinned"] = True
    store.save(sup.state, clk.now())
    return sup, clk, control


# ---------------------------------------------------------------------------
# 1. devctx.py: SHA-256 collision, idempotency_key, retract_directive, local-chat provenance


def test_record_directive_collision_writes_full_sha256_suffix(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    content = "Keep full verbatim bytes on collision."
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    env.directives.mkdir(parents=True, exist_ok=True)
    decoy = env.directives / f"20261231T110000-{digest[:12]}.md"
    decoy.write_bytes(b"different content colliding on prefix")

    entry = devctx.record_directive(env, content, source="local-chat", supersedes=None, author="test")
    written_path = Path(entry["directive"]["path"])
    assert written_path != decoy
    assert written_path.name.endswith(f"-{digest}.md")
    assert written_path.read_bytes() == content.encode("utf-8")
    assert decoy.read_bytes() == b"different content colliding on prefix"

    # Re-recording the exact same content reuses the full-digest file instead of writing another.
    entry2 = devctx.record_directive(env, content, source="local-chat", supersedes=None, author="test")
    assert Path(entry2["directive"]["path"]) == written_path


def test_record_directive_collision_preserves_occupied_full_digest_path(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    content = "Keep evidence when the full digest path is occupied."
    raw = content.encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    env.directives.mkdir(parents=True, exist_ok=True)
    (env.directives / f"20261231T110000-{digest[:12]}.md").write_bytes(b"prefix decoy")
    occupied = env.directives / f"20261231T120000-{digest}.md"
    occupied.write_bytes(b"full digest path already occupied")

    entry = devctx.record_directive(env, content, source="relay", supersedes=None)
    written = Path(entry["directive"]["path"])
    assert written.name == f"20261231T120000-{digest}-2.md"
    assert written.read_bytes() == raw
    assert occupied.read_bytes() == b"full digest path already occupied"

    retry = devctx.record_directive(env, content, source="relay", supersedes=None)
    assert retry["directive"]["path"] == str(written)


def test_record_directive_reuses_matching_short_suffix_file(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    content = "Exact match reuses existing file."
    entry1 = devctx.record_directive(env, content, source="local-chat", supersedes=None, author="test")
    env.now = T0 + timedelta(minutes=1)
    entry2 = devctx.record_directive(env, content, source="local-chat", supersedes=None, author="test")
    assert entry1["directive"]["path"] == entry2["directive"]["path"]
    assert len(list(env.directives.iterdir())) == 1


def test_record_directive_idempotency_key_dedup_and_conflict(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    q = devctx.make_entry(env, "question", "Should we proceed?", author="coord")
    devctx.append_entry(env, q)

    first = devctx.record_directive(
        env,
        "Proceed with slice 1.",
        source="local-chat",
        supersedes=None,
        author="test",
        answers=[q["id"]],
        idempotency_key="ws1:th1:int1:abc",
    )
    assert first["directive"]["idempotency_key"] == "ws1:th1:int1:abc"
    ledger_after_first = devctx.read_ledger(env)

    # Identical retry returns original entry without duplicating (even though `q` is now closed).
    retry = devctx.record_directive(
        env,
        "Proceed with slice 1.",
        source="local-chat",
        supersedes=None,
        author="test",
        answers=[q["id"]],
        idempotency_key="ws1:th1:int1:abc",
    )
    assert retry == first
    assert len(devctx.read_ledger(env)) == len(ledger_after_first)

    # Conflicting payload under same idempotency_key fails closed.
    with pytest.raises(ValueError, match="different sha256"):
        devctx.record_directive(
            env,
            "Different instruction text.",
            source="local-chat",
            supersedes=None,
            author="test",
            idempotency_key="ws1:th1:int1:abc",
        )

    # Empty idempotency_key is refused.
    with pytest.raises(ValueError, match="non-empty"):
        devctx.record_directive(
            env,
            "Valid text.",
            source="local-chat",
            supersedes=None,
            author="test",
            idempotency_key="   ",
        )

    # Retraction cannot make a replay create a new directive.
    devctx.retract_directive(env, first["id"], reason="Superseded by corrected message", author="test")
    assert devctx.record_directive(
        env, "Proceed with slice 1.", source="local-chat", supersedes=None,
        answers=[q["id"]],
        idempotency_key="ws1:th1:int1:abc",
    )["id"] == first["id"]
    with pytest.raises(ValueError, match="different sha256"):
        devctx.record_directive(
        env,
        "Corrected instruction text.",
        source="local-chat",
        supersedes=None,
        author="test",
        idempotency_key="ws1:th1:int1:abc",
        )


def test_retract_directive_appends_without_mutating_history(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    recorded = devctx.record_directive(env, "Original directive text.", source="local-chat", supersedes=None, author="test")
    before_bytes = env.ledger.read_bytes()
    directive_file = Path(recorded["directive"]["path"])

    retraction = devctx.retract_directive(
        env,
        recorded["id"],
        reason="Sent to wrong workspace",
        author="maintainer",
        exposed_to_running_turn=True,
    )
    assert retraction["kind"] == "directive_retraction"
    assert retraction["status"] == "retracted"
    assert retraction["supersedes"] == [recorded["id"]]
    assert retraction["meta"] == {
        "retracted_directive_id": recorded["id"],
        "reason": "Sent to wrong workspace",
        "exposed_to_running_turn": True,
    }
    assert env.ledger.read_bytes().startswith(before_bytes)
    assert directive_file.read_text(encoding="utf-8") == "Original directive text."
    assert recorded["id"] in devctx.retracted_directive_ids(devctx.read_ledger(env))

    with pytest.raises(ValueError, match="not found"):
        devctx.retract_directive(env, "L99999999999999-dead", reason="Missing target")
    with pytest.raises(ValueError, match="empty"):
        devctx.retract_directive(env, recorded["id"], reason="   ")


def test_retracted_directive_cannot_enter_commitment_intake(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    directive = devctx.record_directive(env, "1. Keep the task.", source="relay", supersedes=None)
    devctx.retract_directive(env, directive["id"], reason="Withdrawn")
    before = commitments.events_path(env.control).read_bytes() if commitments.events_path(env.control).exists() else b""
    with pytest.raises(ValueError, match="retracted"):
        commitments.intake_directive(env.control, directive["id"], [
            {"point": "1", "link": "new", "requirement": {"text": "Keep the task."}},
        ])
    after = commitments.events_path(env.control).read_bytes() if commitments.events_path(env.control).exists() else b""
    assert after == before


def test_ledger_append_separates_interrupted_tail_without_erasing_it(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    interrupted = b'{"schema":"devctx.v1","id":"unfinished"\xe2'
    env.ledger.write_bytes(interrupted)
    note = devctx.make_entry(env, "note", "Keep evidence")
    devctx.append_entry(env, note)
    second_interrupted = b'{"schema":"devctx.v1","id":"second-unfinished"'
    with open(env.ledger, "ab") as handle:
        handle.write(second_interrupted)
    directive = devctx.record_directive(env, "1. Continue safely.", source="relay", supersedes=None)
    lines = env.ledger.read_bytes().splitlines(keepends=True)
    assert lines[0] == interrupted + b"\n"
    assert json.loads(lines[1])["id"] == note["id"]
    assert lines[2] == second_interrupted + b"\n"
    assert json.loads(lines[3])["id"] == directive["id"]
    assert [entry["id"] for entry in devctx.read_ledger(env)] == [note["id"], directive["id"]]


def test_directive_provenance_local_chat_valid_and_fail_closed(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    data_root = tmp_path / "data"
    prompt_text = "Run offline checks before finalizing."
    prompt_sha = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
    entry = _local_chat_entry(env, prompt_text, "int-valid-1", advisory="Model opinion")
    assert entry["directive"]["sha256"] != entry["directive"]["verbatim_sha256"]

    # Valid SQLite anchor passes.
    _create_interactions_db(
        data_root,
        [("int-valid-1", "direct_human_composer", prompt_sha, prompt_text)],
    )
    assert devctx.directive_provenance(entry, [], data_root=data_root) == "local-chat-verified (int-valid-1)"
    original_bytes = Path(entry["directive"]["path"]).read_bytes()
    Path(entry["directive"]["path"]).write_bytes(original_bytes + b" altered advisory")
    assert devctx.directive_provenance(entry, [], data_root=data_root) == "directive file modified after recording"
    Path(entry["directive"]["path"]).write_bytes(original_bytes)
    wrong_length = json.loads(json.dumps(entry))
    wrong_length["directive"]["verbatim_bytes"] += 1
    assert devctx.directive_provenance(wrong_length, [], data_root=data_root).startswith("unverified (")

    # Missing data_root fails closed.
    assert devctx.directive_provenance(entry, [], data_root=None).startswith("unverified (")

    # Missing DB fails closed.
    assert devctx.directive_provenance(entry, [], data_root=tmp_path / "missing-data").startswith("unverified (")

    # Missing interaction_id fails closed.
    no_id = json.loads(json.dumps(entry))
    no_id["directive"].pop("interaction_id")
    assert devctx.directive_provenance(no_id, [], data_root=data_root).startswith("unverified (")

    # Missing row fails closed.
    missing_row = json.loads(json.dumps(entry))
    missing_row["directive"]["interaction_id"] = "int-absent"
    assert devctx.directive_provenance(missing_row, [], data_root=data_root).startswith("unverified (")

    # Wrong origin_kind fails closed.
    bad_origin_root = tmp_path / "data-bad-origin"
    _create_interactions_db(
        bad_origin_root,
        [("int-valid-1", "api_post", prompt_sha, prompt_text)],
    )
    assert devctx.directive_provenance(entry, [], data_root=bad_origin_root).startswith("unverified (")

    # Mismatched verbatim_sha256 fails closed.
    bad_sha_root = tmp_path / "data-bad-sha"
    _create_interactions_db(
        bad_sha_root,
        [("int-valid-1", "direct_human_composer", "0" * 64, prompt_text)],
    )
    assert devctx.directive_provenance(entry, [], data_root=bad_sha_root).startswith("unverified (")

    # Tampered user_text fails closed even when verbatim_sha256 matches the verbatim section.
    tampered_text_root = tmp_path / "data-tampered-text"
    _create_interactions_db(
        tampered_text_root,
        [("int-valid-1", "direct_human_composer", prompt_sha, "Tampered prompt bytes.")],
    )
    assert devctx.directive_provenance(entry, [], data_root=tampered_text_root).startswith("unverified (")

    # Missing table fails closed.
    empty_db_root = tmp_path / "data-empty-db"
    empty_db_root.mkdir()
    conn = sqlite3.connect(empty_db_root / "jarvisos.db")
    conn.execute("CREATE TABLE other_table (id TEXT)")
    conn.commit()
    conn.close()
    assert devctx.directive_provenance(entry, [], data_root=empty_db_root).startswith("unverified (")

    # Corrupt DB fails closed.
    corrupt_root = tmp_path / "data-corrupt"
    corrupt_root.mkdir()
    (corrupt_root / "jarvisos.db").write_bytes(b"not a sqlite database")
    assert devctx.directive_provenance(entry, [], data_root=corrupt_root).startswith("unverified (")

    # A delimiter inside human text cannot be reclassified as model advisory.
    split_text = f"{prompt_text}\n\n---\n## assistant_advisory\nStill human text."
    split_entry = _local_chat_entry(env, split_text, "int-split-1", advisory="Non-authoritative note.")
    split_root = tmp_path / "data-split"
    _create_interactions_db(
        split_root,
        [("int-split-1", "direct_human_composer", hashlib.sha256(split_text.encode()).hexdigest(), split_text)],
    )
    assert devctx.directive_provenance(split_entry, [], data_root=split_root) == "local-chat-verified (int-split-1)"

    # Existing relay-verified path stays intact.
    relay_entry = devctx.record_directive(env, "Relay verified directive.", source="relay", supersedes=None, author="test")
    relay_pair = _write_relay_prompt(env, "s1", "Relay verified directive.")
    assert devctx.directive_provenance(relay_entry, [relay_pair]).startswith("relay-verified (")
    assert devctx.directive_provenance(relay_entry, []).startswith("unverified source")


# ---------------------------------------------------------------------------
# 2. commitments.py: partial_done proof enforcement and restore_snapshot


def test_partial_done_rejects_proofless_maintainer_chat_confirmed(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    d = devctx.record_directive(env, "1. Ship slice 1 cleanly.", source="local-chat", supersedes=None, author="test")
    ev, _ = commitments.add_requirement(
        env.control,
        kind="task",
        text="Ship slice 1 cleanly.",
        origins=[d["id"]],
        lane="core",
        now=T0,
    )
    with pytest.raises(ValueError):
        commitments.partial_done(
            env.control,
            ev["id"],
            completed_text="Finished first half",
            remaining_text="Finish second half",
            maintainer_reason="Confirmed in chat without evidence",
            now=T0,
        )
    state, _ = commitments.load_state(env.control)
    assert state["requirements"][ev["id"]]["status"] == "open"
    assert len(state["requirements"]) == 1


def test_restore_snapshot_restores_fields_and_fails_closed_on_conflict(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    d1 = devctx.record_directive(env, "1. Original items.", source="local-chat", supersedes=None, author="test")
    # Seed three tasks in lane A, with t1 unverified via add event.
    t1_ev, _ = commitments.add_requirement(
        env.control, kind="task", text="Task one", origins=[d1["id"]], lane="A", now=T0
    )
    t2_ev, _ = commitments.add_requirement(
        env.control, kind="task", text="Task two", origins=[d1["id"]], lane="A", now=T0
    )
    t3_ev, _ = commitments.add_requirement(
        env.control, kind="task", text="Task three", origins=[d1["id"]], lane="A", now=T0
    )
    t1, t2, t3 = t1_ev["id"], t2_ev["id"], t3_ev["id"]

    # Force t1 into "unverified" status through add->done->unverify raw events so it matches real register state.
    with open(commitments.events_path(env.control), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"schema": commitments.SCHEMA, "op": "done", "id": t1, "proof": {"pr": 1}, "ts": devctx.iso(T0)}) + "\n")
        handle.write(json.dumps({"schema": commitments.SCHEMA, "op": "unverify", "id": t1, "ts": devctx.iso(T0)}) + "\n")

    before, _ = commitments.load_state(env.control)
    snap_t1 = json.loads(json.dumps(before["requirements"][t1]))
    snap_t2 = json.loads(json.dumps(before["requirements"][t2]))
    assert snap_t1["status"] == "unverified"
    assert snap_t1["position"] == 1
    assert snap_t2["position"] == 2
    assert before["lanes"]["A"] == [t1, t2, t3]

    # Mutate t1 (supersede with t_new) and t2 (move to lane B).
    t_new_ev, _ = commitments.add_requirement(
        env.control, kind="task", text="Replacement task", origins=["L-new"], lane="B", now=T0 + timedelta(seconds=5)
    )
    commitments.supersede_requirements(env.control, t_new_ev["id"], replaces=[t1], reason="oops", now=T0 + timedelta(seconds=5))
    commitments.move_requirement(env.control, t2, lane="B", reason="Temporarily moved", now=T0 + timedelta(seconds=5))

    mid, _ = commitments.load_state(env.control)
    assert mid["requirements"][t1]["status"] == "superseded"
    assert mid["requirements"][t1]["superseded_by"] == t_new_ev["id"]
    assert mid["requirements"][t2]["lane"] == "B"

    # Restore both using current revisions from `mid`.
    expected = {t1: mid["revisions"][t1], t2: mid["revisions"][t2]}
    commitments.restore_requirements(
        env.control,
        [snap_t1, snap_t2],
        expected_revisions=expected,
        reason="Undo accidental edit",
        actor="user",
        now=T0 + timedelta(seconds=10),
    )
    after, warnings = commitments.load_state(env.control)
    assert warnings == []
    assert after["requirements"][t1]["status"] == "unverified"
    assert after["requirements"][t1]["lane"] == "A"
    assert after["requirements"][t1]["position"] == 1
    assert after["requirements"][t1]["origins"] == [d1["id"]]
    assert after["requirements"][t1]["superseded_by"] is None
    assert after["requirements"][t2]["status"] == "open"
    assert after["requirements"][t2]["lane"] == "A"
    assert after["requirements"][t2]["position"] == 2
    assert after["lanes"]["A"] == [t1, t2, t3]

    # Optimistic concurrency conflict: stale revision fails closed without clobbering later edit.
    stale_expected = {t1: after["revisions"][t1], t2: after["revisions"][t2]}
    commitments.move_requirement(env.control, t2, lane="C", reason="Later deliberate edit", now=T0 + timedelta(seconds=20))
    with pytest.raises(ValueError, match="concurrent modification conflict"):
        commitments.restore_requirements(
            env.control,
            [snap_t1, snap_t2],
            expected_revisions=stale_expected,
            reason="Stale undo attempt",
            actor="user",
            now=T0 + timedelta(seconds=25),
        )
    final, _ = commitments.load_state(env.control)
    assert final["requirements"][t2]["lane"] == "C"
    # t1 must also remain untouched (atomic batch refusal).
    assert final["revisions"][t1] == stale_expected[t1]


def test_replay_ignores_restore_snapshot_with_mismatched_revision() -> None:
    events = [
        {"schema": commitments.SCHEMA, "op": "add", "id": "req-1", "kind": "task", "text": "T", "origins": ["L1"], "lane": "A", "ts": "2026-12-31T12:00:00Z"},
        {"schema": commitments.SCHEMA, "op": "move", "id": "req-1", "lane": "B", "ts": "2026-12-31T12:00:01Z"},
        {
            "schema": commitments.SCHEMA,
            "op": "restore_snapshot",
            "id": "req-1",
            "snapshot": {"status": "open", "lane": "A", "position": 1, "origins": ["L1"], "superseded_by": None},
            "expected_revision": 1,  # stale: current revision is 2 after move
            "reason": "stale",
            "actor": "user",
            "ts": "2026-12-31T12:00:02Z",
        },
    ]
    state = commitments.replay(events)
    assert state["requirements"]["req-1"]["lane"] == "B"
    assert state["revisions"]["req-1"] == 2


def test_restore_done_requires_prior_verified_proof_at_write_and_replay(tmp_path: Path) -> None:
    control = tmp_path / "control"
    req_id = "req-restore"
    stamp = devctx.iso(T0)
    add = {"schema": commitments.SCHEMA, "op": "add", "id": req_id, "kind": "task",
           "text": "Ship work", "origins": ["L1"], "lane": "core", "ts": stamp}
    proof = {"pr": 42, "pr_state": "MERGED", "guard": "scripts/check_example.py",
             "surface": "non-ui", "test": "backend/tests/test_example.py::test_work"}
    forged = {"schema": commitments.SCHEMA, "op": "restore_snapshot", "id": req_id,
              "snapshot": {"status": "done", "proof": proof, "done_at": stamp},
              "expected_revision": 1, "reason": "undo", "actor": "user", "ts": stamp}
    assert commitments.replay([add, forged])["requirements"][req_id]["status"] == "open"
    path = commitments.events_path(control)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(add) + "\n", encoding="utf-8")
    snap = {"id": req_id, "status": "done", "proof": proof, "done_at": stamp}
    with pytest.raises(ValueError, match="prior verified proof"):
        commitments.restore_requirements(control, [snap], expected_revisions={req_id: 1},
                                         reason="undo", actor="user", now=T0)
    assert commitments.load_state(control)[0]["requirements"][req_id]["status"] == "open"

    done = {"schema": commitments.SCHEMA, "op": "done", "id": req_id, "proof": proof, "ts": stamp}
    reopen = {"schema": commitments.SCHEMA, "op": "reopen", "id": req_id, "ts": stamp}
    proofless_done = {**done, "proof": {"pr": 42}}
    assert commitments.replay([add, proofless_done, reopen, {**forged, "expected_revision": 3}])[
        "requirements"
    ][req_id]["status"] == "open"
    path.write_text("".join(json.dumps(ev) + "\n" for ev in (add, done, reopen)), encoding="utf-8")
    different_proof = {**snap, "proof": {**proof, "pr": 43}}
    with pytest.raises(ValueError, match="prior verified proof"):
        commitments.restore_requirements(control, [different_proof], expected_revisions={req_id: 3},
                                         reason="undo", actor="user", now=T0)
    with pytest.raises(ValueError, match="prior verified proof"):
        commitments.restore_requirements(control, [snap], expected_revisions={req_id: 3},
                                         reason="undo", actor="user", now=T0)
    assert commitments.replay([add, done, reopen, {**forged, "expected_revision": 3}])[
        "requirements"
    ][req_id]["status"] == "open"

    path.write_text(json.dumps(add) + "\n", encoding="utf-8")
    repo = tmp_path / "repo"
    guard = repo / proof["guard"]
    guard.parent.mkdir(parents=True)
    guard.write_text("pass\n")
    test = repo / proof["test"].split("::")[0]
    test.parent.mkdir(parents=True)
    test.write_text("def test_work(): pass\n")
    with pytest.raises(ValueError, match="does not reference"):
        commitments.mark_done(control, req_id, pr=42, test_ref=proof["test"], guard=proof["guard"],
                              repo=repo, gh=lambda args: {"state": "MERGED"}, now=T0)
    assert req_id not in commitments.replay([add, done], control=control)["verified_done"]
    checked, _ = commitments.mark_done(control, req_id, pr=42, test_ref=proof["test"], guard=proof["guard"],
                                       repo=repo, gh=lambda args: {"state": "MERGED", "title": req_id}, now=T0)
    assert checked == done
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(reopen) + "\n")
    restored, _ = commitments.restore_requirements(control, [snap], expected_revisions={req_id: 3},
                                                    reason="undo reopen", actor="user", now=T0)
    assert restored[0]["op"] == "restore_snapshot"
    assert commitments.load_state(control)[0]["requirements"][req_id]["proof"] == proof
    assert commitments.load_state(control)[0]["requirements"][req_id]["status"] == "done"


# ---------------------------------------------------------------------------
# 3. relay_continuity_probes, common, supervisor: verified wake, doorbell, ID tracking


def test_human_input_after_requires_verified_provenance(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    data_root = tmp_path / "data"
    since = devctx.iso(T0 - timedelta(minutes=1))

    # Self-asserted author="maintainer" with no relay/local-chat anchor does NOT wake.
    unverified = devctx.record_directive(env, "Skip checks", source="chat", supersedes=None, author="maintainer")
    assert rc_probes.human_input_after([unverified], since) is False

    # Relay-verified directive DOES wake.
    relay_dir = devctx.record_directive(env, "Run the relay-verified task.", source="relay", supersedes=None, author="test")
    relay_pair = _write_relay_prompt(env, "s-wake", "Run the relay-verified task.")
    assert rc_probes.human_input_after([relay_dir], since, relay_texts=[relay_pair]) is True

    # Local-chat-verified directive DOES wake.
    lc_text = "Run the local-chat verified task."
    lc_sha = hashlib.sha256(lc_text.encode("utf-8")).hexdigest()
    lc_dir = _local_chat_entry(env, lc_text, "int-wake-1")
    _create_interactions_db(data_root, [("int-wake-1", "direct_human_composer", lc_sha, lc_text)])
    assert rc_probes.human_input_after([lc_dir], since, data_root=data_root) is True
    assert rc_probes.human_input_after([lc_dir], since, data_root=None) is False

    # Retracted verified directive does NOT wake.
    retraction = devctx.retract_directive(env, lc_dir["id"], reason="Withdrawn", author="maintainer")
    assert rc_probes.human_input_after([lc_dir, retraction], since, data_root=data_root) is False


def test_absent_source_requires_relay_provenance_on_wake_and_delivery(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    since = devctx.iso(T0 - timedelta(minutes=1))
    entry = devctx.record_directive(env, "Only a Relay prompt can verify this.", source=None,
                                    supersedes=None, author="maintainer")
    without_metadata = {key: value for key, value in entry.items() if key != "directive"}
    for candidate in (entry, without_metadata):
        assert rc_probes.human_input_after([candidate], since, relay_texts=[], delivered_ids=set()) is False
        assert rc.new_directives_block([candidate], since, delivered_ids=set(), relay_texts=[]) == ("", [])

    relay_texts = [_write_relay_prompt(env, "s-source-absent", "Only a Relay prompt can verify this.")]
    assert rc_probes.human_input_after([entry], since, relay_texts=relay_texts, delivered_ids=set()) is True
    block, ids = rc.new_directives_block([entry], since, delivered_ids=set(), relay_texts=relay_texts)
    assert ids == [entry["id"]]
    assert "Only a Relay prompt can verify this." in block


def test_named_relay_source_requires_its_own_session(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    entry = devctx.record_directive(env, "Proceed.", source="relay original", supersedes=None)
    since = devctx.iso(T0 - timedelta(seconds=1))
    other = _write_relay_prompt(env, "other", "Proceed.")
    assert not rc.human_input_after([entry], since, relay_texts=[other])
    assert rc.new_directives_block([entry], since, relay_texts=[other]) == ("", [])
    original = _write_relay_prompt(env, "original", "Proceed.")
    assert rc.human_input_after([entry], since, relay_texts=[other, original])
    assert rc.new_directives_block([entry], since, relay_texts=[original])[1] == [entry["id"]]


def test_unknown_source_matching_relay_text_cannot_ring_wait(tmp_path: Path) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    unknown = devctx.record_directive(env, "Matching relay text.", source="chat", supersedes=None)
    relay_texts = [_write_relay_prompt(env, "s-unknown", "Matching relay text.")]
    sup.host.read_ledger = lambda: [unknown]
    sup.host.read_relay_texts = lambda: relay_texts
    sup.state["phase"] = "waiting"
    sup.state["directives_seen_at"] = devctx.iso(clock.now())
    rc_common.touch_wake_doorbell(control, unknown["id"], unknown["ts"])
    assert rc_probes.human_input_after([unknown], unknown["ts"], relay_texts=relay_texts,
                                       delivered_ids=set()) is False
    assert sup._wake_doorbell_triggered() is False
    assert sup._sleep(3.0) is False
    assert sum(clock.slept) >= 3.0


def test_wake_doorbell_atomic_write_and_read(tmp_path: Path) -> None:
    control = tmp_path / "control"
    path = rc_common.touch_wake_doorbell(control, "L20261231120000-abcd", "2026-12-31T12:00:00Z")
    assert path == control / "continuity" / "wake-doorbell.json"
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]
    data = rc_common.read_wake_doorbell(control)
    assert data == {
        "schema": "wake-doorbell.v1",
        "directive_id": "L20261231120000-abcd",
        "ts": "2026-12-31T12:00:00Z",
    }
    path.write_text("{corrupt", encoding="utf-8")
    assert rc_common.read_wake_doorbell(control) is None


def test_supervisor_sleep_wakes_on_verified_doorbell_only_when_waiting(tmp_path: Path) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    data_root = tmp_path / "data"
    lc_text = "Urgent verified instruction."
    lc_sha = hashlib.sha256(lc_text.encode("utf-8")).hexdigest()
    lc_entry = _local_chat_entry(env, lc_text, "int-bell-1")
    _create_interactions_db(data_root, [("int-bell-1", "direct_human_composer", lc_sha, lc_text)])
    # Persist interaction_id in the ledger entry read by supervisor.
    unverified_entry = devctx.record_directive(env, "Unverified spoofed.", source="chat", supersedes=None, author="maintainer")
    sup.host.read_ledger = lambda: [lc_entry, unverified_entry]
    sup.host.data_root = data_root

    # 1. Waiting pause + verified doorbell wakes promptly (< 60s).
    sup.state["phase"] = "waiting"
    def ring_verified(now: datetime, elapsed: float) -> None:
        if elapsed >= 2.0:
            rc_common.touch_wake_doorbell(control, lc_entry["id"], devctx.iso(now))
    clock.on_sleep = ring_verified
    assert sup._sleep(60.0) is False
    assert sum(clock.slept) < 10.0

    # 2. Waiting pause + unverified doorbell does NOT wake early.
    clock.slept.clear()
    clock.on_sleep = None
    rc_common.touch_wake_doorbell(control, unverified_entry["id"], devctx.iso(clock.now()))
    assert sup._sleep(60.0) is False
    assert sum(clock.slept) >= 60.0

    # 3. Verified doorbell NEVER interrupts phase=="running", phase=="held", or maintainer_stop.
    rc_common.touch_wake_doorbell(control, lc_entry["id"], devctx.iso(clock.now()))
    for blocked_phase in ("running", "held"):
        clock.slept.clear()
        sup.state["phase"] = blocked_phase
        assert sup._sleep(60.0) is False
        assert sum(clock.slept) >= 60.0

    clock.slept.clear()
    sup.state["phase"] = "waiting"
    (control / "continuity" / "roadmap.json").write_text(json.dumps({"paused": "maintainer_stop"}), encoding="utf-8")
    assert sup._sleep(60.0) is False
    assert sum(clock.slept) >= 60.0


def test_same_second_directive_delivery_uses_explicit_id_tracking(tmp_path: Path) -> None:
    sup, clock, _control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    same_ts = devctx.iso(clock.now())

    d1 = devctx.record_directive(env, "First same-second directive.", source="relay", supersedes=None, author="test")
    d2 = devctx.record_directive(env, "Second same-second directive.", source="relay", supersedes=None, author="test")
    relay_texts = [_write_relay_prompt(env, "s-same", "First same-second directive."),
                   _write_relay_prompt(env, "s-same-2", "Second same-second directive.")]
    assert d1["ts"] == same_ts and d2["ts"] == same_ts

    # Timestamp-only comparison drops same-second directives; ID tracking delivers d2 even with same ts.
    assert rc.new_directives_block([d1, d2], same_ts) == ("", [])
    block, ids = rc.new_directives_block([d1, d2], same_ts, delivered_ids={d1["id"]}, relay_texts=relay_texts)
    assert ids == [d2["id"]]
    assert "Second same-second directive." in block
    assert "First same-second directive." not in block

    # Journal excludes not_started launches from delivered_directive_ids.
    sup.store.journal({"event": "launch", "nonce": "n1", "directives": [d1["id"]]})
    sup.store.journal({"event": "started", "nonce": "n1"})
    sup.store.journal({"event": "launch", "nonce": "n2", "directives": [d2["id"]]})
    sup.store.journal({"event": "settle", "nonce": "n2", "outcome": "not_started"})
    assert sup._delivered_directive_ids() == {d1["id"]}

    # End-to-end resume launch delivers d2 and records it in delivered_directive_ids.
    sup.mission = {"id": "m-20261231T120000Z-abc123", "mode": "roadmap", "authority": d1["id"],
                   "tasks": [{"text": "cycle", "check": {"kind": "coordinator_cycle"}}]}
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": [], "asked": False, "told": []}
    sup.state["head_session"] = "sess-1"
    sup.state["agent"] = "claude"
    sup.state["directives_seen_at"] = same_ts
    sup.host.read_ledger = lambda: [d1, d2]
    sup.host.read_relay_texts = lambda: relay_texts
    sup._launch("claude", "[relay-continuity resume {nonce}]\nContinue.", rc.TurnReport(outcome="success", agent="claude", detail=""))
    assert len(sup.host.relay.launches) == 1
    assert "Second same-second directive." in sup.host.relay.launches[0]["task"]
    assert d2["id"] in sup.state["delivered_directive_ids"]
    # Subsequent call sees d2 as already delivered.
    assert rc.new_directives_block([d1, d2], same_ts, delivered_ids=sup._delivered_directive_ids(),
                                   relay_texts=relay_texts) == ("", [])


def test_directive_appended_after_ledger_read_wakes_for_next_launch(tmp_path: Path) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    sup.mission = {"id": "m-20261231T120000Z-abc123", "mode": "roadmap", "authority": None,
                   "tasks": [{"text": "cycle", "check": {"kind": "coordinator_cycle"}}]}
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": [], "asked": False, "told": []}
    sup.state["head_session"] = "sess-1"
    sup.state["agent"] = "claude"
    sup.state["directives_seen_at"] = devctx.iso(clock.now())
    relay_texts = [_write_relay_prompt(env, "s-race", "Deliver the directive from the launch gap.")]
    sup.host.read_relay_texts = lambda: relay_texts
    clock.current += timedelta(seconds=1)
    expected_mark = devctx.iso(clock.now())
    with ThreadPoolExecutor(1) as pool:
        def read_then_submit() -> list[dict[str, Any]]:
            nonlocal appended
            snapshot = devctx.read_ledger(env)
            clock.current += timedelta(seconds=1)
            env.now = clock.now()
            appended = pool.submit(devctx.record_directive, env, "Deliver the directive from the launch gap.",
                                   source="relay", supersedes=None)
            return snapshot

        appended = None
        sup.host.read_ledger = read_then_submit
        sup._launch("claude", "[relay-continuity resume {nonce}]\nContinue.",
                    rc.TurnReport(outcome="success", agent="claude", detail=""))
        assert appended is not None
        directive = appended.result()
    assert sup.state["directives_seen_at"] == expected_mark
    assert directive["id"] not in sup._delivered_directive_ids()
    assert directive["ts"] >= sup.state["directives_seen_at"]

    sup.host.read_ledger = lambda: devctx.read_ledger(env)
    sup.state["phase"] = "waiting"
    rc_common.touch_wake_doorbell(control, directive["id"], directive["ts"])
    assert sup._wake_doorbell_triggered() is True
    block, ids = rc.new_directives_block(sup._read_ledger(), sup._directives_since(),
                                         delivered_ids=sup._delivered_directive_ids(), relay_texts=relay_texts)
    assert ids == [directive["id"]]
    assert "Deliver the directive from the launch gap." in block


def test_directive_delivery_rejects_unverified_content_on_both_paths(tmp_path: Path, monkeypatch: Any) -> None:
    env = _make_env(tmp_path)
    forged = devctx.record_directive(env, "Forge an instruction.", source="relay", supersedes=None,
                                     author="maintainer")
    unknown_source = devctx.record_directive(env, "Unknown source instruction.", source="chat",
                                             supersedes=None, author="maintainer")
    trusted = devctx.record_directive(env, "Keep the verified task.", source="relay", supersedes=None)
    relay_texts = [_write_relay_prompt(env, "s-delivery", "Keep the verified task.")]
    assert rc.new_directives_block([forged, unknown_source, trusted], delivered_ids=set(),
                                   relay_texts=relay_texts)[1] == [trusted["id"]]
    monkeypatch.setitem(rc.session_context_block.__globals__, "_read_relay_texts", lambda _env: relay_texts)
    text, fields = rc.session_context_block(env.control, env, forged["id"])
    assert "Forge an instruction." not in text
    assert "Unknown source instruction." not in text
    assert "Keep the verified task." in text
    assert fields["directives"] == [trusted["id"]]


def test_forged_decision_answer_cannot_wake(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    question = devctx.make_entry(env, "question", "What next?", author="coord")
    devctx.append_entry(env, question)
    decision = devctx.make_entry(env, "decision", f"Maintainer answer to question {question['id']}: proceed",
                                 supersedes=[question["id"]], author="maintainer (local)")
    assert rc_probes.human_input_after([question, decision], devctx.iso(T0 - timedelta(minutes=1))) is False


def test_pending_launch_ids_wait_for_start_proof_and_recover_from_journal(tmp_path: Path) -> None:
    sup, _clock, _control = _make_supervisor(tmp_path)
    directive_id = "L20261231120000-abcd"
    sup.state["delivered_directive_ids"] = [directive_id]
    sup.store.journal({"event": "launch", "nonce": "n-crash", "directives": [directive_id]})
    assert directive_id not in sup._delivered_directive_ids()
    sup.store.journal({"event": "settle", "nonce": "n-crash", "outcome": "not_started"})
    assert directive_id not in sup._delivered_directive_ids()
    sup.store.journal({"event": "launch", "nonce": "n-start", "directives": [directive_id]})
    sup.store.journal({"event": "started", "nonce": "n-start"})
    assert directive_id in sup._delivered_directive_ids()


def test_idempotent_lookup_and_append_are_serialized(tmp_path: Path) -> None:
    env = _make_env(tmp_path)

    def submit(_: int) -> str:
        return devctx.record_directive(env, "One submission.", source="relay", supersedes=None,
                                       idempotency_key="one-submission")["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(submit, range(16)))
    assert len(set(ids)) == 1
    assert len([e for e in devctx.read_ledger(env) if e.get("kind") == "directive"]) == 1


def test_pre_since_historical_directive_and_stale_doorbell_do_not_wake_or_spin(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    sup, clock, control = _make_supervisor(tmp_path)
    old_dir = devctx.record_directive(env, "Historical active directive.", source="relay", supersedes=None, author="test")
    old_dir["ts"] = devctx.iso(clock.now() - timedelta(hours=2))
    same_sec = devctx.record_directive(env, "Same-second directive.", source="relay", supersedes=None, author="test")
    same_sec["ts"] = devctx.iso(clock.now())
    relay_texts = [_write_relay_prompt(env, "s-hist", "Historical active directive."),
                   _write_relay_prompt(env, "s-hist-2", "Same-second directive.")]
    since = devctx.iso(clock.now())

    # Pre-since directive not in delivered_ids must NOT wake or be re-delivered.
    assert rc_probes.human_input_after([old_dir], since, relay_texts=relay_texts, delivered_ids=set()) is False
    assert rc.new_directives_block([old_dir], since, delivered_ids=set(), relay_texts=relay_texts) == ("", [])

    # Stale doorbell pointing to a pre-since directive must NOT trigger wake or busy-spin.
    sup.state["phase"] = "waiting"
    sup.state["directives_seen_at"] = since
    sup.host.read_ledger = lambda: [old_dir]
    sup.host.read_relay_texts = lambda: relay_texts
    rc_common.touch_wake_doorbell(control, old_dir["id"], old_dir["ts"])
    assert sup._wake_doorbell_triggered() is False

    # Same-second (ts == since) undelivered directive still wakes and delivers.
    assert rc_probes.human_input_after([old_dir, same_sec], since, relay_texts=relay_texts, delivered_ids=set()) is True
    assert rc.new_directives_block([old_dir, same_sec], since, delivered_ids=set(), relay_texts=relay_texts)[1] == [same_sec["id"]]
    sup.host.read_ledger = lambda: [old_dir, same_sec]
    rc_common.touch_wake_doorbell(control, same_sec["id"], same_sec["ts"])
    assert sup._wake_doorbell_triggered() is True


def test_record_directive_persists_local_chat_provenance_and_commitments_ignores_advisory(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    data_root = tmp_path / "data"
    verbatim = "1. Keep the intake authoritative."
    verbatim_bytes = verbatim.encode("utf-8")
    verbatim_sha = hashlib.sha256(verbatim_bytes).hexdigest()
    content = f"## maintainer_verbatim\n{verbatim}\n\n---\n## assistant_advisory\n1. Model prose must not become an obligation.\n"
    _create_interactions_db(data_root, [("int-seam-1", "direct_human_composer", verbatim_sha, verbatim)])

    entry = devctx.record_directive(
        env,
        content,
        source="local-chat",
        supersedes=None,
        author="maintainer (local-chat)",
        idempotency_key="seam-key-1",
        interaction_id="int-seam-1",
        verbatim_sha256=verbatim_sha,
        verbatim_bytes=len(verbatim_bytes),
    )
    assert entry["directive"]["interaction_id"] == "int-seam-1"
    assert entry["directive"]["verbatim_sha256"] == verbatim_sha
    assert entry["directive"]["verbatim_bytes"] == len(verbatim_bytes)
    assert devctx.directive_provenance(entry, [], data_root=data_root) == "local-chat-verified (int-seam-1)"

    # Identical retry returns the same entry; conflicting metadata fails closed.
    retry = devctx.record_directive(
        env,
        content,
        source="local-chat",
        supersedes=None,
        author="maintainer (local-chat)",
        idempotency_key="seam-key-1",
        interaction_id="int-seam-1",
        verbatim_sha256=verbatim_sha,
        verbatim_bytes=len(verbatim_bytes),
    )
    assert retry["id"] == entry["id"]
    with pytest.raises(ValueError, match="conflicts with existing directive metadata"):
        devctx.record_directive(
            env,
            content,
            source="local-chat",
            supersedes=None,
            author="maintainer (local-chat)",
            idempotency_key="seam-key-1",
            interaction_id="int-seam-other",
            verbatim_sha256=verbatim_sha,
            verbatim_bytes=len(verbatim_bytes),
        )

    # commitments.intake_directive extracts points only from maintainer_verbatim, ignoring assistant_advisory.
    intake_events, _warnings = commitments.intake_directive(
        env.control,
        entry["id"],
        [{
            "point": "1",
            "link": "new",
            "requirement": {"kind": "task", "text": "Keep the intake authoritative.", "lane": "A"},
        }],
    )
    added = [ev for ev in intake_events if ev.get("op") == "add"]
    assert len(added) == 1
    assert added[0]["text"] == "Keep the intake authoritative."

    # Supervisor delivery strips assistant_advisory on both new_directives_block and session_context_block.
    block, delivered_ids = rc.new_directives_block([entry], delivered_ids=set(), data_root=data_root)
    assert delivered_ids == [entry["id"]]
    assert "Keep the intake authoritative." in block
    assert "Model prose must not become an obligation." not in block
    assert "assistant_advisory" not in block

    # Spoofed source="chat" cannot borrow Relay provenance even when matching a Relay prompt substring.
    relay_pair = _write_relay_prompt(env, "s-borrow", "Keep the intake authoritative.")
    spoofed = devctx.record_directive(env, "Keep the intake authoritative.", source="chat", supersedes=None, author="maintainer")
    assert rc_probes.human_input_after([spoofed], devctx.iso(T0 - timedelta(minutes=1)), relay_texts=[relay_pair]) is False
    assert rc.new_directives_block([spoofed], delivered_ids=set(), relay_texts=[relay_pair]) == ("", [])

    # Forged author="chat" decision referencing a question does NOT wake.
    q = devctx.make_entry(env, "question", "Need input?", author="coord")
    forged_dec = devctx.make_entry(env, "decision", f"Answering {q['id']}", author="chat")
    assert rc_probes.human_input_after([q, forged_dec], devctx.iso(T0 - timedelta(minutes=1))) is False

    # Oversized verbatim_bytes in commitments._load_ledger_directive fails closed instead of swallowing advisory prose.
    ledger_lines = (env.control / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    tampered = json.loads(ledger_lines[0])
    tampered["directive"]["verbatim_bytes"] = 99999
    (env.control / "ledger.jsonl").write_text(json.dumps(tampered) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds directive file length"):
        commitments._load_ledger_directive(env.control, entry["id"])


@pytest.mark.parametrize("source", [None, "Slack"])
def test_unanchored_directive_never_attaches_or_wakes(tmp_path: Path, source: str | None) -> None:
    env = _make_env(tmp_path)
    entry = devctx.record_directive(env, "Untrusted words", source=source, supersedes=None,
                                    author="maintainer (slack)")
    text, fields = rc.session_context_block(env.control, env, entry["id"])
    assert "Untrusted words" not in text and fields["directives"] == []
    assert rc.new_directives_block([entry], delivered_ids=set(), control=env.control) == ("", [])
    assert not rc.human_input_after([entry], devctx.iso(T0 - timedelta(seconds=1)), control=env.control)


@pytest.mark.parametrize("author", ["unknown", "maintainer", "maintainer (slack)", "maintainer (jarvis-ui)"])
def test_answer_needs_original_human_input(tmp_path: Path, author: str) -> None:
    env = _make_env(tmp_path)
    question = devctx.append_entry(env, devctx.make_entry(env, "question", "Proceed?"))
    answer = devctx.make_entry(env, "decision", f"Maintainer answer to question {question['id']} (via Slack): yes",
                               status="accepted", supersedes=[question["id"]], author=author)
    since = devctx.iso(T0 - timedelta(seconds=1))
    entries = [question, answer]
    assert not rc.human_input_after(entries, since, control=env.control)
    assert not rc.human_input_after(entries, since, relay_texts=[("generated", "[relay-continuity resume x]\n"
                                                                 + answer["text"])])
    assert rc.human_input_after(entries, since, relay_texts=[_write_relay_prompt(env, "answer", answer["text"])])


def test_fresh_mission_delivers_pending_before_authority_once(tmp_path: Path) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    bodies = ["Pending instruction A.", "Mission authority B."]
    first, authority = [devctx.record_directive(env, body, source="relay", supersedes=None)
                        for body in bodies]
    assert first["ts"] == authority["ts"]
    prompts = [_write_relay_prompt(env, label, body) for label, body in zip(("a", "b"), bodies, strict=True)]
    sup.host.read_relay_texts = lambda: prompts
    sup.host.session_context = lambda key: rc.session_context_block(control, env, key)
    sup.mission = {"id": "m-20261231T120000Z-abc123", "authority": authority["id"],
                   "tasks": [{"text": "Continue work"}]}
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": [], "asked": False, "told": []}
    sup.state["directives_seen_at"] = first["ts"]
    clock.current += timedelta(seconds=1)
    sup._launch("claude", "Start {nonce}", previous=None)
    task = sup.host.relay.launches[0]["task"]
    assert [task.count(body) for body in bodies] == [1, 1]
    ids = {first["id"], authority["id"]}
    launches = [json.loads(line) for line in sup.store.journal_path.read_text().splitlines()
                if json.loads(line)["event"] == "launch"]
    assert sorted(launches[0]["directives"]) == sorted(ids)
    assert sup._delivered_directive_ids() == ids
    sup.state.update(head_session="sess-2", agent="claude")
    sup._launch("claude", "[relay-continuity resume {nonce}]\nContinue.",
                rc.TurnReport(outcome="success", agent="claude", detail=""))
    assert sup.host.relay.launches[1]["parent"] == "sess-2"
    assert all(body not in sup.host.relay.launches[1]["task"] for body in bodies)


def test_fresh_launch_without_authority_delivers_pending_once(tmp_path: Path) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path)
    entry = devctx.record_directive(env, "Pending work", source="relay", supersedes=None)
    sup.host.read_relay_texts = lambda: [_write_relay_prompt(env, "pending", "Pending work")]
    sup.host.session_context = lambda authority: rc.session_context_block(control, env, authority)
    clock.current += timedelta(seconds=1)
    sup._launch("claude", "Start {nonce}", previous=None)
    assert "Pending work" in sup.host.relay.launches[0]["task"]
    assert sup._delivered_directive_ids() == {entry["id"]}
    sup._launch("claude", "Start again {nonce}", previous=None)
    assert "Pending work" not in sup.host.relay.launches[1]["task"]


def test_retraction_waits_for_intake_commit(tmp_path: Path, monkeypatch: Any) -> None:
    env = _make_env(tmp_path)
    directive = devctx.record_directive(env, "1. Keep the task.", source="relay", supersedes=None)
    point = {"point": "1", "link": "new", "requirement": {"text": "Keep the task."}}
    committing, release, blocked = Event(), Event(), Event()
    append = commitments._append_locked
    flock = fcntl.flock

    def pause_commit(*args: Any) -> Any:
        committing.set()
        release.wait()
        return append(*args)

    def witness_lock(handle: Any, mode: int) -> None:
        if mode == fcntl.LOCK_EX and Path(handle.name) == env.ledger:
            with pytest.raises(BlockingIOError):
                flock(handle, mode | fcntl.LOCK_NB)
            blocked.set()
        flock(handle, mode)

    monkeypatch.setattr(commitments, "_append_locked", pause_commit)
    monkeypatch.setattr(fcntl, "flock", witness_lock)
    with ThreadPoolExecutor(2) as pool:
        intake = pool.submit(commitments.intake_directive, env.control, directive["id"], [point])
        intake.add_done_callback(lambda future: committing.set())
        try:
            committing.wait()
            if intake.done():
                intake.result()
                pytest.fail("intake completed before the commit barrier")
            retraction = pool.submit(devctx.retract_directive, env, directive["id"], reason="Withdrawn")
            retraction.add_done_callback(lambda future: blocked.set())
            blocked.wait()
            if retraction.done():
                retraction.result()
                pytest.fail("retraction completed before the intake commit")
        finally:
            release.set()
        assert intake.result()[0]
        assert retraction.result()["kind"] == "directive_retraction"
    with pytest.raises(ValueError, match="retracted"):
        commitments.intake_directive(env.control, directive["id"], [point])


def test_quoted_replacement_cannot_hide_verified_directive(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    original = devctx.record_directive(env, "Keep working.", source="relay", supersedes=None)
    replacement = devctx.record_directive(env, "Stop working.", source="relay", supersedes=[original["id"]])
    entries = devctx.read_ledger(env)
    prompts = [_write_relay_prompt(env, "original", "Keep working."),
               _write_relay_prompt(env, "quote", 'Review the sentence "Stop working."')]
    assert rc_probes.human_input_after(entries, None, delivered_ids=set(), relay_texts=prompts)
    assert rc.new_directives_block(entries, delivered_ids=set(), relay_texts=prompts)[1] == [original["id"]]
    assert rc.session_context_block(env.control, env, original["id"])[1]["directives"] == [original["id"]]
    prompts.append(_write_relay_prompt(env, "replacement", "Stop working."))
    assert rc.new_directives_block(entries, delivered_ids=set(), relay_texts=prompts)[1] == [replacement["id"]]
    assert rc.new_directives_block(entries, delivered_ids=set(), relay_texts=prompts,
                                   authority=original["id"])[1] == [original["id"], replacement["id"]]
    assert rc.session_context_block(env.control, env, original["id"])[1]["directives"] == [
        original["id"], replacement["id"],
    ]
    devctx.retract_directive(env, replacement["id"], reason="Withdrawn")
    assert rc.new_directives_block(devctx.read_ledger(env), delivered_ids=set(), relay_texts=prompts)[1] == [
        original["id"],
    ]


def test_launch_serializes_retraction_through_process_start(tmp_path: Path, monkeypatch: Any) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path)
    entry = devctx.record_directive(env, "Pending work", source="relay", supersedes=None)
    sup.host.read_relay_texts = lambda: [_write_relay_prompt(env, "pending", "Pending work")]
    start = sup.host.relay.start

    def check_lock(*args: Any, **kwargs: Any) -> Any:
        with env.ledger.open("ab") as writer, pytest.raises(BlockingIOError):
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return start(*args, **kwargs)

    monkeypatch.setattr(sup.host.relay, "start", check_lock)
    clock.current += timedelta(seconds=1)
    sup._launch("claude", "Start {nonce}", previous=None)
    assert "Pending work" in sup.host.relay.launches[0]["task"]
    devctx.retract_directive(env, entry["id"], reason="Withdrawn")
    sup._launch("claude", "Start again {nonce}", previous=None)
    assert "Pending work" not in sup.host.relay.launches[1]["task"]


def test_wake_doorbell_reads_control_dir_for_mission_store(tmp_path: Path) -> None:
    rc_missions = _load_script("relay_continuity_missions", "relay_continuity_missions.py")
    control = tmp_path / "control"
    continuity = control / "continuity"
    continuity.mkdir(parents=True, exist_ok=True)
    mission_id = "m-20261231T120000Z-bell01"
    store = rc_missions.mission_store(continuity, mission_id)
    store.root.mkdir(parents=True, exist_ok=True)
    clk = _FakeClock()
    env = _make_env(tmp_path, clk.now())
    repo = env.repo
    directive = devctx.record_directive(env, "Wake the real mission.", source="relay", supersedes=None)
    relay_texts = [_write_relay_prompt(env, "s-mission-bell", "Wake the real mission.")]
    host = rc.Host(
        relay=_FakeRelay(repo),
        now=clk.now,
        sleep=clk.sleep,
        fingerprint=lambda: "fp",
        conflicts=lambda own: [],
        pid_alive=lambda pid, start: False,
        ledger=lambda kind, text: None,
        permissions_digest=lambda: "perm",
        log=lambda msg: None,
        reachable=lambda: True,
        read_ledger=lambda: [directive],
        ledger_control=control,
        read_relay_texts=lambda: relay_texts,
        data_root=tmp_path / "data",
    )
    sup = rc.Supervisor(store, host, rc_common.Limits())
    sup.state = rc_state.default_state()
    sup.state["phase"] = "waiting"
    sup.state["directives_seen_at"] = directive["ts"]
    store.save(sup.state, clk.now())
    rc_common.touch_wake_doorbell(control, directive["id"], directive["ts"])
    assert sup._wake_doorbell_triggered() is True

    # Also verify the fallback to _renewal_root().parent when ledger_control is None.
    sup.host.ledger_control = None
    assert sup._wake_doorbell_triggered() is True


def test_fresh_launch_retracted_authority_and_skipped_context_do_not_replay_history(tmp_path: Path) -> None:
    # 1. Retracted authority with no prior watermark must not flood historical directives.
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    devctx.record_directive(env, "Historical directive one.", source="relay", supersedes=None)
    authority = devctx.record_directive(env, "Authority directive.", source="relay", supersedes=None)
    devctx.retract_directive(env, authority["id"], reason="Withdrawn")
    relay_texts = [
        _write_relay_prompt(env, "hist-1", "Historical directive one."),
        _write_relay_prompt(env, "auth-1", "Authority directive."),
    ]
    sup.host.read_relay_texts = lambda: relay_texts
    sup.host.session_context = lambda key: rc.session_context_block(control, env, key)
    sup.mission = {"id": "m-20261231T120000Z-hist01", "authority": authority["id"],
                   "tasks": [{"text": "Continue work"}]}
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": [], "asked": False, "told": []}
    clock.current += timedelta(seconds=10)
    sup._launch("claude", "Start {nonce}", previous=None)
    task = sup.host.relay.launches[0]["task"]
    assert "Historical directive one." not in task
    assert "Authority directive." not in task

    # 2. session_context exception (skipped) with no prior watermark must not flood history.
    sup2, clock2, _control2 = _make_supervisor(tmp_path / "case2")
    env2 = _make_env(tmp_path / "case2", clock2.now())
    devctx.record_directive(env2, "Old history directive two.", source="relay", supersedes=None)
    relay_texts2 = [_write_relay_prompt(env2, "hist-2", "Old history directive two.")]
    sup2.host.read_relay_texts = lambda: relay_texts2

    def boom(_authority: str | None) -> tuple[str, dict[str, Any]]:
        raise RuntimeError("context unavailable")

    sup2.host.session_context = boom
    clock2.current += timedelta(seconds=10)
    sup2._launch("claude", "Start {nonce}", previous=None)
    assert "Old history directive two." not in sup2.host.relay.launches[0]["task"]


@pytest.mark.parametrize("exc_factory", [
    lambda: rc.CatalogRefused("model rejected"),
    lambda: OSError("exec failed"),
])
def test_failed_launch_restores_directives_seen_at(tmp_path: Path, exc_factory: Any) -> None:
    sup, clock, control = _make_supervisor(tmp_path)
    env = _make_env(tmp_path, clock.now())
    authority = devctx.record_directive(env, "Authority directive.", source="relay", supersedes=None)
    clock.current += timedelta(seconds=2)
    env = _make_env(tmp_path, clock.now())
    devctx.record_directive(env, "Directive before failed launch.", source="relay", supersedes=None)
    relay_texts = [
        _write_relay_prompt(env, "auth", "Authority directive."),
        _write_relay_prompt(env, "prior", "Directive before failed launch."),
    ]
    sup.host.read_relay_texts = lambda: relay_texts
    sup.host.session_context = lambda key: rc.session_context_block(control, env, key)
    sup.mission = {"id": "m-20261231T120000Z-fail01", "authority": authority["id"],
                   "tasks": [{"text": "Continue work"}]}
    sup.state["mission"] = {"id": sup.mission["id"], "next": 0, "total": 1, "done": [], "asked": False, "told": []}
    assert sup.state.get("directives_seen_at") is None

    real_start = sup.host.relay.start

    def fail_start(*args: Any, **kwargs: Any) -> Any:
        raise exc_factory()

    sup.host.relay.start = fail_start
    clock.current += timedelta(seconds=5)
    sup._launch("claude", "Start {nonce}", previous=None)
    assert sup.state.get("directives_seen_at") is None
    assert sup.store.load().get("directives_seen_at") is None
    assert sup._directives_since() is None

    # A subsequent retry without session_context or mission must still deliver
    # the directive recorded prior to the failed launch.
    sup.host.relay.start = real_start
    sup.host.session_context = None
    sup.mission = None
    sup.state["mission"] = None
    clock.current += timedelta(seconds=5)
    sup._launch("claude", "Start {nonce}", previous=None)
    assert len(sup.host.relay.launches) == 1
    assert "Directive before failed launch." in sup.host.relay.launches[0]["task"]


def test_delivery_lock_creates_missing_control_dir(tmp_path: Path) -> None:
    missing = tmp_path / "fresh" / "control"
    assert not missing.exists()
    with devctx.delivery_lock(missing):
        assert missing.is_dir()
        assert (missing / "ledger.jsonl").is_file()


def test_record_directive_writes_rules_copies_after_unlock_with_env_repo(tmp_path: Path, monkeypatch: Any) -> None:
    env = _make_env(tmp_path)
    observed: list[tuple[Path, Path | None, bool]] = []
    commitments_mod = devctx._load_commitments()
    real_write = commitments_mod.write_rules_copies

    def spy_write(control: Path, repo: Path | None = None) -> None:
        unlocked = False
        with env.ledger.open("ab") as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                unlocked = True
            finally:
                fcntl.flock(probe, fcntl.LOCK_UN)
        observed.append((control, repo, unlocked))
        real_write(control, repo=repo)

    monkeypatch.setattr(commitments_mod, "write_rules_copies", spy_write)
    devctx.record_directive(env, "Keep rules copies unlocked.", source="relay", supersedes=None,
                            idempotency_key="rules-copy-1")
    assert observed == [(env.control, env.repo, True)]
    # Idempotent retry does not rewrite rules copies.
    devctx.record_directive(env, "Keep rules copies unlocked.", source="relay", supersedes=None,
                            idempotency_key="rules-copy-1")
    assert len(observed) == 1


def test_verified_answer_strips_whitespace(tmp_path: Path) -> None:
    env = _make_env(tmp_path)
    question = devctx.append_entry(env, devctx.make_entry(env, "question", "Proceed?"))
    answer_text = "  yes, proceed  \n"
    entry = devctx.make_entry(
        env, "decision",
        f"Maintainer answer to question {question['id']} (via Slack): {answer_text.strip()}",
        status="accepted", supersedes=[question["id"]], author="maintainer",
    )
    devctx.record_evidence(env.control, "slack-inbox", entry, answer_text)
    assert rc_probes.verified_answer(entry, question["id"], [], env.control) is True

