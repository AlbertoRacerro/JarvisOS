"""Spec 493: append-only commitment register and devctx recovery integration (offline)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
COMMITMENTS_SCRIPT = SCRIPTS_DIR / "commitments.py"
DEVCTX_SCRIPT = SCRIPTS_DIR / "devctx.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


devctx = _load_module("devctx", DEVCTX_SCRIPT)
commitments = _load_module("commitments", COMMITMENTS_SCRIPT)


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
| 493 | ready | — | COMMITMENT-REGISTER-1 | — | d |
| 494 | merged | [#12](x) | SYNTH-MERGED | — | d |
"""

MODULES_MD = """# Modules
| Path | Status | Purpose | Routes (UI / all) | AI capabilities | Files wired / backend-only / orphan | LOC |
| --- | --- | --- | ---: | --- | ---: | ---: |
| `backend/app/modules/coding` | live | Coding workspace | 25 / 25 | `dev_read`, `synth_tool` | 12 / 0 / 0 | 8600 |
"""

SYNTH_TEST_PY = """def test_synth_task():
    assert True


def test_ac5_proof():
    assert True
"""

SYNTH_HERMES_TEST_PY = """def test_ai_reachable():
    assert True
"""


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
def reg_env(tmp_path: Path):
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
            "app/core.py": "x = 1\n",
            "backend/tests/test_synth_unit.py": SYNTH_TEST_PY,
            "backend/tests/test_hermes_synth.py": SYNTH_HERMES_TEST_PY,
            "e2e/walk_synth.mjs": "export async function walkSynth() {}\n",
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
    return {"env": env, "repo": repo, "control": control, "gh": gh, "base": base}


