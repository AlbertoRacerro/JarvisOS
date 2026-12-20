"""Spec 493: append-only commitment register and devctx recovery integration (offline)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import timedelta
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
    base = _commit(repo, {"docs/specs/STATUS.md": STATUS_MD, "app/core.py": "x = 1\n"}, "base")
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
    control, repo, gh = reg_env["control"], reg_env["repo"], reg_env["gh"]
    gh.views[55] = {"number": 55, "state": "MERGED"}

    orig_text_1 = "Original synthetic task one"
    orig_text_2 = "Original synthetic task two"
    orig_rule = "Original synthetic rule"

    ev1, _ = commitments.add_requirement(control, kind="task", text=orig_text_1, origins=["dir-synth-010"], lane="l1")
    ev2, _ = commitments.add_requirement(control, kind="task", text=orig_text_2, origins=["dir-synth-010"], lane="l1")
    evr, _ = commitments.add_requirement(control, kind="rule", text=orig_rule, origins=["dir-synth-010"])
    id1, id2, idr = ev1["id"], ev2["id"], evr["id"]

    # Exercise every command: move, done, reopen, intake, supersede, show, list, next, rules
    commitments.move_requirement(control, id2, lane="l2", origin="dir-synth-011")
    commitments.mark_done(control, id2, pr=55, guard="tests/test_commitments_register.py", gh=gh)
    commitments.reopen_requirement(control, id2, reason="recheck edge case")
    ev_new, _ = commitments.add_requirement(
        control, kind="task", text="Replacement synthetic task", origins=["dir-synth-012"], lane="l1",
    )
    new_id = ev_new["id"]
    commitments.supersede_requirements(control, new_id, replaces=[id1], reason="narrowed scope")

    intake_payload = [
        {"point": "p1", "link": "covered", "covered_by": idr},
        {"point": "p2", "link": "new", "requirement": {"kind": "task", "text": "Intake task", "lane": "l1"}},
    ]
    commitments.intake_directive(control, "dir-synth-013", intake_payload, declared_points=["p1", "p2"])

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
    control, repo = reg_env["control"], reg_env["repo"]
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

    before_text = commitments.events_path(control).read_text(encoding="utf-8")

    # 1. Incomplete intake (missing point 'p2') -> rejected, nothing written
    incomplete_file = tmp_path / "incomplete.json"
    incomplete_file.write_text(json.dumps([
        {"point": "p1", "link": "covered", "covered_by": live_ev["id"]},
    ]), encoding="utf-8")
    r_inc = _run_cli(control, repo, "intake", "dir-synth-021", str(incomplete_file), "--points", "p1,p2")
    assert r_inc.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 2. Citing non-existent requirement -> rejected, nothing written
    missing_ref_file = tmp_path / "missing_ref.json"
    missing_ref_file.write_text(json.dumps([
        {"point": "p1", "link": "covered", "covered_by": "req-doesnotexist"},
    ]), encoding="utf-8")
    r_miss = _run_cli(control, repo, "intake", "dir-synth-021", str(missing_ref_file), "--points", "p1")
    assert r_miss.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 3. Citing already superseded requirement -> rejected, nothing written
    dead_ref_file = tmp_path / "dead_ref.json"
    dead_ref_file.write_text(json.dumps([
        {"point": "p1", "link": "covered", "covered_by": sup_ev["id"]},
    ]), encoding="utf-8")
    r_dead = _run_cli(control, repo, "intake", "dir-synth-021", str(dead_ref_file), "--points", "p1")
    assert r_dead.returncode != 0
    assert commitments.events_path(control).read_text(encoding="utf-8") == before_text

    # 4. Complete valid intake with new + covered + replaces -> succeeds
    valid_file = tmp_path / "valid.json"
    valid_file.write_text(json.dumps([
        {"point": "p1", "link": "covered", "covered_by": live_ev["id"]},
        {"point": "p2", "link": "new", "requirement": {"kind": "rule", "text": "New intake rule"}},
        {
            "point": "p3",
            "link": "replaces",
            "replaces": [old_ev["id"]],
            "reason": "updated by dir-synth-021",
            "requirement": {"kind": "task", "text": "Replacement from intake", "lane": "core"},
        },
    ]), encoding="utf-8")
    r_ok = _run_cli(control, repo, "intake", "dir-synth-021", str(valid_file), "--points", "p1,p2,p3")
    assert r_ok.returncode == 0, r_ok.stderr

    state, _ = commitments.load_state(control)
    assert "dir-synth-021" in state["requirements"][live_ev["id"]]["origins"]
    assert state["requirements"][old_ev["id"]]["status"] == "superseded"
    assert "dir-synth-021" in state["intakes"]


def test_ac5_done_requires_proof_reopen_and_rules_refuse_done(reg_env) -> None:
    control, gh = reg_env["control"], reg_env["gh"]
    gh.views[101] = {"number": 101, "state": "OPEN"}
    gh.views[102] = {"number": 102, "state": "MERGED"}

    task_ev, _ = commitments.add_requirement(control, kind="task", text="Verify proof gate", origins=["dir-synth-030"])
    rule_ev, _ = commitments.add_requirement(control, kind="rule", text="Never mark rules done", origins=["dir-synth-030"])
    tid, rid = task_ev["id"], rule_ev["id"]

    # Missing PR/test
    with pytest.raises(ValueError, match="--pr N .* or --test"):
        commitments.mark_done(control, tid, guard="test_x", gh=gh)

    # Missing guard
    with pytest.raises(ValueError, match="non-empty --guard"):
        commitments.mark_done(control, tid, pr=102, guard="  ", gh=gh)

    # Unmerged PR
    with pytest.raises(ValueError, match="not MERGED"):
        commitments.mark_done(control, tid, pr=101, guard="test_x", gh=gh)

    # Rule refuses done
    with pytest.raises(ValueError, match="rules never become done"):
        commitments.mark_done(control, rid, pr=102, guard="test_x", gh=gh)

    # Succeeds with merged PR + guard
    done_ev, _ = commitments.mark_done(control, tid, pr=102, guard="tests/test_commitments_register.py::test_ac5", gh=gh)
    assert done_ev["proof"]["pr"] == 102
    assert done_ev["proof"]["pr_state"] == "MERGED"
    assert done_ev["proof"]["guard"] == "tests/test_commitments_register.py::test_ac5"
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "done"

    # Reopen returns to open
    commitments.reopen_requirement(control, tid, reason="regression found")
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "open"

    # Non-PR work succeeds with --test + --guard
    commitments.mark_done(control, tid, test_ref="pytest:test_ac5", guard="tests/test_commitments_register.py::test_ac5")
    state, _ = commitments.load_state(control)
    assert state["requirements"][tid]["status"] == "done"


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
