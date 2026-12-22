"""Directive L20261221223750-11e3: a roadmap cycle keeps working while jobs run; the coordinator decides when to pause."""
from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from test_relay_continuity import (
    DIRECTIVE,
    SUCCESS,
    T0,
    Env,
    Roadmap,
    journal_events,
    mission_def,
    rc,
    run_mission,
    start_mission,
)

JOB = "j-20261221T220356Z-ade7ac"
OTHER = "j-20261221T193821Z-01f29a"
SHA = "1" * 40
WAIT = f"RELAY_STATUS continue\nJOB-WAIT: {JOB}"
PAUSE = f"{WAIT}\nNOTHING-ELSE: every open item needs this run"
DONE = ("claude", SUCCESS, "propose_done")


def cycle(tmp_path: Path, *script: Any) -> tuple[Env, dict[str, Any]]:
    env = Env(tmp_path, list(script))
    mission = mission_def("roadmap cycle", checks={0: {"kind": "coordinator_cycle"}})
    env.host.task_check = lambda check: None
    env.jobs[JOB] = {"status": "running"}
    env.entries = []
    env.host.read_ledger = lambda: env.entries
    start_mission(env, mission)
    return env, mission


def says(text: str) -> tuple[str, Any, str, str]:
    return ("claude", SUCCESS, "continue", text)


def test_a_wait_line_does_not_suspend_a_cycle(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(WAIT), DONE)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert sum(env.clock.slept) == 0  # the next turn starts at once although the job still runs
    task = env.relay.launches[1]["task"]
    assert "You are not suspended" in task and f"- JOB {JOB}: running" in task and "NOTHING-ELSE" in task
    assert "task_wait_continued" in journal_events(env.store) and "task_wait_suspended" not in journal_events(env.store)


def test_a_wait_still_suspends_an_explicit_mission(tmp_path: Path) -> None:
    env = Env(tmp_path, [says(WAIT), DONE])
    env.jobs[JOB] = {"status": "running"}
    mission = mission_def("one bounded task")
    start_mission(env, mission)
    assert run_mission(env, mission)[0] == "idle"
    assert sum(env.clock.slept) >= rc.WAIT_TIMEOUT_SECONDS


def test_the_coordinator_can_pause_and_is_asked_again_within_minutes(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(PAUSE), says(PAUSE), DONE)
    assert run_mission(env, mission)[0] == "idle"
    assert "nothing changed" in env.relay.launches[1]["task"]
    # A pause without events doubles: 15 minutes, then 30.
    assert 45 * 60 <= sum(env.clock.slept) < 46 * 60


def test_the_first_finished_job_ends_the_pause(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(f"{PAUSE}\nJOB-WAIT: {OTHER}"), DONE)
    env.host.job_status = lambda j: {"status": "succeeded" if j == OTHER and env.clock.now() >= T0 + timedelta(minutes=2)
                                     else "running"}
    assert run_mission(env, mission)[0] == "idle"
    task = env.relay.launches[1]["task"]
    assert "a job finished" in task and f"- JOB {OTHER}: succeeded" in task and f"- JOB {JOB}: running" in task
    assert sum(env.clock.slept) < 5 * 60


def test_finished_checks_end_the_pause(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(f"{PAUSE}\nCI-WAIT: 42@{SHA}"), DONE)
    env.ci[(42, SHA)] = {"observed_head": SHA, "state": "open", "required_checks": ["backend"],
                         "checks": [{"name": "backend", "status": "completed", "conclusion": "success"}]}
    assert run_mission(env, mission)[0] == "idle"
    assert "PR checks finished" in env.relay.launches[1]["task"] and sum(env.clock.slept) < 5 * 60


def test_an_outcome_already_told_never_ends_another_pause(tmp_path: Path) -> None:
    text = f"{PAUSE}\nCI-WAIT: 42@{SHA}\nJOB-WAIT: {OTHER}"
    env, mission = cycle(tmp_path, says(text), says(text), says(text), says(text), DONE)
    env.jobs[JOB] = {"status": "failed"}  # finished, OTHER is not registered and the checks have failed
    env.ci[(42, SHA)] = {"observed_head": SHA, "state": "open", "required_checks": ["backend"],
                         "checks": [{"name": "backend", "status": "completed", "conclusion": "failure"}]}
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert sum(env.clock.slept) >= rc.CYCLE_PAUSE_SECONDS