def _run_cli(control: Path, repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, JARVIS_CONTROL_DIR=str(control))
    return subprocess.run(
        [sys.executable, str(COMMITMENTS_SCRIPT), "--control", str(control), "--repo", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ac1_add_show_list_next_rules_and_pure_replay(reg_env, capsys) -> None:
    control, repo = reg_env["control"], reg_env["repo"]

    r_add = _run_cli(
        control, repo, "add", "--kind", "task", "--origin", "dir-synth-001",
        "--lane", "backend", "--done-criterion", "unit tests green", "--spec", "493",
        "Implement synthetic endpoint",
    )
    assert r_add.returncode == 0, r_add.stderr
    t1_id = r_add.stdout.strip()

    r_add2 = _run_cli(
        control, repo, "add", "--kind", "task", "--origin", "dir-synth-001",
        "--lane", "backend", "--done-criterion", "lint green",
        "Add synthetic validation",
    )
    assert r_add2.returncode == 0, r_add2.stderr
    t2_id = r_add2.stdout.strip()

    r_rule = _run_cli(
        control, repo, "add", "--kind", "rule", "--origin", "dir-synth-001",
        "Always run offline tests before push",
    )
    assert r_rule.returncode == 0, r_rule.stderr
    rule_id = r_rule.stdout.strip()

    # show includes live spec status from STATUS.md, never copied into events.jsonl
    r_show = _run_cli(control, repo, "show", t1_id, "--json")
    assert r_show.returncode == 0
    shown = json.loads(r_show.stdout)
    assert shown["id"] == t1_id
    assert shown["position"] == 1
    assert shown["spec_statuses"] == {"493": "ready"}
    raw_events = commitments.events_path(control).read_text(encoding="utf-8")
    assert '"ready"' not in raw_events

    # next returns open tasks in lane order
    r_next = _run_cli(control, repo, "next", "--lane", "backend", "--json")
    assert r_next.returncode == 0
    next_items = json.loads(r_next.stdout)
    assert [item["id"] for item in next_items] == [t1_id, t2_id]
    assert [item["position"] for item in next_items] == [1, 2]

    # list filters by kind/status/lane
    r_list = _run_cli(control, repo, "list", "--status", "open", "--kind", "task", "--json")
    assert r_list.returncode == 0
    assert {item["id"] for item in json.loads(r_list.stdout)} == {t1_id, t2_id}

    # rules lists only live rules
    r_rules = _run_cli(control, repo, "rules", "--json")
    assert r_rules.returncode == 0
    rules_items = json.loads(r_rules.stdout)
    assert [item["id"] for item in rules_items] == [rule_id]

    # pure replay: replaying twice produces identical state
    events, warnings = commitments.read_events(control)
    assert not warnings
    assert commitments.replay(events) == commitments.replay(events)

    # malformed line is reported and skipped without rewriting the file
    with open(commitments.events_path(control), "a", encoding="utf-8") as handle:
        handle.write("{not-valid-json\n")
    before_bytes = commitments.events_path(control).read_bytes()
    state_after, read_warnings = commitments.load_state(control)
    assert len(read_warnings) == 1 and "malformed" in read_warnings[0]
    assert commitments.events_path(control).read_bytes() == before_bytes
    assert set(state_after["requirements"]) == {t1_id, t2_id, rule_id}

    # secret pattern is refused
    r_secret = _run_cli(
        control, repo, "add", "--kind", "task", "--origin", "dir-synth-001",
        "Store token ghp_12345678901234567890123456",
    )
    assert r_secret.returncode != 0


def test_ac2_concurrent_multiprocess_append_no_mock(reg_env) -> None:
    control = reg_env["control"]
    worker_code = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import commitments\n"
        "control = Path(sys.argv[2])\n"
        "tag = sys.argv[3]\n"
        "for i in range(200):\n"
        "    commitments.add_requirement(\n"
        "        control, kind='task', text=f'Task {tag}-{i}',\n"
        "        origins=[f'dir-synth-{tag}'], lane='concurrent',\n"
        "    )\n"
    )
    p1 = subprocess.Popen([sys.executable, "-c", worker_code, str(SCRIPTS_DIR), str(control), "A"])
    p2 = subprocess.Popen([sys.executable, "-c", worker_code, str(SCRIPTS_DIR), str(control), "B"])
    assert p1.wait(timeout=60) == 0
    assert p2.wait(timeout=60) == 0

    lines = commitments.events_path(control).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 400
    events, warnings = commitments.read_events(control)
    assert not warnings
    assert len(events) == 400
    state = commitments.replay(events)
    assert len(state["requirements"]) == 400
    assert len(state["lanes"]["concurrent"]) == 400
    positions = sorted(r["position"] for r in state["requirements"].values())
    assert positions == list(range(1, 401))


def test_ac3_no_command_edits_text_and_supersede_preserves_old(reg_env) -> None:
    env, control, repo, gh = reg_env["env"], reg_env["control"], reg_env["repo"], reg_env["gh"]
    gh.views[55] = {
        "number": 55,
        "state": "MERGED",
        "title": "Implement synthetic task two (dir-synth-010)",
        "headRefName": "impl/synth-task-two",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }

    orig_text_1 = "Original synthetic task one"
    orig_text_2 = "Original synthetic task two"
    orig_rule = "Original synthetic rule"

    ev1, _ = commitments.add_requirement(control, kind="task", text=orig_text_1, origins=["dir-synth-010"], lane="l1")
    ev2, _ = commitments.add_requirement(control, kind="task", text=orig_text_2, origins=["dir-synth-010"], lane="l1")
    evr, _ = commitments.add_requirement(control, kind="rule", text=orig_rule, origins=["dir-synth-010"])
    id1, id2, idr = ev1["id"], ev2["id"], evr["id"]

    # Record a real two-point directive in the source ledger for intake validation
    d13 = devctx.record_directive(
        env, "1. Keep original synthetic rule.\n2. Add intake task.", source="test", supersedes=None, author="test",
    )

    # Exercise every command: move, done, reopen, intake, supersede, show, list, next, rules
    commitments.move_requirement(control, id2, lane="l2", origin="dir-synth-011")
    commitments.mark_done(
        control,
        id2,
        pr=55,
        test_ref="backend/tests/test_synth_unit.py::test_synth_task",
        guard="backend/tests/test_synth_unit.py::test_synth_task",
        repo=repo,
        gh=gh,
    )
    commitments.reopen_requirement(control, id2, reason="recheck edge case")
    ev_new, _ = commitments.add_requirement(
        control, kind="task", text="Replacement synthetic task", origins=["dir-synth-012"], lane="l1",
    )
    new_id = ev_new["id"]
    commitments.supersede_requirements(control, new_id, replaces=[id1], reason="narrowed scope")

    intake_payload = [
        {"point": "1", "link": "covered", "covered_by": idr},
        {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Intake task", "lane": "l1"}},
    ]
    commitments.intake_directive(control, d13["id"], intake_payload)

    for cli_args in (["show", id1], ["list"], ["next"], ["rules"]):
        res = _run_cli(control, repo, *cli_args)
        assert res.returncode == 0, res.stderr

    state, _ = commitments.load_state(control)
    assert state["requirements"][id1]["text"] == orig_text_1
    assert state["requirements"][id1]["status"] == "superseded"
    assert state["requirements"][id1]["superseded_by"] == new_id
    assert state["requirements"][id1]["superseded_reason"] == "narrowed scope"
    assert state["requirements"][id2]["text"] == orig_text_2
    assert state["requirements"][idr]["text"] == orig_rule


def test_ac4_intake_completeness_and_live_link_validation(reg_env, tmp_path: Path) -> None:
    env, control, repo = reg_env["env"], reg_env["control"], reg_env["repo"]
    live_ev, _ = commitments.add_requirement(
        control, kind="task", text="Existing live task", origins=["dir-synth-020"], lane="core",
    )
    old_ev, _ = commitments.add_requirement(
        control, kind="task", text="Old task to supersede", origins=["dir-synth-020"], lane="core",
    )
    sup_ev, _ = commitments.add_requirement(
        control, kind="task", text="Already superseded target", origins=["dir-synth-020"], lane="core",
    )
    commitments.supersede_requirements(control, live_ev["id"], replaces=[sup_ev["id"]], reason="replaced")

    d21 = devctx.record_directive(
        env,
        "1. Keep existing live task.\n2. Add new intake rule.\n3. Replace old task.",
        source="test",
        supersedes=None,
        author="test",
    )
    d_one = devctx.record_directive(
        env,
        "1. Single numbered point.",
        source="test",
        supersedes=None,
        author="test",
    )
    before_text = commitments.events_path(control).read_text(encoding="utf-8")

    # 1. Incomplete intake (missing points 2 and 3) -> rejected, nothing written
    incomplete_file = tmp_path / "incomplete.json"
    incomplete_file.write_text(json.dumps([
        {"point": "1", "link": "covered", "covered_by": live_ev["id"]},
    ]), encoding="utf-8")
    r_inc = _run_cli(control, repo, "intake", d21["id"], str(incomplete_file))
    assert r_inc.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 2. Citing non-existent requirement -> rejected, nothing written
    missing_ref_file = tmp_path / "missing_ref.json"
    missing_ref_file.write_text(json.dumps([
        {"point": "1", "link": "covered", "covered_by": "req-doesnotexist"},
    ]), encoding="utf-8")
    r_miss = _run_cli(control, repo, "intake", d_one["id"], str(missing_ref_file))
    assert r_miss.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 3. Citing already superseded requirement -> rejected, nothing written
    dead_ref_file = tmp_path / "dead_ref.json"
    dead_ref_file.write_text(json.dumps([
        {"point": "1", "link": "covered", "covered_by": sup_ev["id"]},
    ]), encoding="utf-8")
    r_dead = _run_cli(control, repo, "intake", d_one["id"], str(dead_ref_file))
    assert r_dead.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 4. Complete valid intake with new + covered + replaces -> succeeds
    valid_file = tmp_path / "valid.json"
    valid_file.write_text(json.dumps([
        {"point": "1", "link": "covered", "covered_by": live_ev["id"]},
        {"point": "2", "link": "new", "requirement": {"kind": "rule", "text": "New intake rule"}},
        {
            "point": "3",
            "link": "replaces",
            "replaces": [old_ev["id"]],
            "reason": f"updated by {d21['id']}",
            "requirement": {"kind": "task", "text": "Replacement from intake", "lane": "core"},
        },
    ]), encoding="utf-8")
    r_ok = _run_cli(control, repo, "intake", d21["id"], str(valid_file))
    assert r_ok.returncode == 0, r_ok.stderr

    state, _ = commitments.load_state(control)
    assert d21["id"] in state["requirements"][live_ev["id"]]["origins"]
    assert state["requirements"][old_ev["id"]]["status"] == "superseded"
    assert d21["id"] in state["intakes"]


def test_ac5_done_requires_proof_reopen_and_rules_refuse_done(reg_env) -> None:
    control, repo, gh = reg_env["control"], reg_env["repo"], reg_env["gh"]
    gh.views[101] = {"number": 101, "state": "OPEN", "title": "Verify proof gate"}
    gh.views[102] = {
        "number": 102,
        "state": "MERGED",
        "title": "Verify proof gate (dir-synth-030)",
        "headRefName": "impl/proof-gate",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }

    task_ev, _ = commitments.add_requirement(control, kind="task", text="Verify proof gate", origins=["dir-synth-030"])
    rule_ev, _ = commitments.add_requirement(control, kind="rule", text="Never mark rules done", origins=["dir-synth-030"])
    tid, rid = task_ev["id"], rule_ev["id"]
    real_test = "backend/tests/test_synth_unit.py::test_ac5_proof"
    real_guard = "backend/tests/test_synth_unit.py::test_ac5_proof"

    # Missing PR (even with valid test and guard)
    with pytest.raises(ValueError, match="merged --pr"):
        commitments.mark_done(control, tid, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)

    # Missing named test on non-UI (even with merged PR and guard)
    with pytest.raises(ValueError, match="verifiable named --test"):
        commitments.mark_done(control, tid, pr=102, guard=real_guard, repo=repo, gh=gh)

    # Missing guard
    with pytest.raises(ValueError, match="non-empty --guard"):
        commitments.mark_done(control, tid, pr=102, test_ref=real_test, guard="  ", repo=repo, gh=gh)

    # Unmerged PR
    with pytest.raises(ValueError, match="not MERGED"):
        commitments.mark_done(control, tid, pr=101, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)

    # Rule refuses done
    with pytest.raises(ValueError, match="rules never become done"):
        commitments.mark_done(control, rid, pr=102, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)

    # Succeeds with merged PR + verifiable named test + valid guard
    done_ev, _ = commitments.mark_done(
        control, tid, pr=102, test_ref=real_test, guard=real_guard, repo=repo, gh=gh,
    )
    assert done_ev["proof"]["pr"] == 102
    assert done_ev["proof"]["pr_state"] == "MERGED"
    assert done_ev["proof"]["test"] == real_test
    assert done_ev["proof"]["guard"] == real_guard
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "done"

    # Reopen returns to open
    commitments.reopen_requirement(control, tid, reason="regression found")
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "open"

    # Can mark done again only with merged PR + verifiable named test + valid guard
    commitments.mark_done(control, tid, pr=102, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "done"


def test_a_task_moves_to_the_head_of_its_lane_with_a_reason(reg_env, capsys) -> None:
    control = reg_env["control"]
    ids = [commitments.add_requirement(control, kind="task", text=f"Task {n}", origins=["dir-synth-1"], lane="B")[0]["id"]
           for n in range(3)]
    commitments.move_requirement(control, ids[2], lane="B", first=True, reason="Serve prima al prototipo")
    state, _ = commitments.load_state(control)
    assert state["lanes"]["B"] == [ids[2], ids[0], ids[1]]
    assert [m["reason"] for m in state["moves"]] == ["Serve prima al prototipo"]
    with pytest.raises(ValueError):
        commitments.move_requirement(control, ids[2], lane="B", first=True, after=ids[0])
    for coded in ("req-574766ca prima", "La PR #640 finisce", "Vedi docs/x", "R-12 aspetta", "Tocca plan.json", "a" * 181):
        with pytest.raises(ValueError, match="maintainer reads"):
            commitments.move_requirement(control, ids[2], lane="B", first=True, reason=coded)
    with pytest.raises(SystemExit):  # the command line never changes the order without saying why
        commitments.main(["move", ids[1], "--lane", "B", "--first"])


# Copied from the live control root on 2026-12-22 (steps shortened).
REAL_PLAN = """{
  "schema": "plan.v1",
  "goal": "Collegare i risultati di Design, Processo e Costi in un percorso verificabile",
  "updated_at": "2026-12-14T15:34:40.482424+00:00",
  "steps": [
    {"title": "Confrontare le versioni per un risultato principale", "state": "done",
     "note": "Il confronto mostra il risultato fisico principale accanto ai costi disponibili.", "specs": ["472"]},
    {"title": "Ripetere i casi di letteratura dentro Jarvis", "state": "in_progress",
     "note": "Restano da riprodurre le condizioni e il calcolo del caso.", "specs": ["485"]}
  ]
}"""


def test_the_recovery_packet_opens_with_the_coordinators_plan(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]
    for n in range(40):
        commitments.add_requirement(control, kind="rule", text=f"Rule {n}. " + "words " * 60, origins=["dir-synth-1"])
    assert "## Your plan" not in devctx.render(devctx.build_packet(env, fetch=True))
    path = control / "continuity" / "plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(REAL_PLAN, encoding="utf-8")
    env.now = datetime(2026, 12, 15, tzinfo=UTC)
    packet = devctx.build_packet(env, fetch=True)
    text = devctx.render(packet)  # kept even when the rules alone exceed the budget
    assert text.index("## Last cycle handoff") < text.index("## Your plan") < text.index("## Live rules")
    assert "- [in_progress] Ripetere i casi di letteratura dentro Jarvis -- Restano" in text
    assert "Confrontare le versioni per un risultato principale" not in text
    assert "- WARNING" not in text
    env.now = datetime(2026, 12, 22, tzinfo=UTC)
    assert "- WARNING: plan.json has not been updated for days" in devctx.render(devctx.build_packet(env, fetch=True))


@pytest.mark.parametrize("change", [
    {"updated_at": "2026-12-22T09:00:00"}, {"updated_at": "2026-12-22"}, {"updated_at": "ieri"}, {"steps": 3},
    {"steps": [{"title": "t", "state": "doing", "note": None, "specs": []}]}, {"goal": "x" * 161},
    {"steps": [{"title": "t", "state": "next", "note": "n" * 401, "specs": []}]},
    {"steps": [{"title": "t", "state": "next"}]}, {"schema": "plan.v2"}])
def test_a_plan_is_accepted_exactly_when_the_maintainers_page_accepts_it(reg_env, change) -> None:
    from app.modules.coding.control_room import plan_projection
    env, control = reg_env["env"], reg_env["control"]
    env.now = datetime(2026, 12, 22, 10, tzinfo=UTC)
    path = control / "continuity" / "plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json.loads(REAL_PLAN) | change), encoding="utf-8")
    plan, warning = devctx.coordinator_plan(env)
    page = plan_projection(path.read_text(encoding="utf-8"), {})[0]["status"]
    assert (plan is not None) == (page == "available")
    assert plan is not None or "rewrite it" in str(warning)


def test_a_long_ledger_does_not_slow_the_recovery(reg_env, monkeypatch) -> None:
    env = reg_env["env"]
    first = devctx.append_entry(env, devctx.make_entry(env, "decision", "Handoff written by the coordinator", author="coordinator"))
    for n in range(60):
        # One second apart: ids carry the second and 16 random bits, so 60 in the same second sometimes repeat one.
        env.now += timedelta(seconds=1)
        devctx.append_entry(env, devctx.make_entry(env, "finding", f"Job {n} ended", author="relay-jobs pid 1"))
    calls = []
    real = devctx.freshness
    monkeypatch.setattr(devctx, "freshness", lambda *a, **k: calls.append(a[1]["id"]) or real(*a, **k))
    packet = devctx.build_packet(env, fetch=True)
    assert len(calls) == devctx.FRESHNESS_PER_KIND + 1
    assert packet["handoff"]["text"].startswith("Handoff") and packet["handoff"]["id"] in calls
    assert all(e.get("freshness") for e in packet["ledger"])
    assert first is None or first["id"] in calls


def test_a_plan_that_is_not_even_json_only_warns(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]
    path = control / "continuity" / "plan.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    for raw in (b"\xff", b"[" * 5000, b"null", b" " * 70_000):
        path.write_bytes(raw)
        assert "plan.json is not valid" in devctx.render(devctx.build_packet(env, fetch=True))


def test_ac6_devctx_recover_register_and_fallback(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]

    # Record 6 directives in the ledger; directives 0 and 1 are older than the latest four.
    d_ids = []
    for i in range(6):
        d = devctx.record_directive(env, f"Synthetic directive number {i}", source="test", supersedes=None, author="test")
        d_ids.append(d["id"])
        env.now = env.now + timedelta(minutes=1)

    # Without register file: current directive block unchanged (latest 4 shown, older hidden)
    packet_no_reg = devctx.build_packet(env, fetch=True)
    assert packet_no_reg["commitments"] is None
    rendered_no_reg = devctx.render(packet_no_reg)
    assert "## Maintainer directives (latest first)" in rendered_no_reg
    assert "Synthetic directive number 5" in rendered_no_reg
    assert "Synthetic directive number 0" not in rendered_no_reg

    # Create a coordinator note, then add requirements before and after it
    commitments.add_requirement(
        control, kind="rule", text="Standing rule from oldest directive", origins=[d_ids[0]], now=env.now,
    )
    for idx in range(4):
        commitments.add_requirement(
            control, kind="task", text=f"Backend task {idx + 1} from old directive",
            origins=[d_ids[1]], lane="backend", now=env.now,
        )
    env.now = env.now + timedelta(minutes=5)
    devctx.append_entry(env, devctx.make_entry(env, "note", "Coordinator cycle note", author="coordinator"))
    env.now = env.now + timedelta(minutes=5)
    commitments.add_requirement(
        control, kind="task", text="Fresh task added after coordinator note",
        origins=[d_ids[5]], lane="frontend", now=env.now,
    )

    packet_reg = devctx.build_packet(env, fetch=True)
    assert packet_reg["commitments"] is not None
    rendered_reg = devctx.render(packet_reg)
    assert "## Maintainer directives (latest first)" not in rendered_reg
    assert "## Live rules" in rendered_reg
    assert "Standing rule from oldest directive" in rendered_reg
    assert "## Open tasks" in rendered_reg
    assert "Backend task 1 from old directive" in rendered_reg
    assert "Backend task 3 from old directive" in rendered_reg
    assert "Backend task 4 from old directive" not in rendered_reg
    assert "(+1 more open in backend)" in rendered_reg
    assert "## New since last cycle" in rendered_reg
    assert "Fresh task added after coordinator note" in rendered_reg
    # Unintaken directives remain visible until intaken
    assert "## Unintaken directives (pending intake)" in rendered_reg
    assert d_ids[5] in rendered_reg


# ---------------------------------------------------------------------------
# Focused regression tests for independent review findings


def test_regression_p1_unintaken_directives_preserved_during_migration_and_post_intake(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]

    # Record a directive, add one unrelated requirement without intake, run recovery -> directive stays visible
    d1 = devctx.record_directive(env, "1. Pending unintaken mission directive", source="test", supersedes=None, author="test")
    env.now = env.now + timedelta(minutes=1)
    commitments.add_requirement(
        control, kind="task", text="Unrelated requirement in register", origins=["other-origin"], lane="core", now=env.now,
    )

    packet = devctx.build_packet(env, fetch=True)
    rendered = devctx.render(packet)
    assert [d["id"] for d in packet["commitments"]["unintaken_directives"]] == [d1["id"]]
    assert "## Unintaken directives (pending intake)" in rendered
    assert d1["id"] in rendered
    assert "Pending unintaken mission directive" in rendered
    assert any("pending intake" in w for w in packet["warnings"])

    # Intake d1 -> unintaken block disappears
    commitments.intake_directive(
        control,
        d1["id"],
        [{"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Pending unintaken mission directive", "lane": "core"}}],
    )
    packet_done = devctx.build_packet(env, fetch=True)
    rendered_done = devctx.render(packet_done)
    assert packet_done["commitments"]["unintaken_directives"] == []
    assert "## Unintaken directives (pending intake)" not in rendered_done

    # Subsequent directive added after migration appears immediately until intaken
    env.now = env.now + timedelta(minutes=1)
    d2 = devctx.record_directive(env, "1. Follow-up post-migration directive", source="test", supersedes=None, author="test")
    packet_post = devctx.build_packet(env, fetch=True)
    rendered_post = devctx.render(packet_post)
    assert [d["id"] for d in packet_post["commitments"]["unintaken_directives"]] == [d2["id"]]
    assert "## Unintaken directives (pending intake)" in rendered_post
    assert d2["id"] in rendered_post


def test_regression_p1_intake_independent_numbered_points_legacy_and_no_duplicate(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]

    # 1. Two-point numbered directive cannot be accepted with only point 1 declared or provided
    d_two = devctx.record_directive(
        env, "1. Build alpha endpoint.\n2. Build beta guard.", source="test", supersedes=None, author="test",
    )
    before = commitments.events_path(control).read_text(encoding="utf-8") if commitments.events_path(control).exists() else ""
    with pytest.raises(ValueError, match="do not match"):
        commitments.intake_directive(
            control,
            d_two["id"],
            {
                "declared_points": ["1"],
                "entries": [{"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Build alpha endpoint"}}],
            },
        )
    with pytest.raises(ValueError, match="do not match"):
        commitments.intake_directive(
            control,
            d_two["id"],
            [{"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Build alpha endpoint"}}],
        )
    if commitments.events_path(control).exists():
        assert commitments.events_path(control).read_text(encoding="utf-8") == before

    # Valid two-point intake succeeds; duplicate intake is rejected and original record is preserved
    commitments.intake_directive(
        control,
        d_two["id"],
        [
            {"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Build alpha endpoint"}},
            {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Build beta guard"}},
        ],
    )
    with pytest.raises(ValueError, match="already has an intake record"):
        commitments.intake_directive(
            control,
            d_two["id"],
            [
                {"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Overwrite attempt 1"}},
                {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Overwrite attempt 2"}},
            ],
        )
    state, _ = commitments.load_state(control)
    assert state["intakes"][d_two["id"]]["points"] == ["1", "2"]

    # Replay also preserves first intake if duplicate raw intake events exist
    replayed = commitments.replay([
        {"schema": commitments.SCHEMA, "op": "intake", "directive_id": "d-dup", "points": ["1", "2"], "ts": "2026-01-01T00:00:00Z"},
        {"schema": commitments.SCHEMA, "op": "intake", "directive_id": "d-dup", "points": ["2"], "ts": "2026-01-01T00:01:00Z"},
    ])
    assert replayed["intakes"]["d-dup"]["points"] == ["1", "2"]

    # 2. R-numbered and §-numbered directives are extracted independently
    d_r = devctx.record_directive(
        env, "R1: Enforce offline suites.\nR2: Reject unlinked specs.", source="test", supersedes=None, author="test",
    )
    with pytest.raises(ValueError, match="do not match"):
        commitments.intake_directive(
            control,
            d_r["id"],
            [{"point": "R1", "link": "new", "requirement": {"kind": "rule", "text": "Enforce offline suites"}}],
        )
    commitments.intake_directive(
        control,
        d_r["id"],
        [
            {"point": "R1", "link": "new", "requirement": {"kind": "rule", "text": "Enforce offline suites"}},
            {"point": "R2", "link": "new", "requirement": {"kind": "rule", "text": "Reject unlinked specs"}},
        ],
    )

    # 3. Legacy unnumbered multi-bullet directive requires conservative per-unit coverage
    d_leg = devctx.record_directive(
        env,
        "- Enable offline mode for every solver run.\n- Rotate sqlite snapshots daily before archive.",
        source="test",
        supersedes=None,
        author="test",
    )
    with pytest.raises(ValueError, match="distinct source units|conservatively cover"):
        commitments.intake_directive(
            control,
            d_leg["id"],
            [{"point": "p1", "link": "new", "requirement": {"kind": "rule", "text": "Enable offline mode for solver runs"}}],
        )
    with pytest.raises(ValueError, match="conservatively cover"):
        commitments.intake_directive(
            control,
            d_leg["id"],
            [
                {"point": "p1", "link": "new", "requirement": {"kind": "rule", "text": "Enable offline mode for solver runs"}},
                {"point": "p2", "link": "new", "requirement": {"kind": "task", "text": "Unrelated styling tweak"}},
            ],
        )
    commitments.intake_directive(
        control,
        d_leg["id"],
        [
            {"point": "p1", "link": "new", "requirement": {"kind": "rule", "text": "Enable offline mode for every solver run"}},
            {"point": "p2", "link": "new", "requirement": {"kind": "task", "text": "Rotate sqlite snapshots daily before archive"}},
        ],
    )

    # 4. Legacy single-paragraph multi-sentence directive rejects partial coverage
    d_para = devctx.record_directive(
        env,
        "Verify thermal residuals deterministically. Export provenance digests on completion.",
        source="test",
        supersedes=None,
        author="test",
    )
    with pytest.raises(ValueError, match="conservatively cover"):
        commitments.intake_directive(
            control,
            d_para["id"],
            [{"point": "p1", "link": "new", "requirement": {"kind": "task", "text": "Verify thermal residuals deterministically"}}],
        )
    commitments.intake_directive(
        control,
        d_para["id"],
        [
            {"point": "p1", "link": "new", "requirement": {"kind": "task", "text": "Verify thermal residuals deterministically"}},
            {"point": "p2", "link": "new", "requirement": {"kind": "task", "text": "Export provenance digests on completion"}},
        ],
    )


def test_regression_p1_done_rejects_fake_strings_unrelated_pr_and_enforces_ui_ai_reachability(reg_env, tmp_path: Path) -> None:
    control, repo, gh = reg_env["control"], reg_env["repo"], reg_env["gh"]
    gh.views[200] = {
        "number": 200,
        "state": "MERGED",
        "title": "Fix typo in unrelated readme",
        "headRefName": "docs/typo",
        "files": [{"path": "README.md"}],
    }
    gh.views[201] = {
        "number": 201,
        "state": "MERGED",
        "title": "Add synthetic endpoint and UI panel (dir-synth-40)",
        "headRefName": "impl/493-synth",
        "files": [
            {"path": "backend/tests/test_synth_unit.py"},
            {"path": "backend/tests/test_hermes_synth.py"},
            {"path": "e2e/walk_synth.mjs"},
        ],
    }

    t_nonui, _ = commitments.add_requirement(
        control, kind="task", text="Add synthetic endpoint", origins=["dir-synth-40"], lane="backend", specs=["493"],
    )
    t_ui, _ = commitments.add_requirement(
        control, kind="task", text="Add synthetic UI panel", origins=["dir-synth-40"], lane="frontend", surface="ui",
    )
    real_test = "backend/tests/test_synth_unit.py::test_synth_task"
    real_guard = "cap:dev_read"

    # Fake test / fake guard rejected
    with pytest.raises(ValueError, match="neither a recognized|does not exist"):
        commitments.mark_done(
            control, t_nonui["id"], pr=201, test_ref="not-a-test", guard="not-a-guard", repo=repo, gh=gh,
        )
    with pytest.raises(ValueError, match="must name a specific test"):
        commitments.mark_done(
            control, t_nonui["id"], pr=201, test_ref="not-a-test", guard=real_guard, repo=repo, gh=gh,
        )

    # Unrelated merged PR rejected
    with pytest.raises(ValueError, match="does not reference requirement"):
        commitments.mark_done(
            control, t_nonui["id"], pr=200, test_ref=real_test, guard=real_guard, repo=repo, gh=gh,
        )

    # Non-UI task passes with merged PR covering it + verifiable named test + capability guard
    done_nonui, _ = commitments.mark_done(
        control, t_nonui["id"], pr=201, test_ref=real_test, guard=real_guard, repo=repo, gh=gh,
    )
    assert done_nonui["proof"]["surface"] == "non-ui"
    assert done_nonui["proof"]["guard"] == real_guard

    # External passing UI evidence dir (not committed to repo)
    ev_dir = tmp_path / "ui-evidence"
    ev_dir.mkdir()
    (ev_dir / "summary.json").write_text('{"ok": true}\n', encoding="utf-8")

    # UI task requires both actual UI execution evidence AND AI reachability evidence
    with pytest.raises(ValueError, match="verifiable --ui-evidence"):
        commitments.mark_done(
            control, t_ui["id"], pr=201, test_ref=real_test, guard=real_guard, repo=repo, gh=gh,
        )
    with pytest.raises(ValueError, match="points to a script file, not actual successful execution evidence"):
        commitments.mark_done(
            control, t_ui["id"], pr=201, ui_evidence="e2e/walk_synth.mjs", guard=real_guard, repo=repo, gh=gh,
        )
    with pytest.raises(ValueError, match="verifiable --ai-evidence"):
        commitments.mark_done(
            control, t_ui["id"], pr=201, ui_evidence=str(ev_dir), guard=real_guard, repo=repo, gh=gh,
        )
    with pytest.raises(ValueError, match="could not be verified"):
        commitments.mark_done(
            control, t_ui["id"], pr=201, ui_evidence="fake-ui", ai_evidence="fake-ai", guard=real_guard, repo=repo, gh=gh,
        )

    # UI task succeeds with external passing execution evidence + AI test + valid guard
    done_ui, _ = commitments.mark_done(
        control,
        t_ui["id"],
        pr=201,
        ui_evidence=str(ev_dir),
        ai_evidence="backend/tests/test_hermes_synth.py::test_ai_reachable",
        guard="backend/tests/test_synth_unit.py",
        repo=repo,
        gh=gh,
    )
    assert done_ui["proof"]["surface"] == "ui"
    assert done_ui["proof"]["ui_evidence"] == str(ev_dir)
    assert done_ui["proof"]["ai_evidence"] == "backend/tests/test_hermes_synth.py::test_ai_reachable"


def test_regression_p1_corruption_tail_repair_and_interrupted_tx(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]
    d = devctx.record_directive(env, "1. Recover safely\n2. Keep append-only log", source="test", supersedes=None, author="test")

    path = commitments.events_path(control)
    path.parent.mkdir(parents=True, exist_ok=True)
    # 1. Incomplete schema object {"op": "add"} + truncated trailing line without newline
    corrupted_prefix = b'{"op":"add"}\n{"op":"add","id":"req-partial'
    path.write_bytes(corrupted_prefix)

    # load_state and devctx recovery must not raise KeyError; warnings are surfaced
    state, warnings = commitments.load_state(control)
    assert state["requirements"] == {}
    assert len(warnings) == 2
    packet = devctx.build_packet(env, fetch=True)
    assert any("skipping invalid event line" in w for w in packet["warnings"])
    assert d["id"] in [item["id"] for item in packet["commitments"]["unintaken_directives"]]

    # 2. Subsequent add repairs tail with newline without rewriting prior bytes
    added, add_warnings = commitments.add_requirement(
        control, kind="task", text="Recover safely after interrupted tail", origins=[d["id"]], lane="core",
    )
    raw_after = path.read_bytes()
    assert raw_after.startswith(corrupted_prefix + b"\n")
    assert any("trailing newline" in w for w in add_warnings)
    state2, _ = commitments.load_state(control)
    assert added["id"] in state2["requirements"]

    # 3. Simulate an interrupted multi-event intake (tx events without matching commit)
    interrupted_tx = (
        json.dumps({"schema": commitments.SCHEMA, "op": "add", "id": "req-orphan1", "kind": "task",
                    "text": "Orphaned partial intake", "origins": [d["id"]], "lane": "core", "tx": "tx-aborted"})
        + "\n"
        + json.dumps({"schema": commitments.SCHEMA, "op": "intake", "directive_id": d["id"],
                      "points": ["1", "2"], "ts": "2026-01-01T00:00:00Z", "tx": "tx-aborted"})
        + "\n"
    ).encode("utf-8")
    path.write_bytes(raw_after + interrupted_tx)
    state3, tx_warnings = commitments.load_state(control)
    assert "req-orphan1" not in state3["requirements"]
    assert d["id"] not in state3["intakes"]
    assert any("incomplete transaction" in w for w in tx_warnings)

    # Retrying intake succeeds cleanly
    commitments.intake_directive(
        control,
        d["id"],
        [
            {"point": "1", "link": "covered", "covered_by": added["id"]},
            {"point": "2", "link": "new", "requirement": {"kind": "rule", "text": "Keep append-only log"}},
        ],
    )
    state4, _ = commitments.load_state(control)
    assert d["id"] in state4["intakes"]


def test_regression_p2_unverified_tasks_and_all_live_rules_never_truncated(reg_env) -> None:
    env, control, repo, gh = reg_env["env"], reg_env["control"], reg_env["repo"], reg_env["gh"]
    gh.views[301] = {
        "number": 301,
        "state": "MERGED",
        "title": "Task to unverify (dir-synth-p2)",
        "headRefName": "impl/unverify-test",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }
    task_ev, _ = commitments.add_requirement(
        control, kind="task", text="Task to unverify", origins=["dir-synth-p2"], lane="core",
    )
    commitments.mark_done(
        control,
        task_ev["id"],
        pr=301,
        test_ref="backend/tests/test_synth_unit.py::test_synth_task",
        guard="backend/tests/test_synth_unit.py::test_synth_task",
        repo=repo,
        gh=gh,
    )
    # Append an unverify event
    with open(commitments.events_path(control), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"schema": commitments.SCHEMA, "op": "unverify", "id": task_ev["id"]}) + "\n")

    r_next = _run_cli(control, repo, "next", "--json")
    assert r_next.returncode == 0
    next_ids = [item["id"] for item in json.loads(r_next.stdout)]
    assert task_ev["id"] in next_ids

    packet_unverified = devctx.build_packet(env, fetch=True)
    rendered_unverified = devctx.render(packet_unverified)
    assert "[UNVERIFIED]" in rendered_unverified
    assert task_ev["id"] in rendered_unverified

    # Add 60 live rules (> 12,000 chars total) + many findings so default packet exceeds DEFAULT_BUDGET_CHARS
    for i in range(60):
        commitments.add_requirement(
            control,
            kind="rule",
            text=f"Standing rule {i:02d}: " + ("preserve deterministic invariants " * 6),
            origins=["dir-synth-p2"],
        )
    for i in range(40):
        devctx.append_entry(env, devctx.make_entry(env, "finding", f"Finding {i} " + "detail " * 30, author="test"))

    packet = devctx.build_packet(env, fetch=True)
    rendered = devctx.render(packet)  # default 12,000 budget
    for i in range(60):
        assert f"Standing rule {i:02d}:" in rendered
    assert "all live rules preserved" in rendered


