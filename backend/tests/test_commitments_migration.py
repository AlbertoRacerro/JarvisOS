"""Spec 495: historical commitment register migration and separate origin/master verification (offline)."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
COMMITMENTS_SCRIPT = SCRIPTS_DIR / "commitments.py"
DEVCTX_SCRIPT = SCRIPTS_DIR / "devctx.py"
OBSERVE_SCRIPT = SCRIPTS_DIR / "relay_observe.py"


def _load_module(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_module("devctx", DEVCTX_SCRIPT)
commitments = _load_module("commitments", COMMITMENTS_SCRIPT)
observe = _load_module("relay_observe", OBSERVE_SCRIPT)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


STATUS_MD = """| Spec | Status | Implementation PR | Name | Depends on | Description |
| --- | --- | --- | --- | --- | --- |
| 495 | ready | — | COMMITMENT-REGISTER-3 | 493, 494 | d |
| 494 | merged | [#12](x) | SYNTH-MERGED | — | d |
"""

MODULES_MD = """# Modules
| Path | Status | Purpose | Routes (UI / all) | AI capabilities | Files wired / backend-only / orphan | LOC |
| --- | --- | --- | ---: | --- | ---: | ---: |
| `backend/app/modules/coding` | live | Coding workspace | 25 / 25 | `dev_read`, `synth_tool` | 12 / 0 / 0 | 8600 |
"""

SYNTH_TEST_PY = """def test_alpha_endpoint():
    assert True


def test_beta_guard():
    assert True
"""

SYNTH_AI_TEST_PY = """def test_ui_ai_reachable():
    assert True
"""

HISTORY_ROUTE = "/workspaces/{workspace_id}/process/drafts/cfd-runs"
HISTORY_TOOL = "jarvis_generic_cfd_read"
HISTORY_ROUTE_PATH = "backend/app/modules/process_stack/draft_routes.py"
HISTORY_TOOL_PATH = "backend/app/modules/agents/hermes/supervisor.py"
HISTORY_ROUTE_SOURCE = """from fastapi import APIRouter
router = APIRouter(prefix='/workspaces/{workspace_id}/process/drafts')
@router.get('/cfd-runs')
def cfd_runs(workspace_id: str):
    return case_runs.list_workspace_pipe_runs(workspace_id)
"""
HISTORY_TOOL_SOURCE = """_TOOL_CAPABILITIES = {
    'jarvis_generic_cfd_read': 'jarvis.generic_cfd_read',
    'jarvis_other_read': 'jarvis.other_read',
}
def dispatch_tool(call, scope):
    if call.capability_id == 'jarvis.generic_cfd_read':
        from app.modules.agents.hermes.generic_cfd_tool import dispatch_generic_cfd_read_tool
        result, error = dispatch_generic_cfd_read_tool(call, scope.workspace_id, error)
    elif call.capability_id == 'jarvis.other_read':
        from app.modules.agents.hermes.other_tool import dispatch_other_tool
        result, error = dispatch_other_tool(call, scope.workspace_id, error)
"""


def test_historical_wiring_requires_matching_route_and_tool_dispatch(mig_env) -> None:
    repo = mig_env["repo"]
    paths = [HISTORY_ROUTE_PATH, HISTORY_TOOL_PATH]
    variants = [
        (HISTORY_ROUTE_SOURCE, HISTORY_TOOL_SOURCE, True),
        (HISTORY_ROUTE_SOURCE.replace("@router.get('/cfd-runs')", "@router.get('/other')"),
         HISTORY_TOOL_SOURCE, False),
        (HISTORY_ROUTE_SOURCE, HISTORY_TOOL_SOURCE.replace(
            "'jarvis_generic_cfd_read': 'jarvis.generic_cfd_read'",
            "'jarvis_generic_cfd_read': 'jarvis.unwired_read'"), False),
        (HISTORY_ROUTE_SOURCE, HISTORY_TOOL_SOURCE.replace(
            "if call.capability_id == 'jarvis.generic_cfd_read':",
            "if call.capability_id == 'jarvis.unrelated_read':"), False),
        (HISTORY_ROUTE_SOURCE, HISTORY_TOOL_SOURCE.replace(
            "result, error = dispatch_generic_cfd_read_tool(call, scope.workspace_id, error)",
            "result, error = dispatch_unrelated_tool(call, scope.workspace_id, error)"), False),
    ]
    for route_source, tool_source, expected in variants:
        head = _commit(repo, {HISTORY_ROUTE_PATH: route_source, HISTORY_TOOL_PATH: tool_source},
                       "check historical wiring fixture")
        assert commitments._historical_wiring(repo, paths, head, HISTORY_ROUTE, HISTORY_TOOL) is expected


class FakeGH:
    def __init__(self) -> None:
        self.open: list[dict] = []
        self.merged: list[dict] = []
        self.views: dict[int, dict] = {}

    def __call__(self, args: list[str]):
        if args[:2] == ["pr", "list"]:
            return [dict(pr) for pr in (self.open if args[3] == "open" else self.merged)]
        if args[:2] == ["pr", "view"]:
            return self.views.get(int(args[2]))
        raise AssertionError(args)


@pytest.fixture()
def mig_env(tmp_path: Path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], check=True)
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    _git(repo, "checkout", "-q", "-b", "master")
    base = _commit(
        repo,
        {
            "docs/specs/STATUS.md": STATUS_MD,
            "docs/MODULES.md": MODULES_MD,
            "backend/app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n",
            "frontend/package.json": '{"name": "jarvisos-frontend"}\n',
            "backend/tests/test_synth_mig.py": SYNTH_TEST_PY,
            "backend/tests/test_synth_ai.py": SYNTH_AI_TEST_PY,
        },
        "base",
    )
    _git(repo, "push", "-q", "origin", "master")
    _git(repo, "fetch", "-q", "origin")
    control = tmp_path / "control"
    (control / "out" / "w1").mkdir(parents=True)
    relay = tmp_path / "relay" / "sessions"
    relay.mkdir(parents=True)
    gh = FakeGH()
    env = devctx.Env(repo=repo, control=control, relay_sessions=relay, gh=gh, processes=lambda: [], gpu=lambda: None)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(devctx, "default_env", lambda repo=None: env)
    return {"env": env, "repo": repo, "control": control, "gh": gh, "base": base}


def _run_cli(control: Path, repo: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, JARVIS_CONTROL_DIR=str(control))
    return subprocess.run(
        [sys.executable, str(COMMITMENTS_SCRIPT), "--control", str(control), "--repo", str(repo), *args],
        cwd=cwd or repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_no_raw_ids_or_paths(text: str) -> None:
    assert not re.search(r"\breq-[0-9a-f]+\b", text), f"raw req id leaked: {text}"
    assert not re.search(r"\bL20\w+\b", text), f"raw ledger id leaked: {text}"
    assert not re.search(r"\bR-[A-Za-z0-9-]+\b", text), f"raw R- id leaked: {text}"
    assert not re.search(r"#\d+\b", text), f"raw #N ref leaked: {text}"
    assert "/home/" not in text and "/tmp/" not in text, f"host path leaked: {text}"


def test_req1_unverified_initial_status_validation_and_open_counting(mig_env) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]

    # _validate_event allows status="unverified" ONLY on task add, rejects on rule and rejects invalid statuses
    assert commitments._validate_event({
        "schema": commitments.SCHEMA, "op": "add", "id": "req-11111111",
        "kind": "task", "text": "Historical task", "status": "unverified",
    }) is None
    assert commitments._validate_event({
        "schema": commitments.SCHEMA, "op": "add", "id": "req-22222222",
        "kind": "rule", "text": "Historical rule", "status": "open",
    }) is None
    assert commitments._validate_event({
        "schema": commitments.SCHEMA, "op": "add", "id": "req-33333333",
        "kind": "rule", "text": "Invalid rule", "status": "unverified",
    }) is not None
    for bad_status in ("done", "superseded", "bogus", 123):
        assert commitments._validate_event({
            "schema": commitments.SCHEMA, "op": "add", "id": "req-44444444",
            "kind": "task", "text": "Invalid task", "status": bad_status,
        }) is not None

    # _build_add_event rejects non-open on rule and unknown status on task
    empty_state = {"requirements": {}, "lanes": {}, "intakes": {}, "reviews": [], "contradictions": []}
    with pytest.raises(ValueError, match="rules must start with status 'open'"):
        commitments._build_add_event(
            empty_state, kind="rule", text="Bad rule", origins=["L20260001"],
            status="unverified", ts="2026-01-01T00:00:00Z",
        )
    with pytest.raises(ValueError, match="invalid initial status"):
        commitments._build_add_event(
            empty_state, kind="task", text="Bad task", origins=["L20260001"],
            status="done", ts="2026-01-01T00:00:00Z",
        )

    # Normal add CLI always emits status="open"
    r_add = _run_cli(control, repo, "add", "--kind", "task", "--origin", "L20260001", "--lane", "core", "Normal task", "--json")
    assert r_add.returncode == 0
    assert json.loads(r_add.stdout)["status"] == "open"

    # Append a raw unverified task event (old timestamp so stale_tasks picks it up)
    old_ts = commitments.iso(env.now - timedelta(days=40))
    with commitments.events_path(control).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "schema": commitments.SCHEMA, "op": "add", "id": "req-unver001",
            "kind": "task", "text": "Unverified legacy task", "origins": ["L20260001"],
            "lane": "core", "status": "unverified", "ts": old_ts,
        }) + "\n")

    # next, list, stale_tasks, devctx summary, and commitments_view projection all count unverified as open
    r_next = _run_cli(control, repo, "next", "--lane", "core", "--json")
    assert [item["id"] for item in json.loads(r_next.stdout)] == [json.loads(r_add.stdout)["id"], "req-unver001"]

    r_list_all = _run_cli(control, repo, "list", "--json")
    assert {item["id"] for item in json.loads(r_list_all.stdout)} >= {"req-unver001"}
    r_list_unv = _run_cli(control, repo, "list", "--status", "unverified", "--json")
    assert [item["id"] for item in json.loads(r_list_unv.stdout)] == ["req-unver001"]

    stale = commitments.stale_tasks(control, repo, now=env.now)
    assert any(s["id"] == "req-unver001" for s in stale)

    packet = devctx.build_packet(env, fetch=True)
    tasks = devctx.packet_parts(packet)[1]["open-tasks.md"]
    assert "[UNVERIFIED]" in tasks
    assert "req-unver001" in tasks

    from app.modules.coding.commitments_view import projection
    proj = projection(control, repo, now=env.now)
    assert proj["counts"]["open"] == 2
    assert any(it["proof_summary"] == "Prova da verificare" for it in proj["open_items"])


def test_migration_cli_uses_selected_repo_relay_evidence(mig_env, tmp_path: Path) -> None:
    env = mig_env["env"]
    wrong = tmp_path / "wrong"
    _git(tmp_path, "init", "-q", str(wrong))
    worktree = tmp_path / "linked"
    _git(env.repo, "worktree", "add", "-q", "--detach", str(worktree))
    original = devctx.record_directive(env, "Keep guard.", source="test", supersedes=None)
    env.now += timedelta(minutes=1)
    prompt = env.repo / ".agent-relay/sessions/s1/turns/t1/prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Replace guard.")
    replacement = devctx.record_directive(
        env, prompt.read_text(), source="relay s1", supersedes=[original["id"]],
    )
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps([
        {"directive_id": original["id"], "resolution": "superseded", "superseded_by": replacement["id"]},
        {"directive_id": replacement["id"], "points": [
            {"point": "p1", "link": "new", "kind": "rule", "text": "Replace guard"},
        ]},
    ]))
    args = ("migrate-history", str(mapping), "--json")
    rejected = _run_cli(env.control, wrong, *args, cwd=env.repo)
    assert rejected.returncode != 0
    assert "active directive" in rejected.stderr
    assert not commitments.events_path(env.control).exists()

    applied = _run_cli(env.control, worktree, *args, cwd=wrong)
    assert applied.returncode == 0, applied.stderr
    assert json.loads(applied.stdout)["events_written"] > 0
    state, _ = commitments.load_state(env.control)
    assert set(state["intakes"]) == {replacement["id"]}


def test_missing_relay_prompt_cannot_supersede_directive(mig_env) -> None:
    env = mig_env["env"]
    original = devctx.record_directive(env, "Keep beta guard.", source="test", supersedes=None, author="test")
    env.now += timedelta(minutes=1)
    replacement = devctx.record_directive(
        env, "Replace beta guard.", source="relay s1", supersedes=[original["id"]], author="test",
    )
    assert devctx.superseded_directive_ids([original, replacement], [], control=env.control) == set()

    mapping = env.control / "mapping.json"
    mapping.write_text(json.dumps([{"directive_id": original["id"], "resolution": "superseded"}]))
    with pytest.raises(ValueError, match="active directive"):
        commitments.migrate_history(env.control, mapping)
    assert not commitments.events_path(env.control).exists()


@pytest.mark.parametrize("kind", ["decision", "retracted", "modified"])
def test_invalid_replacement_keeps_original_active(mig_env, kind):
    env = mig_env["env"]
    original = devctx.record_directive(env, "Keep guard.", source="test", supersedes=None)
    env.now += timedelta(minutes=1)
    prompt = env.relay_sessions / "s1" / "turns" / "t1" / "prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("Replace guard.")
    if kind == "decision":
        devctx.append_entry(env, devctx.make_entry(env, kind, "Replace guard.", supersedes=[original["id"]]))
    else:
        replacement = devctx.record_directive(env, "Replace guard.", source="relay s1", supersedes=[original["id"]])
        if kind == "retracted":
            env.now += timedelta(minutes=1)
            devctx.retract_directive(env, replacement["id"], reason="Withdrawn")
        else:
            Path(replacement["directive"]["path"]).write_text("Changed.")
    mapping = env.control / "mapping.json"
    mapping.write_text(json.dumps([{"directive_id": original["id"], "resolution": "superseded"}]))
    with pytest.raises(ValueError, match="active directive"):
        commitments.migrate_history(env.control, mapping)
    assert not commitments.events_path(env.control).exists()


def test_ac1_100_percent_coverage_fail_closed_and_formats(mig_env, tmp_path: Path) -> None:
    env, control = mig_env["env"], mig_env["control"]

    d1 = devctx.record_directive(
        env,
        "1. Build alpha endpoint.\n2. Enforce beta guard always.",
        source="test", supersedes=None, author="test",
    )
    env.now = env.now + timedelta(minutes=1)
    d_sup = devctx.record_directive(
        env, "1. Old superseded ask.", source="test", supersedes=None, author="test",
    )
    env.now = env.now + timedelta(minutes=1)
    prompt = env.relay_sessions / "s1" / "turns" / "turn-001" / "prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text(
        "- Enable offline solver deterministic mode.\n- Snapshot ledger archive nightly.", encoding="utf-8",
    )
    d2 = devctx.record_directive(
        env, prompt.read_text(encoding="utf-8"),
        source="relay s1", supersedes=[d_sup["id"]], author="test",
    )
    env.now = env.now + timedelta(minutes=1)
    d_future = devctx.record_directive(
        env, "1. Post-cutoff directive ask.", source="test", supersedes=None, author="test",
    )
    cutoff_ts = commitments.iso(d2_dt := (env.now - timedelta(seconds=30)))
    assert d2_dt is not None

    valid_d1 = {
        "directive_id": d1["id"],
        "group": "Sicurezza",
        "points": [
            {"point": "1", "link": "new", "kind": "task", "text": "Build alpha endpoint", "lane": "backend"},
            {"point": "2", "link": "new", "kind": "rule", "text": "Enforce beta guard always"},
        ],
    }
    valid_d2 = {
        "directive_id": d2["id"],
        "group": "Archivio",
        "points": [
            {"point": "p1", "link": "new", "kind": "rule", "text": "Enable offline solver deterministic mode"},
            {"point": "p2", "link": "new", "kind": "task", "text": "Snapshot ledger archive nightly", "lane": "ops"},
        ],
    }
    valid_sup_res = {"directive_id": d_sup["id"], "resolution": "superseded", "superseded_by": d2["id"]}

    # 1. Missing active directive (d2 missing) -> fails closed, zero writes
    missing_file = tmp_path / "missing_dir.json"
    missing_file.write_text(json.dumps([valid_d1]), encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        commitments.migrate_history(control, missing_file, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 2. Unknown directive ID -> fails closed, zero writes
    unknown_file = tmp_path / "unknown_dir.json"
    unknown_file.write_text(json.dumps([
        valid_d1, valid_d2, {"directive_id": "L20999999999999-dead", "points": [{"point": "1", "link": "new", "text": "x"}]},
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown directive"):
        commitments.migrate_history(control, unknown_file, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 3. Superseded directive without explicit resolution -> fails closed, zero writes
    sup_unresolved = tmp_path / "sup_unresolved.json"
    sup_unresolved.write_text(json.dumps([
        valid_d1, valid_d2,
        {"directive_id": d_sup["id"], "points": [{"point": "1", "link": "new", "text": "Old superseded ask"}]},
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="superseded directive.*without explicit resolution"):
        commitments.migrate_history(control, sup_unresolved, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    wrong_source = tmp_path / "wrong_source.json"
    wrong_source.write_text(json.dumps([valid_d1, valid_d2, {**valid_sup_res, "superseded_by": d1["id"]}]))
    with pytest.raises(ValueError, match="no verified replacement"):
        commitments.migrate_history(control, wrong_source, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 4. Missing numbered point -> fails closed
    bad_pt = tmp_path / "bad_pt.json"
    bad_pt.write_text(json.dumps([
        {"directive_id": d1["id"], "points": [valid_d1["points"][0]]},
        valid_d2,
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="numbered points"):
        commitments.migrate_history(control, bad_pt, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 5. Unanchored point -> fails closed
    unanchored = tmp_path / "unanchored.json"
    unanchored.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "points": [
                valid_d1["points"][0],
                {"point": "2", "link": "new", "kind": "rule", "text": "Completely unrelated styling rule"},
            ],
        },
        valid_d2,
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="not anchored"):
        commitments.migrate_history(control, unanchored, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 6. Legacy unnumbered unit gap -> fails closed
    legacy_gap = tmp_path / "legacy_gap.json"
    legacy_gap.write_text(json.dumps([
        valid_d1,
        {"directive_id": d2["id"], "points": [valid_d2["points"][0]]},
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="distinct source units"):
        commitments.migrate_history(control, legacy_gap, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 7. Secret rejection -> fails closed
    secret_file = tmp_path / "secret.json"
    secret_file.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "group": "api_" + "key=" + "secret123456789",
            "points": valid_d1["points"],
        },
        valid_d2,
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="secret"):
        commitments.migrate_history(control, secret_file, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()

    # 8. Tampered directive file (sha256 mismatch) -> fails closed
    d1_path = Path(d1["directive"]["path"])
    orig_bytes = d1_path.read_bytes()
    d1_path.write_text("1. Tampered directive content.\n2. Enforce beta guard always.", encoding="utf-8")
    valid_bundle = tmp_path / "valid_dir"
    valid_bundle.mkdir()
    (valid_bundle / "requirements.jsonl").write_text(
        "\n".join(json.dumps(x) for x in [valid_d1, valid_d2, valid_sup_res]) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="sha256 mismatch"):
        commitments.migrate_history(control, valid_bundle, cutoff_ts=cutoff_ts)
    assert not commitments.events_path(control).exists()
    d1_path.write_bytes(orig_bytes)

    # 9. Valid migration via directory/requirements.jsonl with cutoff_ts succeeds!
    # Also test per-directive .json directory format with --dry-run first
    per_dir = tmp_path / "per_dir"
    per_dir.mkdir()
    (per_dir / "01.json").write_text(json.dumps(valid_d1), encoding="utf-8")
    (per_dir / "02.json").write_text(json.dumps(valid_d2), encoding="utf-8")
    (per_dir / "03.json").write_text(json.dumps(valid_sup_res), encoding="utf-8")
    dry_rep, _ = commitments.migrate_history(control, per_dir, dry_run=True, cutoff_ts=cutoff_ts)
    assert dry_rep["dry_run"] is True
    assert not commitments.events_path(control).exists()

    live_rep, _ = commitments.migrate_history(control, valid_bundle, cutoff_ts=cutoff_ts)
    assert live_rep["directives_imported"] == 2
    assert live_rep["totals"] == dry_rep["totals"]
    assert live_rep["groups"] == dry_rep["groups"]

    # Post-cutoff directive remains unintaken in devctx
    packet = devctx.build_packet(env, fetch=True)
    assert [d["id"] for d in packet["commitments"]["unintaken_directives"]] == [d_future["id"]]


def test_ac2_dry_run_crash_recovery_idempotent_restart_and_conflict(mig_env, tmp_path: Path) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]

    d1 = devctx.record_directive(env, "1. Build alpha service.", source="test", supersedes=None, author="test")
    env.now = env.now + timedelta(minutes=1)
    d2 = devctx.record_directive(env, "1. Keep beta rule active.", source="test", supersedes=None, author="test")

    bundle = tmp_path / "bundle.jsonl"
    records = [
        {
            "directive_id": d1["id"],
            "group": "Servizi",
            "points": [{"point": "1", "link": "new", "kind": "task", "text": "Build alpha service", "lane": "backend"}],
        },
        {
            "directive_id": d2["id"],
            "group": "Regole",
            "points": [{"point": "1", "link": "new", "kind": "rule", "text": "Keep beta rule active"}],
        },
    ]
    bundle.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    # --dry-run creates neither events.jsonl nor commitments directory
    r_dry = _run_cli(control, repo, "migrate-history", str(bundle), "--dry-run", "--json")
    assert r_dry.returncode == 0, r_dry.stderr
    dry_data = json.loads(r_dry.stdout)
    assert dry_data["dry_run"] is True
    assert dry_data["events_written"] == 0
    assert dry_data["totals"] == {"da_verificare": 1, "aperte": 0, "chiuse_con_prova": 0, "regole_attive": 1}
    assert not commitments.events_path(control).exists()
    assert not (control / "commitments").exists()

    # Simulate an interrupted partial-tx and truncated line in events.jsonl
    ev_path = commitments.events_path(control)
    ev_path.parent.mkdir(parents=True, exist_ok=True)
    orphan_tx = (
        json.dumps({
            "schema": commitments.SCHEMA, "op": "add", "id": "req-crash001", "kind": "task",
            "text": "Build alpha service", "origins": [d1["id"]], "lane": "backend",
            "status": "unverified", "tx": "tx-crashed", "ts": "2026-01-01T00:00:00Z",
        }) + "\n"
        + json.dumps({
            "schema": commitments.SCHEMA, "op": "intake", "directive_id": d1["id"],
            "points": ["1"], "tx": "tx-crashed", "ts": "2026-01-01T00:00:00Z",
        }) + "\n"
        + '{"schema":"commitments.v1","op":"add","id":"req-torn'
    ).encode("utf-8")
    ev_path.write_bytes(orphan_tx)

    # Live apply ignores uncommitted tx, repairs tail, and imports both directives cleanly
    r_apply = _run_cli(control, repo, "migrate-history", str(bundle), "--batch-id", "batch-1", "--json")
    assert r_apply.returncode == 0, r_apply.stderr
    apply_data = json.loads(r_apply.stdout)
    assert apply_data["dry_run"] is False
    assert apply_data["directives_imported"] == 2
    assert apply_data["directives_skipped"] == 0
    assert apply_data["totals"] == dry_data["totals"]
    assert apply_data["groups"] == dry_data["groups"]
    _assert_no_raw_ids_or_paths(r_apply.stdout)

    state1, _ = commitments.load_state(control)
    assert "req-crash001" not in state1["requirements"]
    assert len(state1["requirements"]) == 2
    bytes_after_first = ev_path.read_bytes()

    # Re-run identical bundle -> 0 new events, 2 skipped
    r_rerun = _run_cli(control, repo, "migrate-history", str(bundle), "--json")
    assert r_rerun.returncode == 0, r_rerun.stderr
    rerun_data = json.loads(r_rerun.stdout)
    assert rerun_data["directives_imported"] == 0
    assert rerun_data["directives_skipped"] == 2
    assert rerun_data["events_written"] == 0
    assert ev_path.read_bytes() == bytes_after_first

    # Partial continuation: add d3, re-run bundle with d1, d2, d3 -> skips d1/d2, imports only d3
    env.now = env.now + timedelta(minutes=1)
    d3 = devctx.record_directive(env, "1. Add gamma monitor.", source="test", supersedes=None, author="test")
    records_3 = [
        *records,
        {
            "directive_id": d3["id"],
            "group": "Servizi",
            "points": [{"point": "1", "link": "new", "kind": "task", "text": "Add gamma monitor", "lane": "backend"}],
        },
    ]
    bundle.write_text("\n".join(json.dumps(r) for r in records_3) + "\n", encoding="utf-8")
    r_cont, _ = commitments.migrate_history(control, bundle)
    assert r_cont["directives_imported"] == 1
    assert r_cont["directives_skipped"] == 2
    assert len(commitments.load_state(control)[0]["requirements"]) == 3

    # Conflicting re-import on d1 (changed text) -> explicit refusal, zero writes
    bytes_before_conflict = ev_path.read_bytes()
    conflict_records = [
        {
            "directive_id": d1["id"],
            "group": "Servizi",
            "points": [{"point": "1", "link": "new", "kind": "task", "text": "Build alpha service modified", "lane": "backend"}],
        },
        *records_3[1:],
    ]
    conflict_file = tmp_path / "conflict.json"
    conflict_file.write_text(json.dumps(conflict_records), encoding="utf-8")
    with pytest.raises(ValueError, match="conflicting intake record"):
        commitments.migrate_history(control, conflict_file)
    assert ev_path.read_bytes() == bytes_before_conflict


def test_ac3_unverified_status_live_rules_and_immutable_provenance(mig_env, tmp_path: Path) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]

    d1 = devctx.record_directive(
        env,
        "1. Implement alpha endpoint.\n2. Never bypass proof gates.",
        source="relay-1", supersedes=None, author="maintainer",
    )
    mapping_file = tmp_path / "map.json"
    mapping_file.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "group": "Sicurezza e API",
            "claimed_done": True,
            "evidence_hint": {"pr": 12, "note": "storica"},
            "points": [
                {
                    "point": "1",
                    "link": "new",
                    "kind": "task",
                    "text": "Implement alpha endpoint",
                    "lane": "backend",
                    "specs": ["495"],
                    "done_criterion": "endpoint tested",
                },
                {
                    "point": "2",
                    "link": "new",
                    "kind": "rule",
                    "text": "Never bypass proof gates",
                },
            ],
        }
    ]), encoding="utf-8")

    rep, _ = commitments.migrate_history(control, mapping_file, batch_id="batch-prov")
    assert rep["tasks_created"] == 1
    assert rep["rules_created"] == 1
    assert rep["contradictions_it"]  # precheck warns claimed_done task is still unverified

    state, _ = commitments.load_state(control)
    task = next(r for r in state["requirements"].values() if r["kind"] == "task")
    rule = next(r for r in state["requirements"].values() if r["kind"] == "rule")

    # Even with claimed_done=True, imported historical task starts unverified, NEVER done; rule starts live open
    assert task["status"] == "unverified"
    assert task["origins"] == [d1["id"]]
    assert task["specs"] == ["495"]
    assert task["migration_batch"] == "batch-prov"
    assert task["mapping_digest"] == rep["mapping_digest"]
    assert task["group"] == "Sicurezza e API"
    assert task["claimed_done"] is True
    assert task["evidence_hint"] == {"pr": 12, "note": "storica"}
    assert task["text"] == "Implement alpha endpoint"

    assert rule["status"] == "open"
    assert rule["migration_batch"] == "batch-prov"
    assert rule["group"] == "Sicurezza e API"
    assert rule["text"] == "Never bypass proof gates"

    # Pure replay preserves exact state and provenance
    events, warnings = commitments.read_events(control)
    assert not warnings
    assert commitments.replay(events) == state

    # devctx recover drops unintaken directive and shows [UNVERIFIED] + live rule
    packet = devctx.build_packet(env, fetch=True)
    assert packet["commitments"]["unintaken_directives"] == []
    rendered = devctx.render(packet)
    assert "## Unintaken directives (pending intake)" not in rendered
    assert "[UNVERIFIED]" in devctx.packet_parts(packet)[1]["open-tasks.md"]
    assert "Never bypass proof gates" in rendered

    # Normal add still emits open
    normal_ev, _ = commitments.add_requirement(
        control, kind="task", text="Normal post-migration task", origins=[d1["id"]], lane="backend",
    )
    assert normal_ev["status"] == "open"

    # commitments_view projection counts unverified under open with "Prova da verificare"
    from app.modules.coding.commitments_view import projection
    proj = projection(control, repo, now=env.now)
    assert proj["counts"]["open"] == 2
    assert proj["counts"]["rules"] == 1
    assert any(it["proof_summary"] == "Prova da verificare" for it in proj["open_items"])


def test_ac4_verify_history_against_origin_master_gates_and_contradictions(mig_env, tmp_path: Path) -> None:
    env, control, repo, gh = mig_env["env"], mig_env["control"], mig_env["repo"], mig_env["gh"]

    d1 = devctx.record_directive(
        env,
        "1. Implement alpha endpoint.\n2. Implement beta guard.\n3. Render gamma UI widget.\n4. Fix delta cache.",
        source="test", supersedes=None, author="test",
    )
    mapping = tmp_path / "map.json"
    mapping.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "group": "Motore",
            "points": [
                {
                    "point": "1", "alias": "t_alpha", "link": "new",
                    "kind": "task", "text": "Implement alpha endpoint", "lane": "backend", "specs": ["494"],
                    "claimed_done": True,
                },
                {
                    "point": "2", "alias": "t_beta", "link": "new",
                    "kind": "task", "text": "Implement beta guard", "lane": "backend",
                    "claimed_done": True,
                    "evidence_hint": "backend/tests/test_only_local_branch.py",
                },
                {
                    "point": "3", "alias": "t_ui", "link": "new",
                    "kind": "task", "text": "Render gamma UI widget", "lane": "frontend", "surface": "ui",
                },
                {
                    "point": "4", "alias": "t_delta", "link": "new",
                    "kind": "task", "text": "Fix delta cache", "lane": "backend",
                    "evidence_hint": {"pr": 901, "guard": "backend/tests/test_missing.py"},
                },
            ],
        }
    ]), encoding="utf-8")
    commitments.migrate_history(control, mapping)

    # Create a file ONLY on a local unmerged branch (NOT on origin/master)
    _git(repo, "checkout", "-qb", "feat/local-only")
    _commit(
        repo,
        {"backend/tests/test_only_local_branch.py": "def test_local_only():\n    assert True\n"},
        "local only test",
    )

    gh.views[12] = {
        "number": 12,
        "state": "MERGED",
        "title": "Implement spec 494",
        "headRefName": "impl/494-synth",
        "files": [],
    }
    gh.views[901] = {"number": 901, "state": "OPEN", "title": "Fix delta cache", "headRefName": "fix/delta"}
    gh.views[902] = {
        "number": 902,
        "state": "MERGED",
        "title": f"Render gamma UI widget ({d1['id']})",
        "headRefName": "impl/ui-gamma",
        "files": [],
    }
    gh.views[903] = {
        "number": 903,
        "state": "MERGED",
        "title": f"Implement beta guard ({d1['id']})",
        "headRefName": "impl/beta",
        "files": [],
    }

    # Passing UI execution evidence dir
    ui_dir = tmp_path / "ui-ev"
    ui_dir.mkdir()
    (ui_dir / "walk.json").write_text(json.dumps({"pass": True, "errors": []}), encoding="utf-8")

    state_before, _ = commitments.load_state(control)
    id_alpha = state_before["intakes"][d1["id"]]["entries"][0]["req_id"]
    id_beta = state_before["intakes"][d1["id"]]["entries"][1]["req_id"]
    id_ui = state_before["intakes"][d1["id"]]["entries"][2]["req_id"]
    id_delta = state_before["intakes"][d1["id"]]["entries"][3]["req_id"]

    # Proofs bundle:
    # - t_alpha: valid PR #12 (spec 494 merged in origin/master STATUS.md), test & guard on origin/master -> PASS
    # - t_beta: cites test_only_local_branch.py (exists on local branch, NOT on origin/master!) -> FAIL
    # - t_ui: valid PR #902, valid external UI evidence + AI test on origin/master + cap guard -> PASS
    # - t_delta: no proof supplied, has claimed_done=False & bad evidence_hint -> stays unverified + contradiction
    proofs_file = tmp_path / "proofs.json"
    proofs_file.write_text(json.dumps([
        {
            "req_id": id_alpha,
            "pr": 12,
            "test": "backend/tests/test_synth_mig.py::test_alpha_endpoint",
            "guard": "backend/tests/test_synth_mig.py::test_beta_guard",
        },
        {
            "req_id": id_beta,
            "pr": 903,
            "test": "backend/tests/test_only_local_branch.py::test_local_only",
            "guard": "backend/tests/test_only_local_branch.py::test_local_only",
        },
        {
            "req_id": id_ui,
            "pr": 902,
            "ui_evidence": str(ui_dir),
            "ai_evidence": "backend/tests/test_synth_ai.py::test_ui_ai_reachable",
            "guard": "cap:dev_read",
        },
    ]), encoding="utf-8")

    # Dry inspection (apply=False) writes zero events
    bytes_before = commitments.events_path(control).read_bytes()
    dry_vh, _ = commitments.verify_history(control, repo, proofs=proofs_file, apply=False, gh=gh)
    assert dry_vh["verified_count"] == 2
    assert dry_vh["still_unverified_count"] == 2
    assert dry_vh["contradiction_count"] >= 2
    assert dry_vh["events_written"] == 0
    assert commitments.events_path(control).read_bytes() == bytes_before

    # Apply mode transitions ONLY t_alpha and t_ui to done, keeps t_beta and t_delta unverified, records contradictions
    apply_vh, _ = commitments.verify_history(control, repo, proofs=proofs_file, apply=True, gh=gh)
    assert apply_vh["verified_count"] == 2
    assert apply_vh["still_unverified_count"] == 2
    assert apply_vh["events_written"] >= 4  # 2 done + >=2 contradictions
    _assert_no_raw_ids_or_paths(json.dumps(apply_vh, ensure_ascii=False))

    state_after, _ = commitments.load_state(control)
    assert state_after["requirements"][id_alpha]["status"] == "done"
    assert state_after["requirements"][id_ui]["status"] == "done"
    assert state_after["requirements"][id_beta]["status"] == "unverified"
    assert state_after["requirements"][id_delta]["status"] == "unverified"
    assert len([c for c in state_after["contradictions"] if not c["resolved"]]) >= 2

    # Idempotent re-run records 0 duplicate contradiction events
    rerun_vh, _ = commitments.verify_history(control, repo, proofs=proofs_file, apply=True, gh=gh)
    assert rerun_vh["events_written"] == 0

    # Now push test_only_local_branch.py to origin/master and re-verify t_beta -> transitions to done and resolves contradiction!
    _git(repo, "push", "-q", "origin", "feat/local-only:master")
    _git(repo, "fetch", "-q", "origin")
    pass_beta_file = tmp_path / "proof_beta.json"
    pass_beta_file.write_text(json.dumps([{
        "req_id": id_beta,
        "pr": 903,
        "test": "backend/tests/test_only_local_branch.py::test_local_only",
        "guard": "backend/tests/test_only_local_branch.py::test_local_only",
    }]), encoding="utf-8")
    beta_vh, _ = commitments.verify_history(control, repo, proofs=pass_beta_file, apply=True, gh=gh)
    assert beta_vh["verified_count"] == 1
    state_final, _ = commitments.load_state(control)
    assert state_final["requirements"][id_beta]["status"] == "done"
    # t_beta's contradiction is now resolved
    assert all(c["resolved"] for c in state_final["contradictions"] if c.get("req_id") == id_beta)

    # CLI verify-history works and emits zero raw IDs/paths
    r_cli = _run_cli(control, repo, "verify-history", "--repo", str(repo))
    assert r_cli.returncode == 0, r_cli.stderr
    _assert_no_raw_ids_or_paths(r_cli.stdout)


def test_registered_pytest_accepts_verbose_progress_and_warning_counts() -> None:
    selected = "backend/tests/test_packs.py::test_zero_packs_gives_generic_defaults"
    job = {"argv": ["python3", "-m", "pytest", "-vv", selected]}
    log = ("============================= test session starts ==============================\n"
           "collecting ... collected 1 item\n\n"
           f"{selected} PASSED [100%]\n\n"
           "=============================== warnings summary ===============================\n"
           "starlette/testclient.py:40: DeprecationWarning: deprecated alias\n"
           "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html\n"
           "========================= 1 passed, 1 warning in 0.28s =========================\n"
           "[relay-jobs] succeeded (exit 0)\n")
    commitments._verify_registered_pytest(job, log, [selected])
    commitments._verify_registered_pytest(
        job, log.replace("1 warning", "2 warnings"), [selected],
    )
    for bad_log in (
        log.replace(f"{selected} PASSED [100%]", f"{selected} SKIPPED [100%]"),
        log.replace(f"{selected} PASSED [100%]", f"{selected} FAILED [100%]"),
        log.replace(f"{selected} PASSED [100%]", "other::test PASSED [100%]"),
        log.replace(f"{selected} PASSED [100%]", f"{selected} PASSED [50%]\nother::test PASSED [100%]"),
        log.replace("1 passed, 1 warning", "1 passed, 1 skipped, 1 warning"),
        log.replace("1 passed, 1 warning", "1 passed, 1 deselected, 1 warning"),
    ):
        with pytest.raises(ValueError):
            commitments._verify_registered_pytest(job, bad_log, [selected])
    with pytest.raises(ValueError, match="command differs"):
        commitments._verify_registered_pytest(
            {"argv": ["python3", "-m", "pytest", "-vv", "other::test"]}, log, [selected],
        )


@pytest.mark.parametrize("basis", ["test", "reachability"])
def test_pre_v2_imported_history_proof_requires_current_head_execution(
    mig_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, basis: str,
) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]
    monkeypatch.setattr(commitments, "V2_ROOT", mig_env["base"])
    cutoff = datetime.fromisoformat(_git(repo, "show", "-s", "--format=%cI", mig_env["base"]))
    env.now = cutoff - timedelta(days=1)
    directive = devctx.record_directive(env, "1. Deliver alpha endpoint.", source="test", supersedes=None)
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps([{"directive_id": directive["id"], "points": [
        {"point": "1", "link": "new", "kind": "task", "text": "Deliver alpha endpoint", "lane": "backend"},
    ]}]), encoding="utf-8")
    commitments.migrate_history(control, mapping)
    state, _ = commitments.load_state(control)
    req_id = next(iter(state["requirements"]))
    _commit(repo, {"backend/app/history_marker.py": "READY = True\n"}, "post root head")
    _git(repo, "push", "-q", "origin", "master")
    _git(repo, "fetch", "-q", "origin")
    head = _git(repo, "rev-parse", "origin/master")
    proof = {"req_id": req_id, "guard": "backend/tests/test_synth_mig.py::test_beta_guard"}
    proof["coverage_review"] = {"req_id": req_id, "reviewer": "independent reviewer",
                                "rationale": "The selected runtime checks cover the alpha endpoint."}
    job_id = "j-20261221T000000Z-a1b2c3"
    proof["job_id"] = job_id
    jobs = tmp_path / "jobs-root" / "jobs"
    jobs.mkdir(parents=True)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(jobs.parent))
    if basis == "test":
        proof["test"] = "backend/tests/test_synth_mig.py::test_alpha_endpoint"
        selected = [proof["test"]]
    else:
        _commit(repo, {HISTORY_ROUTE_PATH: HISTORY_ROUTE_SOURCE,
                       HISTORY_TOOL_PATH: HISTORY_TOOL_SOURCE,
                       "backend/tests/test_history_runtime.py":
                       f"def test_route():\n    client.get('{HISTORY_ROUTE}')\n\n"
                       f"def test_tool():\n    dispatch_tool('{HISTORY_TOOL}')\n"},
                "wire historical reachability")
        _git(repo, "push", "-q", "origin", "master")
        _git(repo, "fetch", "-q", "origin")
        head = _git(repo, "rev-parse", "origin/master")
        proof.update({"implementation": [HISTORY_ROUTE_PATH, HISTORY_TOOL_PATH],
                      "route": HISTORY_ROUTE, "ai_tool": HISTORY_TOOL,
                      "route_test": "backend/tests/test_history_runtime.py::test_route",
                      "ai_tool_test": "backend/tests/test_history_runtime.py::test_tool"})
        selected = [proof["route_test"], proof["ai_tool_test"]]
    argv = ["python3", "-m", "pytest", "-vv", *selected]
    log_path = jobs / f"{job_id}.log"
    job = {"schema": "relay-jobs.v1", "id": job_id, "status": "succeeded", "exit_code": 0,
           "cwd": str(repo.resolve()), "git": {"head": head, "dirty": False},
           "authority": req_id, "argv": argv, "log": str(log_path)}

    def write_job() -> None:
        (jobs / f"{job_id}.json").write_text(json.dumps(job), encoding="utf-8")
        log_path.write_text("\n".join([*(f"{name} PASSED" for name in selected),
                                       f"====== {len(selected)} passed in 0.01s ======",
                                       "[relay-jobs] succeeded (exit 0)"]) + "\n", encoding="utf-8")

    write_job()
    result, _ = commitments.verify_history(control, repo, proofs=[{k: v for k, v in proof.items()
                                                              if k != "job_id"}])
    assert result["verified_count"] == 0
    forged = tmp_path / "self_authored.json"
    forged.write_text(json.dumps({"head": head, "passed": True, "exit_code": 0,
                                  "command": "pytest", "tests": [
                                      {"nodeid": name, "outcome": "passed"} for name in selected]}),
                      encoding="utf-8")
    result, _ = commitments.verify_history(control, repo, proofs=[{
        **proof, "job_id": "", "execution_evidence": str(forged)}])
    assert result["verified_count"] == 0
    for bad_review in ({"req_id": "unrelated", "reviewer": "reviewer", "rationale": "covered"},
                       {"req_id": req_id, "reviewer": "", "rationale": "covered"}):
        result, _ = commitments.verify_history(control, repo, proofs=[{
            **proof, "coverage_review": bad_review}])
        assert result["verified_count"] == 0
    for changed in ({"git": {"head": mig_env["base"], "dirty": False}},
                    {"git": {"head": head, "dirty": True}}, {"exit_code": 1},
                    {"argv": ["python3", "-m", "pytest", "-vv", "other::test"]}):
        original = dict(job)
        job.update(changed)
        write_job()
        result, _ = commitments.verify_history(control, repo, proofs=[proof])
        assert result["verified_count"] == 0
        job = original
    write_job()
    for bad_log in ("", f"{selected[0]} SKIPPED\n====== 1 skipped ======\n",
                    "other::test PASSED\n====== 1 passed in 0.01s ======\n"):
        log_path.write_text(bad_log + "[relay-jobs] succeeded (exit 0)\n", encoding="utf-8")
        result, _ = commitments.verify_history(control, repo, proofs=[proof])
        assert result["verified_count"] == 0
    write_job()
    result, _ = commitments.verify_history(control, repo, proofs=[proof], apply=True)
    assert result["verified_count"] == 1
    state, _ = commitments.load_state(control)
    stored = state["requirements"][req_id]["proof"]
    assert stored["guard"] == proof["guard"]
    assert stored["exact_head"] == head
    assert stored["restart_commit"] == mig_env["base"]
    assert stored["exact_head"] != stored["restart_commit"]
    assert stored["note"] == "consegnato prima della v2"


def test_pre_v2_exception_rejects_ambiguous_or_post_v2_origin(mig_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]
    monkeypatch.setattr(commitments, "V2_ROOT", mig_env["base"])
    cutoff = datetime.fromisoformat(_git(repo, "show", "-s", "--format=%cI", mig_env["base"]))
    env.now = cutoff + timedelta(days=1)
    directive = devctx.record_directive(env, "1. Deliver alpha endpoint.", source="test", supersedes=None)
    mapping = tmp_path / "mapping.json"
    mapping.write_text(json.dumps([{"directive_id": directive["id"], "points": [
        {"point": "1", "link": "new", "kind": "task", "text": "Deliver alpha endpoint", "lane": "backend"},
    ]}]), encoding="utf-8")
    commitments.migrate_history(control, mapping)
    state, _ = commitments.load_state(control)
    req = next(iter(state["requirements"].values()))
    assert not commitments._pre_v2_imported_task(control, repo, req)
    report_path = tmp_path / "execution.json"
    test_ref = "backend/tests/test_synth_mig.py::test_alpha_endpoint"
    report_path.write_text(json.dumps({
        "head": _git(repo, "rev-parse", "origin/master"), "passed": True,
        "exit_code": 0, "command": "pytest " + test_ref, "test": test_ref,
    }), encoding="utf-8")
    result, _ = commitments.verify_history(control, repo, proofs=[{
        "req_id": req["id"], "test": test_ref,
        "guard": "backend/tests/test_synth_mig.py::test_beta_guard",
        "execution_evidence": str(report_path),
    }])
    assert result["verified_count"] == 0
    req["origins"] = ["missing-origin"]
    assert not commitments._pre_v2_imported_task(control, repo, req)
    req["origins"] = [directive["id"]]
    req.pop("migration_batch")
    assert not commitments._pre_v2_imported_task(control, repo, req)


def test_ac5_cross_directive_chains_review_intake_move_and_post_intake(mig_env, tmp_path: Path) -> None:
    env, control = mig_env["env"], mig_env["control"]

    d1 = devctx.record_directive(
        env,
        "1. Create base pipeline task.\n2. Old pipeline cache rule.",
        source="test", supersedes=None, author="test",
    )
    env.now = env.now + timedelta(minutes=1)
    d2 = devctx.record_directive(
        env,
        "1. Keep base pipeline task.\n2. Replace pipeline cache rule with deterministic cache.\n3. Add second pipeline task.",
        source="test", supersedes=None, author="test",
    )

    bundle = tmp_path / "chains.json"
    bundle.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "group": "Pipeline",
            "points": [
                {"point": "1", "alias": "base-task", "link": "new", "kind": "task", "text": "Create base pipeline task", "lane": "backend"},
                {"point": "2", "alias": "old-rule", "link": "new", "kind": "rule", "text": "Old pipeline cache rule"},
            ],
        },
        {
            "directive_id": d2["id"],
            "group": "Pipeline",
            "points": [
                {"point": "1", "link": "covered", "req_id": "base-task"},
                {
                    "point": "2", "link": "replaces", "replaces_ids": ["old-rule"], "reason": "upgraded to deterministic cache",
                    "kind": "rule", "text": "Replace pipeline cache rule with deterministic cache",
                },
                {
                    "point": "3", "link": "new", "kind": "task", "text": "Add second pipeline task",
                    "lane": "backend", "after": "base-task",
                },
            ],
        },
    ]), encoding="utf-8")

    commitments.migrate_history(control, bundle)
    state, _ = commitments.load_state(control)

    base_id = state["intakes"][d1["id"]]["entries"][0]["req_id"]
    old_rule_id = state["intakes"][d1["id"]]["entries"][1]["req_id"]
    new_rule_id = state["intakes"][d2["id"]]["entries"][1]["req_id"]
    second_id = state["intakes"][d2["id"]]["entries"][2]["req_id"]

    # covered added d2 origin; replaces superseded old-rule; after ordered second after base
    assert d2["id"] in state["requirements"][base_id]["origins"]
    assert state["requirements"][old_rule_id]["status"] == "superseded"
    assert state["requirements"][old_rule_id]["superseded_by"] == new_rule_id
    assert state["lanes"]["backend"] == [base_id, second_id]

    # move works on unverified tasks
    commitments.move_requirement(control, base_id, lane="backend", after=second_id)
    assert commitments.load_state(control)[0]["lanes"]["backend"] == [second_id, base_id]

    # review-intake works on migrated directive and creates disagreement tasks as open
    rev_evs, _ = commitments.review_intake(control, d2["id"], {
        "reviewer_model": "other-m",
        "reviewer_family": "other-fam",
        "verdict": "disagree",
        "disagreements": [{
            "point": "1",
            "original_link": "covered",
            "reason": "Serve requisito dedicato",
            "text": "Verifica dedicata pipeline base",
            "kind": "task",
            "lane": "backend",
        }],
    })
    assert rev_evs[0]["status"] == "open"

    # Normal post-migration directive intake works as usual (starts open)
    env.now = env.now + timedelta(minutes=1)
    d3 = devctx.record_directive(env, "1. Add post-migration telemetry.", source="test", supersedes=None, author="test")
    commitments.intake_directive(control, d3["id"], [{
        "point": "1",
        "link": "new",
        "requirement": {"kind": "task", "text": "Add post-migration telemetry", "lane": "backend"},
    }])
    post_state, _ = commitments.load_state(control)
    post_req = next(r for r in post_state["requirements"].values() if d3["id"] in r["origins"])
    assert post_req["status"] == "open"


def test_ac6_italian_grouped_digest_zero_raw_ids_and_non_blocking(mig_env, tmp_path: Path) -> None:
    env, control, repo = mig_env["env"], mig_env["control"], mig_env["repo"]

    # Create 5 groups across 2 directives plus a contradiction
    d1 = devctx.record_directive(
        env,
        "1. Sicurezza controllo.\n2. Rete modello.\n3. Archivio snapshot.\n4. Motore calcolo.\n5. Interfaccia pannello.",
        source="test", supersedes=None, author="test",
    )
    mapping = tmp_path / "groups.json"
    mapping.write_text(json.dumps([
        {
            "directive_id": d1["id"],
            "points": [
                {"point": "1", "link": "new", "kind": "task", "text": "Sicurezza controllo", "lane": "backend", "group": "Sicurezza", "claimed_done": True},
                {"point": "2", "link": "new", "kind": "rule", "text": "Rete modello", "group": "Rete"},
                {"point": "3", "link": "new", "kind": "task", "text": "Archivio snapshot", "lane": "ops", "group": "Archivio"},
                {"point": "4", "link": "new", "kind": "task", "text": "Motore calcolo", "lane": "core", "group": "Motore"},
                {"point": "5", "link": "new", "kind": "task", "text": "Interfaccia pannello", "lane": "frontend", "group": "Interfaccia"},
            ],
        }
    ]), encoding="utf-8")

    rep, _ = commitments.migrate_history(control, mapping)
    assert rep["totals"] == {"da_verificare": 4, "aperte": 0, "chiuse_con_prova": 0, "regole_attive": 1}
    for line in rep["summary_lines_it"]:
        _assert_no_raw_ids_or_paths(line)

    # Record durable contradiction via verify_history
    commitments.verify_history(control, repo, apply=True, gh=mig_env["gh"])

    now = env.now
    obs_state: dict = {}
    digest_lines = observe.commitments_digest_lines(control, repo, now, obs_state)
    assert digest_lines
    joined_lines = "\n".join(digest_lines)
    assert "Richieste storiche:" in joined_lines
    assert "da verificare" in joined_lines
    assert "chiuse con prova" in joined_lines
    assert "regol" in joined_lines
    assert "contraddizion" in joined_lines.lower()
    _assert_no_raw_ids_or_paths(joined_lines)

    # Digest text contains zero raw IDs/paths
    snap = {"at": commitments.iso(now), "state": "idle", "mission": {}, "delivered": [], "problems": []}
    digest = observe.digest_text(
        snap,
        since=None,
        merges=[],
        register_lines=[*digest_lines, f"{d1['id']} req-abcdef12 #999 /home/user/secret/path.py"],
    )
    assert "*Registro richieste:*" in digest
    _assert_no_raw_ids_or_paths(digest)
    assert "da verificare" in digest
    assert "contraddizion" in digest.lower()

    # Absent register stays quiet and non-blocking
    assert observe.commitments_digest_lines(tmp_path / "absent", repo, now, {}) == []