def test_a_new_directive_ends_the_pause_and_reaches_the_resumed_turn(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(PAUSE), DONE)
    text = tmp_path / "directive.md"
    text.write_text("Commission the new worker first.")
    entry = {"id": "L20261221223750-11e3", "kind": "directive", "ts": rc.iso(T0 + timedelta(minutes=3)),
             "author": "unknown", "directive": {"path": str(text), "sha256": hashlib.sha256(text.read_bytes()).hexdigest()}}
    env.host.read_ledger = lambda: [entry] if env.clock.now() >= T0 + timedelta(minutes=3) else []
    assert run_mission(env, mission)[0] == "idle"
    launch = env.relay.launches[1]
    assert launch["parent"] is not None  # the same session goes on, and still sees the directive
    assert "the maintainer wrote" in launch["task"] and "Commission the new worker first." in launch["task"]
    assert sum(env.clock.slept) < 6 * 60


def test_a_changed_directive_file_is_never_quoted(tmp_path: Path) -> None:
    text = tmp_path / "directive.md"
    text.write_text("tampered")
    entry = {"id": "L20261221223750-11e3", "kind": "directive", "ts": "2026-12-21T22:37:50Z",
             "directive": {"path": str(text), "sha256": "0" * 64}}
    block, ids = rc.new_directives_block([entry], "2026-12-21T22:00:00Z")
    assert ids == [entry["id"]] and "tampered" not in block and "devctx.py recover" in block
    assert rc.new_directives_block([entry], "2026-12-21T23:00:00Z") == ("", [])
    assert rc.new_directives_block([entry, {"id": "x", "supersedes": [entry["id"]]}], "2026-12-21T22:00:00Z") == ("", [])


def test_a_coordinator_that_only_repeats_the_wait_pauses_instead_of_spinning(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, *[says(WAIT)] * 5, DONE)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    # Turn 2 was told that work remains and returned at once; from then on every empty turn pauses, longer each time.
    assert sum(env.clock.slept) >= (1 + 2 + 4 + 8) * rc.CYCLE_PAUSE_SECONDS


def test_a_pause_survives_a_restart(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(PAUSE), DONE)
    sleep = env.clock.sleep

    def stop_once(seconds: float) -> None:
        sleep(seconds)
        env.store.stop_path.write_text("stop")
    env.host.sleep = stop_once
    result, sup = run_mission(env, mission)
    assert result == "stopped" and sup.state["wait"]["pause_seconds"] == rc.CYCLE_PAUSE_SECONDS
    env.store.stop_path.unlink()
    env.host.sleep = sleep
    assert run_mission(env, mission, sup.state["head_session"])[0] == "idle"
    assert len(env.relay.launches) == 2 and sum(env.clock.slept) < 16 * 60


def test_a_pause_that_names_no_job_survives_a_restart(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says("RELAY_STATUS continue\n`NOTHING-ELSE: everything needs the maintainer`"), DONE)
    sleep = env.clock.sleep

    def stop_once(seconds: float) -> None:
        sleep(seconds)
        env.store.stop_path.write_text("stop")
    env.host.sleep = stop_once
    result, sup = run_mission(env, mission)
    assert result == "stopped" and env.store.load()["wait"]["pause_reason"] == "everything needs the maintainer"
    env.store.stop_path.unlink()
    env.host.sleep = sleep
    assert run_mission(env, mission, sup.state["head_session"])[0] == "idle" and len(env.relay.launches) == 2


def test_an_empty_wait_without_a_pause_is_still_corrupt() -> None:
    state = rc.default_state()
    state["wait"] = {"jobs": [], "ci": [], "started_at": rc.iso(T0)}
    assert rc.validate_state(state) == "bad wait record"
    state["wait"]["pause_seconds"] = 900
    assert rc.validate_state(state) is None


def test_busy_turns_that_only_repeat_the_wait_settle_the_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.Supervisor, "_found_nothing", lambda self, report: None)  # every turn looks productive
    env, mission = cycle(tmp_path, *[says(WAIT)] * (rc.MAX_TASK_CHECKPOINTS + 5))
    result, sup = run_mission(env, mission)
    assert result == "idle" and len(env.relay.launches) == rc.MAX_TASK_CHECKPOINTS
    assert sup.state["mission"]["done"][0]["outcome"] == "cycle_settled" and sup.state["wait"] is None