def test_repair_1_all_pending_directive_ids_across_100_lanes_and_rules_over_budget(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]

    # Record 15 pending directives (>10)
    pending_ids: list[str] = []
    for i in range(15):
        d = devctx.record_directive(
            env, f"Pending synthetic directive {i:02d}", source="test", supersedes=None, author="test",
        )
        pending_ids.append(d["id"])
        env.now = env.now + timedelta(seconds=10)

    # Create 100 distinct lanes with open tasks so Open tasks far exceeds DEFAULT_BUDGET_CHARS
    for lane_idx in range(100):
        commitments.add_requirement(
            control,
            kind="task",
            text=f"Lane {lane_idx:03d} task for queue ordering coverage",
            origins=["dir-lanes"],
            lane=f"lane-{lane_idx:03d}",
            now=env.now,
        )

    # First verify with 0 live rules over budget: all 15 pending directive IDs are rendered
    packet_no_rules = devctx.build_packet(env, fetch=True)
    rendered_no_rules = devctx.render(packet_no_rules)
    for did in pending_ids:
        assert did in rendered_no_rules

    # Now add 60 live rules (so rules alone exceed budget too) and verify both ALL rules and ALL 15 IDs survive
    for i in range(60):
        commitments.add_requirement(
            control,
            kind="rule",
            text=f"Rule {i:02d}: " + ("enforce deterministic gate checks " * 5),
            origins=["dir-rules"],
            now=env.now,
        )
    packet_with_rules = devctx.build_packet(env, fetch=True)
    rendered_with_rules = devctx.render(packet_with_rules)
    for i in range(60):
        assert f"Rule {i:02d}:" in rendered_with_rules
    for did in pending_ids:
        assert did in rendered_with_rules
    assert "all live rules preserved" in rendered_with_rules


