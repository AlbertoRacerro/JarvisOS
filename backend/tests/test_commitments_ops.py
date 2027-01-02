"""Spec 494 operational checks over an isolated register and repository."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


c = load("commitments", ROOT / "scripts/commitments.py")
observe = load("relay_observe", ROOT / "scripts/relay_observe.py")


def commit(repo: Path):
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fixture"],
                   cwd=repo, check=True)


def write_checkout_markers(repo: Path):
    (repo / "backend/app").mkdir(parents=True)
    (repo / "backend/app/main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (repo / "frontend").mkdir()
    (repo / "frontend/package.json").write_text('{"name": "jarvisos-frontend"}\n')


@pytest.fixture()
def fixture(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    write_checkout_markers(repo)
    subprocess.run(["git", "init", "-q", "-b", "master"], cwd=repo, check=True)
    (repo / "backend/tests").mkdir(parents=True)
    (repo / "backend/tests/test_guard.py").write_text("def test_guard(): pass\n", encoding="utf-8")
    (repo / "docs/specs").mkdir(parents=True)
    (repo / "docs/specs/STATUS.md").write_text("| 494 | ready | — | x | — | x |\n", encoding="utf-8")
    control = tmp_path / "control"
    return control, repo


def append(control: Path, events: list[dict]):
    path = c.events_path(control)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps({"schema": c.SCHEMA, **event}) + "\n")


def test_review_intake_atomic_and_rejects_unknown(fixture):
    control, _ = fixture
    append(control, [{"op": "intake", "directive_id": "L2026001", "points": ["1", "2"],
                      "entries": [{"point": "1", "link": "covered"}, {"point": "2", "link": "replaces"}]}])
    review = {"reviewer_model": "test-model", "reviewer_family": "other", "verdict": "disagree",
              "disagreements": [{"point": p, "original_link": link, "reason": "Manca la copertura",
                                 "text": f"Verificare il punto {p}", "kind": "task", "lane": "backend",
                                 "done_criterion": "prova presente"} for p, link in (("1", "covered"), ("2", "replaces"))]}
    events, _ = c.review_intake(control, "L2026001", review)
    assert len(events) == 3 and all("tx" in ev for ev in events)
    state, _ = c.load_state(control)
    assert len(state["requirements"]) == 2 and len(state["reviews"]) == 1
    assert all(r["status"] == "open" for r in state["requirements"].values())
    with pytest.raises(ValueError, match="unknown directive"):
        c.review_intake(control, "missing", review)
    assert len(c.load_state(control)[0]["reviews"]) == 1


@pytest.mark.parametrize("field,value", [("reviewer_model", None), ("reviewer_family", 4),
                                           ("reason", None), ("text", 4)])
def test_review_intake_rejects_non_string_fields(fixture, field, value):
    control, _ = fixture
    append(control, [{"op": "intake", "directive_id": "L2026001", "points": ["1"],
                      "entries": [{"point": "1", "link": "covered"}]}])
    review = {"reviewer_model": "test-model", "reviewer_family": "other", "verdict": "disagree",
              "disagreements": [{"point": "1", "original_link": "covered", "reason": "Manca",
                                 "text": "Verificare", "kind": "task"}]}
    target = review["disagreements"][0] if field in ("reason", "text") else review
    target[field] = value
    before = c.events_path(control).read_bytes()
    with pytest.raises(ValueError):
        c.review_intake(control, "L2026001", review)
    assert c.events_path(control).read_bytes() == before


def test_guard_recheck_reopens_only_missing(fixture):
    control, repo = fixture
    ts = c.iso(datetime.now(UTC) - timedelta(days=2))
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Guardia valida", "ts": ts},
                     {"op": "done", "id": "R-1", "proof": {"guard": "backend/tests/test_guard.py"}, "ts": ts},
                     {"op": "add", "id": "R-2", "kind": "task", "text": "Guardia mancante", "ts": ts},
                     {"op": "done", "id": "R-2", "proof": {"guard": "backend/tests/test_missing.py"}, "ts": ts}])
    append(control, [
        {"op": "add", "id": "R-3", "kind": "task", "text": "Symbol", "ts": ts},
        {"op": "done", "id": "R-3", "proof": {"guard": "backend/tests/test_guard.py::test_guard"}, "ts": ts},
    ])
    commit(repo)
    (repo / "backend/tests/test_guard.py").unlink()
    (repo / "backend/tests/test_missing.py").write_text("def test_resurrected(): pass\n")
    assert [x["id"] for x in c.verify_guards(control, repo, apply=True)] == ["R-2"]
    assert c.verify_guards(control, repo, apply=True) == []
    state, _ = c.load_state(control)
    assert state["requirements"]["R-1"]["status"] == "done"
    assert state["requirements"]["R-2"]["status"] == "open"
    assert state["requirements"]["R-3"]["status"] == "done"


@pytest.mark.parametrize(("proof", "override", "status"), [
    ({"pr": 1}, {}, "done"),
    ({}, {}, "open"),
    ({"guard": ""}, {}, "open"),
    ({"pr": 1}, {"reopened_by": "manual"}, "open"),
    ({"pr": 1}, {"reason": "guard missing: test.py"}, "open"),
])
def test_guard_replay(tmp_path, proof, override, status):
    control = tmp_path / "control"
    ts = c.iso(datetime.now(UTC))
    append(control, [
        {"op": "add", "id": "R-1", "kind": "task", "text": "Task", "ts": ts},
        {"op": "done", "id": "R-1", "proof": proof, "ts": ts},
        {"op": "reopen", "id": "R-1", "reason": "guard missing: ",
         "reopened_by": "nightly_guard_check", "ts": ts, **override},
    ])
    log = c.events_path(control)
    original = log.read_bytes()
    assert c.load_state(control)[0]["requirements"]["R-1"]["status"] == status
    assert c.verify_guards(control, tmp_path, apply=True) == []
    assert log.read_bytes() == original
    if status == "done":
        append(control, [{"op": "reopen", "id": "R-1", "reason": "Review", "ts": ts}])
        assert c.load_state(control)[0]["requirements"]["R-1"]["reopen_reason"] == "Review"


@pytest.mark.parametrize("guard", ["backend/tests/test_missing.py", "backend/tests/test_a.py::test_missing"])
def test_guard_recheck_symbol_and_repository(tmp_path, guard, monkeypatch):
    control = tmp_path / "control"
    repo = tmp_path / "repo"
    ts = c.iso(datetime.now(UTC))
    append(control, [
        {"op": "add", "id": "R-1", "kind": "task", "text": "Task", "ts": ts},
        {"op": "done", "id": "R-1", "proof": {"guard": guard}, "ts": ts},
    ])
    append(control, [
        {"op": "add", "id": "R-2", "kind": "task", "text": "Legacy", "ts": ts},
        {"op": "done", "id": "R-2", "proof": {"pr": 1}, "ts": ts},
    ])
    log = c.events_path(control)
    original = log.read_bytes()
    for layout in ("absent", "empty", "unrelated"):
        if layout == "empty":
            repo.mkdir()
        if layout == "unrelated":
            (repo / "README.md").write_text("Another project\n")
        with pytest.raises(FileNotFoundError):
            c.verify_guards(control, repo, apply=True)
        assert log.read_bytes() == original
    write_checkout_markers(repo)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    with pytest.raises(FileNotFoundError):
        c.verify_guards(control, repo, apply=True)
    manifest = repo / "frontend/package.json"
    valid = manifest.read_bytes()
    for invalid in (b'{"name":"other-app"}', b'{}', b'[]', b'{', b'\xff'):
        manifest.write_bytes(invalid)
        commit(repo)
        manifest.write_bytes(valid)
        with pytest.raises(FileNotFoundError):
            c.verify_guards(control, repo, apply=True)
        assert log.read_bytes() == original
    path = repo / "backend/tests/test_a.py"
    path.parent.mkdir(parents=True)
    path.write_text("def test_present(): pass\n")
    commit(repo)
    with monkeypatch.context() as patch:
        run = subprocess.run

        def fail_read(args, **kwargs):
            if ("cat-file" if "::" in guard else "ls-tree") in args:
                raise subprocess.CalledProcessError(128, args)
            return run(args, **kwargs)

        patch.setattr(subprocess, "run", fail_read)
        with pytest.raises(FileNotFoundError):
            c.verify_guards(control, repo, apply=True)
        assert log.read_bytes() == original
    path.write_text("def test_missing(): pass\n")
    assert [item["id"] for item in c.verify_guards(control, repo, apply=True)] == ["R-1"]
    requirements = c.load_state(control)[0]["requirements"]
    assert requirements["R-1"]["status"] == "open"
    assert requirements["R-2"]["status"] == "done"


def test_legacy_reopen_allows_one_new_completion(tmp_path):
    control = tmp_path / "control"
    ts = c.iso(datetime.now(UTC))
    proof = {"guard": "backend/tests/test_guard.py"}
    append(control, [
        {"op": "add", "id": "R-1", "kind": "task", "text": "Task", "ts": ts},
        {"op": "done", "id": "R-1", "proof": {"pr": 1}, "ts": ts},
        {"op": "reopen", "id": "R-1", "reason": "guard missing: ",
         "reopened_by": "nightly_guard_check", "ts": ts},
        {"op": "done", "id": "R-1", "proof": proof, "ts": ts},
        {"op": "done", "id": "R-1", "proof": {"pr": 2}, "ts": ts},
    ])
    task = c.load_state(control)[0]["requirements"]["R-1"]
    assert task["status"] == "done"
    assert task["proof"] == proof


@pytest.mark.parametrize("guard", ["backend/tests/test_missing.py", "cap:removed"])
def test_guard_requires_committed_evidence(fixture, guard):
    control, repo = fixture
    ts = c.iso(datetime.now(UTC))
    append(control, [
        {"op": "add", "id": "R-1", "kind": "task", "text": "Task", "ts": ts},
        {"op": "done", "id": "R-1", "proof": {"guard": guard}, "ts": ts},
    ])
    log = c.events_path(control)
    original = log.read_bytes()
    main = repo / "backend/app/main.py"
    source = main.read_text()
    main.unlink()
    commit(repo)
    main.write_text(source)
    with pytest.raises(FileNotFoundError):
        c.verify_guards(control, repo, apply=True)
    assert log.read_bytes() == original

    if guard.startswith("cap:"):
        dispatcher = repo / "backend/app/modules/agents/hermes/supervisor.py"
        dispatcher.parent.mkdir(parents=True)
        dispatcher.write_text("def dispatch_tool(tool): pass\n")
        commit(repo)
        with pytest.raises(FileNotFoundError):
            c.verify_guards(control, repo, apply=True)
        assert log.read_bytes() == original
        (dispatcher.parents[1] / "module.toml").write_bytes(
            (ROOT / "backend/app/modules/agents/module.toml").read_bytes()
        )
    commit(repo)
    assert [item["id"] for item in c.verify_guards(control, repo, apply=True)] == ["R-1"]


def test_nightly_uses_committed_capabilities_despite_stale_table(fixture, monkeypatch):
    control, repo = fixture
    ts = c.iso(datetime.now(UTC))
    dispatcher = repo / "backend/app/modules/agents/hermes/supervisor.py"
    dispatcher.parent.mkdir(parents=True)
    (dispatcher.parents[1] / "module.toml").write_bytes(
        (ROOT / "backend/app/modules/agents/module.toml").read_bytes()
    )
    (dispatcher.parents[1] / "worker.py").write_text("pass\n")
    dispatcher.write_text(
        "def dispatch_tool(tool):\n"
        "    if tool.capability_id == 'jarvis.present':\n"
        "        import app.modules.agents.worker\n"
    )
    (repo / "frontend/src/api").mkdir(parents=True)
    (repo / "frontend/src/api/module.toml").write_bytes((ROOT / "frontend/src/api/module.toml").read_bytes())
    doc = repo / "docs/MODULES.md"
    full = (ROOT / "docs/MODULES.md").read_text()
    row = next(line for line in full.splitlines() if line.startswith("| `backend/app/modules/agents`"))
    doc.write_text("\n".join(line for line in full.splitlines()
                             if not line.startswith("| `backend/app/modules/") or line == row) + "\n")
    commit(repo)
    dispatcher.write_text("def dispatch_tool(tool): pass\n")
    guards = ("cap:present", "capability:removed", "backend/app/modules/agents", "frontend/src/api")
    for number, guard in enumerate(guards, 1):
        append(control, [
            {"op": "add", "id": f"R-{number}", "kind": "task", "text": guard, "ts": ts},
            {"op": "done", "id": f"R-{number}", "proof": {"guard": guard}, "ts": ts},
        ])
    run = subprocess.run

    def advance_head(args, **kwargs):
        result = run(args, **kwargs)
        if "rev-parse" in args:
            monkeypatch.setattr(subprocess, "run", run)
            commit(repo)
        return result

    monkeypatch.setattr(subprocess, "run", advance_head)
    assert [item["id"] for item in c.verify_guards(control, repo, apply=True)] == ["R-2"]
    assert [item["id"] for item in c.verify_guards(control, repo)] == ["R-1"]


def test_nightly_batches_guards_and_preserves_legacy_proofs(fixture, monkeypatch):
    control, repo = fixture
    commit(repo)
    ts = c.iso(datetime.now(UTC))
    proofs = [{}, {"guard": ""}, {"pr": 1}]
    proofs.extend({"guard": f"backend/tests/test_{number}.py"} for number in range(50))
    for number, proof in enumerate(proofs, 1):
        append(control, [
            {"op": "add", "id": f"R-{number}", "kind": "task", "text": "Task", "ts": ts},
            {"op": "done", "id": f"R-{number}", "proof": proof, "ts": ts},
        ])
    run = subprocess.run
    calls = []

    def record(args, **kwargs):
        calls.append(args)
        return run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    missing = c.verify_guards(control, repo, apply=True)
    assert [item["id"] for item in missing] == [f"R-{n}" for n in range(1, len(proofs) + 1) if n != 3]
    assert len(calls) == 3
    assert c.verify_guards(control, repo, apply=True) == []
    assert c.load_state(control)[0]["requirements"]["R-3"]["status"] == "done"


def test_guard_recheck_without_register_does_not_create_it(fixture):
    control, repo = fixture
    assert c.verify_guards(control, repo, apply=True) == []
    assert not c.events_path(control).exists()


def test_trace_check_cited_and_uncited_merges_and_notes(fixture):
    control, repo = fixture
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Richiesta", "specs": ["494"]}])
    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "x").write_text("a", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    for branch, message in (("cited", "Merge pull request #1 from t/impl/494-work"),
                            ("uncited", "Merge pull request #2 from t/other-work")):
        git("checkout", "-qb", branch)
        (repo / "x").write_text(branch, encoding="utf-8")
        git("add", ".")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", branch)
        git("checkout", "-q", "master")
        git("-c", "user.name=t", "-c", "user.email=t@t", "merge", "--no-ff", "-m", message, branch)
    (control / "ledger.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"kind": "note", "id": "n1", "text": "cycle R-1", "ts": "2026-01-01T00:00:00Z"},
        {"kind": "note", "id": "n2", "text": "cycle senza riferimento", "ts": "2026-01-01T00:00:00Z"},
    ]) + "\n", encoding="utf-8")
    found = c.trace_check(control, repo)
    assert {x["kind"] for x in found} == {"pr", "cycle"}
    assert len(found) == 2


def test_stale_and_read_only_projection(fixture, monkeypatch):
    control, repo = fixture
    old = c.iso(datetime.now(UTC) - timedelta(days=40))
    recent = c.iso(datetime.now(UTC))
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Finire il controllo", "lane": "backend", "specs": ["494"], "ts": old},
                     {"op": "add", "id": "R-2", "kind": "task", "text": "Vecchia richiesta", "ts": old},
                     {"op": "add", "id": "R-3", "kind": "task", "text": "Richiesta recente", "ts": recent},
                     {"op": "add", "id": "R-4", "kind": "task", "text": "Richiesta chiusa", "ts": old},
                     {"op": "done", "id": "R-4", "proof": {"guard": "backend/tests/test_guard.py"}, "ts": recent}])
    stale = c.stale_tasks(control, repo)
    assert {x["id"] for x in stale} == {"R-1", "R-2"}
    assert next(x for x in stale if x["id"] == "R-1")["proposal"].startswith("Da fare:")
    assert next(x for x in stale if x["id"] == "R-2")["proposal"].startswith("Da scartare:")
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(control))
    from app.modules.coding.runtime_routes import coding_commitments, router
    assert any(route.path == "/api/coding/commitments" and "GET" in route.methods for route in router.routes)
    data = coding_commitments()
    assert data["available"] and data["counts"]["stale"] == 2
    assert "R-" not in json.dumps(data) and "#" not in json.dumps(data)
    before = c.events_path(control).read_bytes()
    assert before == c.events_path(control).read_bytes()
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(repo / "absent"))
    assert coding_commitments()["available"] is False


def test_stale_lane_requires_recent_task_or_active_spec(fixture):
    control, repo = fixture
    old = (datetime.now(UTC) - timedelta(days=40)).replace(tzinfo=None).isoformat()
    recent = c.iso(datetime.now(UTC))
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Scartare",
                      "lane": "orphan", "ts": old},
                     {"op": "add", "id": "R-2", "kind": "task", "text": "Fare",
                      "lane": "active", "ts": old},
                     {"op": "add", "id": "R-3", "kind": "task", "text": "Recente",
                      "lane": "active", "ts": recent},
                     {"op": "add", "id": "R-4", "kind": "task", "text": "Spec attiva",
                      "lane": "other", "specs": ["494"], "ts": old}])
    proposals = {item["id"]: item["proposal"] for item in c.stale_tasks(control, repo)}
    assert proposals["R-1"].startswith("Da scartare:")
    assert proposals["R-2"].startswith("Da fare:")
    assert proposals["R-4"].startswith("Da fare:")
    assert "R-3" not in proposals


def test_projection_sanitizes_ids_and_absolute_paths():
    from app.modules.coding.commitments_view import _plain
    result = _plain("Vedi req-abcdef12 in /opt/app/file e /home/user/file")
    assert "req-" not in result and "/opt" not in result and "/home" not in result
    assert "opt/app/file" not in result


def test_projection_limits_items_but_preserves_counts(fixture):
    from app.modules.coding.commitments_view import projection
    control, repo = fixture
    old = c.iso(datetime.now(UTC) - timedelta(days=40))
    events = []
    for index in range(615):
        rid = f"R-{index}"
        events.append({"op": "add", "id": rid, "kind": "task", "text": "Richiesta", "ts": old})
        if index >= 205:
            events.append({"op": "done", "id": rid, "proof": {}, "ts": old})
        if index >= 410:
            events.append({"op": "reopen", "id": rid, "reason": "Riaperta", "ts": old})
    append(control, events)
    data = projection(control, repo)
    assert data["counts"]["open"] == data["counts"]["stale"] == 410
    assert data["counts"]["done"] == data["counts"]["reopened"] == 205
    assert len(data["open_items"]) == len(data["stale_items"]) == 200
    assert len(data["done_items"]) == len(data["reopened_items"]) == 200


def test_projection_traces_only_since_first_register_event(fixture, monkeypatch):
    from app.modules.coding.commitments_view import projection
    control, repo = fixture
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Richiesta",
                      "ts": "2026-01-02T00:00:00Z"}])
    seen = []

    def fake_run(args, **_kwargs):
        if args[:2] == ["git", "log"]:
            seen.extend(args)
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert projection(control, repo)["untraced_count"] == 0
    assert "--since=2026-01-02T00:00:00+00:00" in seen


def test_projection_rejects_oversized_register(fixture):
    from app.modules.coding.commitments_view import _MAX_EVENTS_BYTES, projection
    control, repo = fixture
    path = c.events_path(control)
    path.parent.mkdir(parents=True)
    with path.open("wb") as handle:
        handle.truncate(_MAX_EVENTS_BYTES + 1)
    assert projection(control, repo)["available"] is False


def test_digest_tells_why_the_order_changed(fixture):
    control, repo = fixture
    now = datetime.now(UTC)
    append(control, [
        {"op": "add", "id": "R-1", "kind": "task", "text": "Luce nei tubi", "lane": "B", "ts": c.iso(now - timedelta(days=3))},
        {"op": "move", "id": "R-1", "lane": "B", "first": True, "reason": "Vecchio motivo", "ts": c.iso(now - timedelta(days=2))},
        {"op": "move", "id": "R-1", "lane": "B", "first": True, "reason": "La luce serve prima del confronto fra i tubi",
         "ts": c.iso(now - timedelta(hours=1))}])
    lines = observe.commitments_digest_lines(control, repo, now, {})
    assert "Ordine dei lavori cambiato: La luce serve prima del confronto fra i tubi" in lines
    assert not any("Vecchio motivo" in line for line in lines)
    append(control, [{"op": "move", "id": "R-1", "lane": "B", "first": True, "reason": f"Motivo {word}", "ts": c.iso(now)}
                     for word in ("uno", "due", "tre", "quattro")])
    lines = observe.commitments_digest_lines(control, repo, now, {})
    assert all(f"Ordine dei lavori cambiato: Motivo {word}" in lines for word in ("uno", "due", "tre", "quattro"))


def test_digest_lines_are_plain_and_missing_register_is_quiet(fixture):
    control, repo = fixture
    now = datetime.now(UTC)
    assert observe.commitments_digest_lines(control, repo, now, {}) == []
    append(control, [{"op": "add", "id": "R-1", "kind": "task", "text": "Verificare il controllo", "ts": c.iso(now - timedelta(days=40))}])
    state = {}
    lines = observe.commitments_digest_lines(control, repo, now, state)
    assert state["last_guard_check_date"] == now.date().isoformat()
    snap = {"at": c.iso(now), "state": "idle", "mission": {}, "delivered": [], "problems": []}
    digest = observe.digest_text(snap, since=None, merges=[], register_lines=lines + ["R-123 #45 /home/user/x"])
    assert "*Registro richieste:*" in digest
    assert "R-123" not in digest and "#45" not in digest and "/home/user" not in digest


def test_rules_and_waiting_directives_reach_every_copy_named(fixture, monkeypatch):
    control, repo = fixture
    copies = [control.parent / "assistant" / "rules.md", control.parent / "other.md"]
    copies[0].parent.mkdir()
    c.add_requirement(control, kind="rule", text="Before the copies are asked for", origins=["maintainer"])
    assert not copies[1].exists()
    (control / "commitments/rules-copies.txt").write_text("\n".join(map(str, copies)) + "\n/nowhere/at/all.md\n", encoding="utf-8")
    long = "Everything arrives whole. " * 400
    added = c.add_requirement(control, kind="rule", text=long.strip(), origins=["maintainer"])
    first = copies[0].read_text(encoding="utf-8")
    assert first == copies[1].read_text(encoding="utf-8") and first.startswith("# Rules in force: 2")
    assert long.strip() in first and first.index("Everything arrives") < first.index("Before the copies")
    assert first.rstrip().endswith("read the file again in parts.") and added


def test_the_host_rewrites_the_copies_after_a_rule_recorded_where_they_are_out_of_reach(fixture, tmp_path):
    control, _ = fixture
    copy = tmp_path / "chat" / "rules.md"
    c.add_requirement(control, kind="rule", text="First", origins=["maintainer"])
    (control / "commitments/rules-copies.txt").write_text(f"{copy}\n", encoding="utf-8")
    c.add_requirement(control, kind="rule", text="Recorded in the sandbox", origins=["maintainer"])  # the folder does not exist there
    assert not copy.exists()
    copy.parent.mkdir()
    assert c.refresh_rules_copies(control) and "Recorded in the sandbox" in copy.read_text(encoding="utf-8")
    assert not c.refresh_rules_copies(control)  # nothing new: the file is left alone