def test_pauses_also_settle_a_cycle_in_the_end(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, *[says(PAUSE)] * (rc.MAX_TASK_CHECKPOINTS + 5))
    result, sup = run_mission(env, mission)
    assert result == "idle" and len(env.relay.launches) == rc.MAX_TASK_CHECKPOINTS
    assert sup.state["mission"]["done"][0]["outcome"] == "cycle_settled" and sup.state["wait"] is None


def test_the_coordinator_is_asked_to_judge_not_to_follow_a_list() -> None:
    task = rc.ROADMAP_TASK
    assert "senior developer responsible for JarvisOS" in task and "you decide how, when, in what order" in task
    assert "what already queued it makes urgent" in task and "when a request is naive or wasteful, say so" in task
    assert "take it and tell the maintainer why" in task and "finished designs or variants" in task
    assert "leave in place only what the maintainer calls binding" in task and "`plan.json`" in task
    process = (Path(rc.__file__).resolve().parents[1] / "docs/PROCESS.md").read_text(encoding="utf-8")
    assert "commitments.py move --reason" in process


def test_a_wait_saved_by_the_older_supervisor_continues_with_the_directives_it_missed(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(PAUSE), DONE)
    sleep = env.clock.sleep

    def stop_once(seconds: float) -> None:
        sleep(seconds)
        env.store.stop_path.write_text("stop")
    env.host.sleep = stop_once
    _, sup = run_mission(env, mission)
    env.store.stop_path.unlink()
    env.host.sleep = sleep
    old = env.store.load()
    for key in ("pause_seconds", "pause_reason"):
        old["wait"].pop(key)
    old.pop("directives_seen_at")
    env.store.save(old, env.clock.now())
    text = tmp_path / "directive.md"
    text.write_text("Work in parallel.")
    env.entries.append({"id": "L20261221221646-8e3b", "kind": "directive", "ts": rc.iso(env.clock.now()),
                        "directive": {"path": str(text), "sha256": hashlib.sha256(text.read_bytes()).hexdigest()}})
    slept = sum(env.clock.slept)
    assert run_mission(env, mission, sup.state["head_session"])[0] == "idle"
    assert sum(env.clock.slept) == slept and "Work in parallel." in env.relay.launches[1]["task"]


def test_checks_that_turn_green_on_the_same_head_end_the_pause(tmp_path: Path) -> None:
    text = f"RELAY_STATUS continue\nCI-WAIT: 42@{SHA}\nNOTHING-ELSE: the checks run again"
    env, mission = cycle(tmp_path, says(text), says(text), DONE)

    def checks(pr: int, sha: str) -> dict[str, Any]:
        done = "success" if env.clock.now() >= T0 + timedelta(minutes=3) else "failure"
        return {"observed_head": SHA, "state": "open", "required_checks": ["backend"],
                "checks": [{"name": "backend", "status": "completed", "conclusion": done}]}
    env.host.pr_ci_status = checks
    assert run_mission(env, mission)[0] == "idle"
    assert "check_failed" in env.relay.launches[1]["task"] and "PR checks finished" in env.relay.launches[2]["task"]
    assert sum(env.clock.slept) < 5 * 60


def test_the_next_turn_is_told_the_real_state_of_the_checks(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(f"RELAY_STATUS continue\nCI-WAIT: 42@{SHA}"), DONE)
    env.ci[(42, SHA)] = {"observed_head": SHA, "state": "open", "required_checks": ["backend"],
                         "checks": [{"name": "backend", "status": "completed", "conclusion": "failure"}]}
    assert run_mission(env, mission)[0] == "idle"
    assert f"- CI PR #42@{SHA}: check_failed" in env.relay.launches[1]["task"] and sum(env.clock.slept) == 0


def test_a_job_that_finished_while_the_owner_was_down_is_reported_as_finished(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, says(PAUSE), DONE)
    sleep = env.clock.sleep

    def stop_once(seconds: float) -> None:
        sleep(seconds)
        env.store.stop_path.write_text("stop")
    env.host.sleep = stop_once
    _, sup = run_mission(env, mission)
    env.store.stop_path.unlink()
    env.host.sleep = sleep
    env.jobs[JOB] = {"status": "succeeded"}
    sleep(3600)
    assert run_mission(env, mission, sup.state["head_session"])[0] == "idle"
    assert "a job finished" in env.relay.launches[1]["task"] and f"{JOB}: succeeded" in env.relay.launches[1]["task"]