def test_repair_2_intake_d1_d11_and_reject_trivially_unrelated_links(reg_env) -> None:
    env, control = reg_env["env"], reg_env["control"]

    # 1. D1-D11 numbered directive extraction & completeness
    d11_lines = [f"D{i}: Implement synthetic invariant part_{i:02d}." for i in range(1, 12)]
    d_eleven = devctx.record_directive(env, "\n".join(d11_lines), source="test", supersedes=None, author="test")
    assert commitments.extract_numbered_points("\n".join(d11_lines)) == [f"D{i}" for i in range(1, 12)]

    # Missing D11 -> rejected
    partial_d11 = [
        {"point": f"D{i}", "link": "new", "requirement": {"kind": "rule", "text": f"Synthetic invariant part_{i:02d}"}}
        for i in range(1, 11)
    ]
    with pytest.raises(ValueError, match="do not match"):
        commitments.intake_directive(control, d_eleven["id"], partial_d11)

    # Complete D1-D11 -> accepted
    full_d11 = [
        *partial_d11,
        {"point": "D11", "link": "new", "requirement": {"kind": "rule", "text": "Synthetic invariant part_11"}},
    ]
    commitments.intake_directive(control, d_eleven["id"], full_d11)
    state, _ = commitments.load_state(control)
    assert state["intakes"][d_eleven["id"]]["points"] == [f"D{i}" for i in range(1, 12)]

    # 2. Reject trivially unrelated numbered links (even with matching point numbers or spoofed source_quote)
    d_ab = devctx.record_directive(
        env,
        "1. Build alpha endpoint.\n2. Add beta authorization guard.",
        source="test",
        supersedes=None,
        author="test",
    )
    with pytest.raises(ValueError, match="semantic judgement remains with coordinator"):
        commitments.intake_directive(
            control,
            d_ab["id"],
            [
                {"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Unrelated gamma cleanup"}},
                {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Unrelated delta formatting"}},
            ],
        )

    # Spoofed source_quote + generic verb overlap ("Add") must not bypass per-point anchor check
    with pytest.raises(ValueError, match="not anchored"):
        commitments.intake_directive(
            control,
            d_ab["id"],
            [
                {
                    "point": "1",
                    "link": "new",
                    "source_quote": "Build alpha endpoint",
                    "requirement": {"kind": "task", "text": "Unrelated gamma cleanup"},
                },
                {
                    "point": "2",
                    "link": "new",
                    "source_quote": "Add beta authorization guard",
                    "requirement": {"kind": "task", "text": "Add delta formatting"},
                },
            ],
        )

    # Unrelated covered_by link is also rejected
    unrelated_req, _ = commitments.add_requirement(
        control, kind="task", text="Unrelated epsilon telemetry", origins=["other"], lane="core",
    )
    with pytest.raises(ValueError, match="not anchored"):
        commitments.intake_directive(
            control,
            d_ab["id"],
            [
                {"point": "1", "link": "covered", "covered_by": unrelated_req["id"]},
                {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Beta authorization guard"}},
            ],
        )

    # Properly anchored intake succeeds
    commitments.intake_directive(
        control,
        d_ab["id"],
        [
            {"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Alpha endpoint implementation"}},
            {"point": "2", "link": "new", "requirement": {"kind": "task", "text": "Beta authorization guard"}},
        ],
    )


def test_repair_3_reject_unrelated_pr_same_file_bare_digits_and_fake_ui_execution(reg_env, tmp_path: Path) -> None:
    control, repo, gh = reg_env["control"], reg_env["repo"], reg_env["gh"]
    real_test = "backend/tests/test_synth_unit.py::test_synth_task"
    real_guard = "backend/tests/test_synth_unit.py::test_ac5_proof"
    ai_test = "backend/tests/test_hermes_synth.py::test_ai_reachable"

    t_spec, _ = commitments.add_requirement(
        control, kind="task", text="Add synthetic endpoint", origins=["dir-origin-77"], lane="backend", specs=["493"],
    )
    t_ui, _ = commitments.add_requirement(
        control, kind="task", text="Render synthetic panel", origins=["dir-origin-78"], lane="frontend", surface="ui",
    )

    # 1. Unrelated merged PR touching the SAME file and sharing words, without req id / origin / spec -> REJECTED
    gh.views[401] = {
        "number": 401,
        "state": "MERGED",
        "title": "Add synthetic endpoint cleanup",
        "headRefName": "chore/unrelated-cleanup",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }
    with pytest.raises(ValueError, match="does not reference requirement"):
        commitments.mark_done(control, t_spec["id"], pr=401, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)

    # 2. Bare digits "493" in PR title/body (not an unambiguous spec reference) -> REJECTED
    gh.views[402] = {
        "number": 402,
        "state": "MERGED",
        "title": "Refactor 493 lines in test suite",
        "body": "Touches 493 lines and issue #493",
        "headRefName": "chore/refactor-lines",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }
    with pytest.raises(ValueError, match="does not reference requirement"):
        commitments.mark_done(control, t_spec["id"], pr=402, test_ref=real_test, guard=real_guard, repo=repo, gh=gh)

    # 3. Unambiguous spec reference ("spec 493") -> ACCEPTED
    gh.views[403] = {
        "number": 403,
        "state": "MERGED",
        "title": "Implement spec 493 synthetic endpoint",
        "headRefName": "chore/synth",
        "files": [],
    }
    done_spec, _ = commitments.mark_done(
        control, t_spec["id"], pr=403, test_ref=real_test, guard=real_guard, repo=repo, gh=gh,
    )
    assert done_spec["proof"]["pr"] == 403

    # 4. UI proof rejects mere script presence, failing execution JSON, and empty/non-passing dir
    gh.views[404] = {
        "number": 404,
        "state": "MERGED",
        "title": f"Complete {t_ui['id']}",
        "headRefName": "impl/ui-panel",
        "files": [],
    }
    with pytest.raises(ValueError, match="script file, not actual successful execution evidence"):
        commitments.mark_done(
            control, t_ui["id"], pr=404, ui_evidence="e2e/walk_synth.mjs", ai_evidence=ai_test, guard=real_guard,
            repo=repo, gh=gh,
        )

    fail_dir = tmp_path / "ui-fail"
    fail_dir.mkdir()
    (fail_dir / "walk.json").write_text(json.dumps({"pass": False, "checks": [{"id": "c1", "pass": False}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="failed execution verification"):
        commitments.mark_done(
            control, t_ui["id"], pr=404, ui_evidence=str(fail_dir), ai_evidence=ai_test, guard=real_guard,
            repo=repo, gh=gh,
        )

    no_signal_dir = tmp_path / "ui-nosignal"
    no_signal_dir.mkdir()
    (no_signal_dir / "walk.json").write_text(json.dumps({"note": "captured"}), encoding="utf-8")
    with pytest.raises(ValueError, match="lacks an explicit pass/ok"):
        commitments.mark_done(
            control, t_ui["id"], pr=404, ui_evidence=str(no_signal_dir), ai_evidence=ai_test, guard=real_guard,
            repo=repo, gh=gh,
        )

    # 5. External passing walk directory (never committed to repo) + AI reachability -> ACCEPTED
    pass_dir = tmp_path / "external-ui-proof"
    pass_dir.mkdir()
    (pass_dir / "walk.json").write_text(
        json.dumps({"pass": True, "checks": [{"id": "panel", "pass": True}], "console_errors": []}),
        encoding="utf-8",
    )
    (pass_dir / "01-panel.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (pass_dir / "backend.log").write_text("INFO: Uvicorn running on 127.0.0.1\n", encoding="utf-8")
    done_ui, _ = commitments.mark_done(
        control, t_ui["id"], pr=404, ui_evidence=str(pass_dir), ai_evidence=ai_test, guard=real_guard,
        repo=repo, gh=gh,
    )
    assert done_ui["proof"]["ui_evidence"] == str(pass_dir)


def test_repair_4_reject_invalid_schema_numeric_lane_and_secrets_in_all_fields(reg_env) -> None:
    """Reject wrong schema, non-string lane in event log, and secret patterns in done_criterion/reason/lane."""
    env, control = reg_env["env"], reg_env["control"]
    t1, _ = commitments.add_requirement(
        control, kind="task", text="Normal task", origins=["L-1"], lane="alpha",
    )
    reg_file = commitments.events_path(control)
    with reg_file.open("a", encoding="utf-8") as fh:
        # Wrong schema on intake event must be skipped with warning, never mark directive intaken.
        fh.write(json.dumps({
            "schema": "unrelated.v9",
            "op": "intake",
            "directive_id": "L-FAKE-SCHEMA",
            "points": ["1"],
            "ts": "2026-12-20T00:00:00Z",
        }) + "\n")
        # Numeric lane on add event must be skipped with warning, never crash lane sorting.
        fh.write(json.dumps({
            "schema": commitments.SCHEMA,
            "op": "add",
            "id": "req-badlane",
            "kind": "task",
            "text": "Bad lane task",
            "origins": ["L-1"],
            "lane": 42,
            "ts": "2026-12-20T00:00:00Z",
        }) + "\n")

    state, warnings = commitments.load_state(control)
    assert "L-FAKE-SCHEMA" not in state["intakes"]
    assert "req-badlane" not in state["requirements"]
    assert all(isinstance(k, str) for k in state["lanes"])
    assert sorted(state["lanes"]) == ["alpha"]
    assert len(warnings) >= 2

    # Secrets in done_criterion, lane, reopen reason, supersede reason, move lane, and intake replaces reason must be refused.
    secret_val = "api_" + "key=" + "synthetic123456"
    with pytest.raises(ValueError, match="secret"):
        commitments.add_requirement(
            control, kind="task", text="Clean task", origins=["L-1"], lane="alpha",
            done_criterion=f"passes with {secret_val}",
        )
    with pytest.raises(ValueError, match="secret"):
        commitments.add_requirement(
            control, kind="task", text="Clean task", origins=["L-1"], lane=secret_val,
        )
    with pytest.raises(ValueError, match="secret"):
        commitments.reopen_requirement(control, t1["id"], reason=f"failed {secret_val}")
    with pytest.raises(ValueError, match="secret"):
        commitments.supersede_requirements(control, t1["id"], replaces=[t1["id"]], reason=f"why {secret_val}")
    with pytest.raises(ValueError, match="secret"):
        commitments.move_requirement(control, t1["id"], lane=secret_val)
    d_sec = devctx.record_directive(env, "1. Replace normal task with updated task.", source="test", supersedes=None, author="test")
    with pytest.raises(ValueError, match="secret"):
        commitments.intake_directive(
            control,
            d_sec["id"],
            [{
                "point": "1",
                "link": "replaces",
                "replaces": [t1["id"]],
                "reason": f"because {secret_val}",
                "requirement": {"kind": "task", "text": "Replace normal task with updated task", "lane": "alpha"},
            }],
        )


def test_regression_req_7ed542cb_overflow_preserves_mandatory_sections_in_order(reg_env) -> None:
    """When rules alone (or open tasks) exceed default budget, preserve handoff, all live rules,
    first 3 open tasks per lane, new since last cycle, and all pending directive IDs in original order."""
    env, control, repo, gh = reg_env["env"], reg_env["control"], reg_env["repo"], reg_env["gh"]

    # 1. Record 12 pending directives (>10)
    pending_ids: list[str] = []
    for i in range(12):
        d = devctx.record_directive(
            env, f"Synthetic pending directive {i:02d}", source="test", supersedes=None, author="test",
        )
        pending_ids.append(d["id"])
        env.now = env.now + timedelta(seconds=10)

    # 2. Add 65 live rules whose text alone exceeds DEFAULT_BUDGET_CHARS (12,000)
    rule_ids: list[str] = []
    for i in range(65):
        ev, _ = commitments.add_requirement(
            control,
            kind="rule",
            text=f"Overflow rule {i:02d}: " + ("preserve deterministic invariants " * 6),
            origins=[pending_ids[0]],
            now=env.now,
        )
        rule_ids.append(ev["id"])

    # 3. Add tasks across two lanes: lane alpha has 5 tasks (one unverified), lane beta has 2 tasks
    alpha_ids: list[str] = []
    for i in range(5):
        ev, _ = commitments.add_requirement(
            control,
            kind="task",
            text=f"Alpha lane task {i + 1}",
            origins=[pending_ids[1]],
            lane="alpha",
            now=env.now,
        )
        alpha_ids.append(ev["id"])
    gh.views[501] = {
        "number": 501,
        "state": "MERGED",
        "title": f"Complete {alpha_ids[1]}",
        "headRefName": "impl/alpha-2",
        "files": [{"path": "backend/tests/test_synth_unit.py"}],
    }
    commitments.mark_done(
        control,
        alpha_ids[1],
        pr=501,
        test_ref="backend/tests/test_synth_unit.py::test_synth_task",
        guard="backend/tests/test_synth_unit.py::test_synth_task",
        repo=repo,
        gh=gh,
    )
    with open(commitments.events_path(control), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"schema": commitments.SCHEMA, "op": "unverify", "id": alpha_ids[1]}) + "\n")

    beta_ids: list[str] = []
    for i in range(2):
        ev, _ = commitments.add_requirement(
            control,
            kind="task",
            text=f"Beta lane task {i + 1}",
            origins=[pending_ids[2]],
            lane="beta",
            now=env.now,
        )
        beta_ids.append(ev["id"])

    # 4. Record coordinator cycle handoff note, then add a new requirement after it, plus noisy findings
    env.now = env.now + timedelta(minutes=2)
    handoff_entry = devctx.append_entry(
        env, devctx.make_entry(env, "note", "Coordinator handoff marker req-7ed542cb", author="coordinator"),
    )
    env.now = env.now + timedelta(minutes=2)
    new_req_ev, _ = commitments.add_requirement(
        control,
        kind="task",
        text="Fresh post-handoff synthetic task",
        origins=[pending_ids[3]],
        lane="beta",
        now=env.now,
    )
    for i in range(20):
        devctx.append_entry(
            env, devctx.make_entry(env, "finding", f"Noisy finding {i:02d} " + "detail " * 25, author="test"),
        )

    packet = devctx.build_packet(env, fetch=True)
    rendered = devctx.render(packet)  # default 12,000 budget

    # All 5 mandatory sections preserved, in original order, without duplication
    headings = [
        "## Last cycle handoff (latest coordinator entry; a claim, not authority)",
        "## Live rules",
        "## Open tasks",
        "## New since last cycle",
        "## Unintaken directives (pending intake)",
    ]
    positions = [rendered.index(h) for h in headings]
    assert positions == sorted(positions)
    for h in headings:
        assert rendered.count(h) == 1

    # Handoff preserved
    assert handoff_entry["id"] in rendered
    assert "Coordinator handoff marker req-7ed542cb" in rendered

    # All live rules preserved, no duplication
    for i, rid in enumerate(rule_ids):
        assert f"Overflow rule {i:02d}:" in rendered
        assert rendered.count(rid) == 1

    # First 3 open tasks per lane preserved (with [UNVERIFIED] and overflow count), 4th/5th omitted
    for tid in alpha_ids[:3]:
        assert tid in rendered
    assert f"{alpha_ids[1]} [UNVERIFIED]" in rendered
    assert alpha_ids[3] not in rendered
    assert alpha_ids[4] not in rendered
    assert "(+2 more open in alpha)" in rendered
    for tid in beta_ids:
        assert tid in rendered

    # New since last cycle preserved
    assert "Fresh post-handoff synthetic task" in rendered
    assert rendered.count(new_req_ev["id"]) == 2  # once in Open tasks (beta #3) and once in New since last cycle

    # All pending directive IDs preserved
    for did in pending_ids:
        assert did in rendered

    # Non-mandatory sections omitted when mandatory sections exceed budget, honest notice
    assert "## Authority" not in rendered
    assert "## Findings, failed attempts, notes" not in rendered
    assert "other sections omitted, mandatory sections exceed 12000 chars" in rendered
    assert "all live rules preserved" in rendered
    assert "all pending directive IDs preserved" in rendered
    assert "non-rule sections truncated" not in rendered

    # Untruncated behavior unchanged when budget is large enough
    untruncated = devctx.render(packet, budget=1_000_000)
    assert "## Authority" in untruncated
    assert "## Findings, failed attempts, notes" in untruncated
    assert "use --max-chars or --json" not in untruncated


def test_regression_req_7ed542cb_zero_rules_open_tasks_overflow_and_bounded_tail(reg_env) -> None:
    """With 0 rules and 0 pending directives, overflowing Open tasks preserves all mandatory sections
    and gives an honest notice without falsely claiming pending directive IDs; smaller registers
    keep other sections bounded within budget."""
    env, control = reg_env["env"], reg_env["control"]

    d1 = devctx.record_directive(env, "1. Queue across many lanes.", source="test", supersedes=None, author="test")
    commitments.intake_directive(
        control,
        d1["id"],
        [{"point": "1", "link": "new", "requirement": {"kind": "task", "text": "Queue across many lanes", "lane": "lane-000"}}],
    )
    env.now = env.now + timedelta(minutes=1)
    devctx.append_entry(env, devctx.make_entry(env, "note", "Zero-rule handoff note", author="coordinator"))
    env.now = env.now + timedelta(minutes=1)

    # First check bounded tail when mandatory sections fit within budget
    for i in range(40):
        devctx.append_entry(
            env, devctx.make_entry(env, "finding", f"Tail finding {i:02d} " + "payload " * 25, author="test"),
        )
    small_packet = devctx.build_packet(env, fetch=True)
    bounded = devctx.render(small_packet, budget=3_500)
    assert len(bounded) <= 3_500
    assert "## Authority" in bounded
    assert "## Last cycle handoff" in bounded
    assert "## Live rules" in bounded
    assert "## Open tasks" in bounded
    assert "## New since last cycle" in bounded
    assert "other sections truncated at 3500 chars" in bounded
    assert "all pending directive IDs preserved" not in bounded

    # Bounded Authority when Authority + mandatory exceeds budget, but out[0] + mandatory fits
    big_auth_packet = dict(small_packet)
    big_auth_packet["status_ready"] = [
        {"spec": f"9{i:02d}", "name": f"SYNTH-{i:02d}", "deps_merged": True, "deps": []}
        for i in range(80)
    ]
    bounded_auth = devctx.render(big_auth_packet, budget=3_500)
    assert len(bounded_auth) <= 3_500
    assert bounded_auth.index("## Last cycle handoff") < bounded_auth.index("## Live rules")
    assert bounded_auth.index("## Live rules") < bounded_auth.index("## Open tasks")
    assert bounded_auth.index("## Open tasks") < bounded_auth.index("## New since last cycle")
    assert "Zero-rule handoff note" in bounded_auth
    assert "other sections truncated at 3500 chars" in bounded_auth

    # Now add 110 lanes so Open tasks alone exceeds DEFAULT_BUDGET_CHARS with 0 rules & 0 pending directives
    for idx in range(1, 111):
        commitments.add_requirement(
            control,
            kind="task",
            text=f"Many-lane synthetic task {idx:03d} " + ("detail " * 8),
            origins=[d1["id"]],
            lane=f"lane-{idx:03d}",
            now=env.now,
        )
    new_after, _ = commitments.add_requirement(
        control,
        kind="task",
        text="Newest synthetic task after handoff",
        origins=[d1["id"]],
        lane="lane-zzz",
        now=env.now,
    )

    overflow_packet = devctx.build_packet(env, fetch=True)
    overflow_rendered = devctx.render(overflow_packet)
    assert overflow_rendered.index("## Last cycle handoff") < overflow_rendered.index("## Live rules")
    assert overflow_rendered.index("## Live rules") < overflow_rendered.index("## Open tasks")
    assert overflow_rendered.index("## Open tasks") < overflow_rendered.index("## New since last cycle")
    assert "## Unintaken directives (pending intake)" not in overflow_rendered
    assert "Zero-rule handoff note" in overflow_rendered
    assert "lane-001 #1" in overflow_rendered
    assert "lane-110 #1" in overflow_rendered
    assert new_after["id"] in overflow_rendered
    assert "other sections omitted, mandatory sections exceed 12000 chars" in overflow_rendered
    assert "all live rules preserved" in overflow_rendered
    assert "all pending directive IDs preserved" not in overflow_rendered