def test_many_checkpoints_settle_a_cycle_instead_of_holding(tmp_path: Path) -> None:
    env, mission = cycle(tmp_path, *[says("checkpointed")] * rc.MAX_TASK_CHECKPOINTS)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None and sup.state["mission"]["next"] == 1
    assert sup.state["mission"]["done"][0]["outcome"] == "cycle_settled"


@pytest.mark.parametrize("status", ["blocked", "propose_done"])
def test_a_quiet_roadmap_is_looked_at_again_with_a_growing_interval(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    road = Roadmap(tmp_path, monkeypatch, *["r0"] * 400)
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    waited = []
    outcome = road.step()
    for _ in range(3):
        road.finish(outcome.split(":")[2], relay_status=status)
        start = road.minute
        while not (outcome := road.step()).startswith("roadmap:submitted:"):
            assert outcome.startswith("roadmap:paused:") and road.minute - start < 300
        waited.append(road.minute - start)
    assert waited == sorted(waited) and 30 <= waited[0] <= 32 and 60 <= waited[1] <= 62 and 120 <= waited[2] <= 122


def test_closing_requirements_counts_as_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, *["r0"] * 9)
    register = road.root.parent / "commitments" / "events.jsonl"
    register.parent.mkdir()
    register.write_text("one\n")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    register.write_text("one\ntwo\n")
    road.finish(first)
    second = road.step()
    assert second.startswith("roadmap:submitted:")
    road.finish(second.split(":")[2])
    assert road.step() == "roadmap:paused:no_progress"  # nothing was closed this time


def test_a_directive_wakes_a_blocked_roadmap_that_also_waits_for_a_job(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, *["r0"] * 9)
    entries: list[dict[str, Any]] = [{"id": DIRECTIVE, "kind": "directive"}]
    monkeypatch.setattr(rc.devctx, "read_ledger", lambda env: entries)
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    session = rc.mission_store(road.root, first).load()["head_session"]
    turn = rc.last_turn_dir(road.repo / ".agent-relay/sessions" / session)
    (turn / "last-message.txt").write_text(f"JOB-WAIT: {JOB}\nRELAY_STATUS blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"
    entries.append({"id": "L20261221223750-11e3", "kind": "directive", "author": "maintainer",
                    "ts": rc.iso(T0 + timedelta(hours=1))})
    assert road.step().startswith("roadmap:submitted:")


def test_a_blocked_roadmap_resumes_once_for_a_job_that_is_already_finished(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, *["r0"] * 99)
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    rc.relay_jobs.write_json_atomic(road.root / "jobs" / f"{JOB}.json", {
        "schema": rc.relay_jobs.SCHEMA, "id": JOB, "status": "succeeded", "pid": None, "pid_start": None})
    outcome = road.step()
    for expected in ("roadmap:submitted:", "roadmap:paused:coordinator_blocked"):
        mid = outcome.split(":")[2]
        road.finish(mid, relay_status="blocked")
        session = rc.mission_store(road.root, mid).load()["head_session"]
        turn = rc.last_turn_dir(road.repo / ".agent-relay/sessions" / session)
        (turn / "last-message.txt").write_text(f"JOB-WAIT: {JOB}\nRELAY_STATUS blocked")
        assert road.step() == "roadmap:paused:coordinator_blocked"
        assert (outcome := road.step()).startswith(expected)


def test_a_directive_written_during_the_last_turn_wakes_the_roadmap(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, *["r0"] * 9)
    entries: list[dict[str, Any]] = [{"id": DIRECTIVE, "kind": "directive"}]
    monkeypatch.setattr(rc.devctx, "read_ledger", lambda env: entries)
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    store = rc.mission_store(road.root, first)
    state = store.load()
    state["directives_seen_at"] = rc.iso(T0)
    store.save(state, T0)
    entries.append({"id": "L20261221223750-11e3", "kind": "directive", "author": "maintainer",
                    "ts": rc.iso(T0 + timedelta(seconds=30))})
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert road.step().startswith("roadmap:submitted:")
