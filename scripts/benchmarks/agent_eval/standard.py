#!/usr/bin/env python3
"""Benchmark standard v1 (spec 422): case sheet, outcome-only score, general two-stage grading, per-cell report.

Stage 1 is the deterministic content score; stage 2 is a recorded reviewer grade that confirms or overrides it, with
an invention rule. Everything is keyed by run label, so any number of runs (one included) can be exported and
reviewed. Report helpers use the standard library; `runner.py` is imported lazily for check execution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import vault_guard

STANDARD_ID = "bench-standard-v1"
SCORE_VERSION = "bench-score-v2-quantity"

DOMAINS: tuple[str, ...] = (
    "calculation_process", "cfd", "cad", "fem", "optics_light", "biology", "materials", "economics",
    "literature_patents", "project_memory", "navigation",
)
CAPABILITIES: tuple[str, ...] = (
    "understanding", "planning", "tool_use", "long_chain", "memory_retrieval", "missing_data",
    "involve_maintainer", "consult_stronger_model", "state_reliability",
)
LEVELS: tuple[str, ...] = ("L1", "L2", "L3", "L4")
PROVENANCE_KINDS: tuple[str, ...] = (
    "deterministic_solver", "public_validation_case", "textbook", "literature", "synthetic",
)
ARTIFACT_CHECK_KINDS = frozenset({"tool_called", "studio_draft"})
CASE_SHEET_FIELDS: tuple[str, ...] = (
    "domain", "capabilities", "level", "provenance", "traps", "rubric", "variant_of",
)

LABEL_RIGHT_TOOL_WRONG_ANSWER = "right_tool_wrong_answer"

_EPS = 1e-9
_DOI = re.compile(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?10\.\d{4,9}/\S+$", re.IGNORECASE)


def _runner() -> Any:
    from scripts.benchmarks.agent_eval import runner
    return runner


def is_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _nonempty(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


# --- Case sheet -----------------------------------------------------------------------------------------------

def is_standard(task_data: dict[str, Any]) -> bool:
    """True when the task file declares the standard; any other `standard` value is rejected."""
    if "standard" not in task_data:
        return False
    if task_data["standard"] != STANDARD_ID:
        raise ValueError(f"Unknown standard {task_data['standard']!r}; only {STANDARD_ID!r} is supported")
    return True


def _validate_check(check: Any, fail: Any, *, allow_artifact: bool) -> None:
    if not isinstance(check, dict):
        if not allow_artifact:
            raise fail("each rubric check must be a dict")
        return
    if not allow_artifact and check.get("kind") in ARTIFACT_CHECK_KINDS:
        raise fail("rubric checks must be non-artifact checks")
    if check.get("kind") != "quantity":
        return
    if not is_number(check.get("value")) or not _nonempty(check.get("unit")):
        raise fail("quantity checks need a finite value and non-empty unit")
    for tolerance in ("rel_tol", "abs_tol"):
        if tolerance == "abs_tol" and tolerance not in check:
            continue
        if not is_number(check.get(tolerance)) or float(check[tolerance]) < 0:
            raise fail(f"quantity check {tolerance} must be finite and non-negative")


def _has_rubric_checks(rubric: Any) -> bool:
    return (
        isinstance(rubric, list)
        and bool(rubric)
        and all(
            isinstance(item, dict) and isinstance(item.get("checks"), list) and bool(item["checks"])
            for item in rubric
        )
    )


def validate_case_sheet(task: dict[str, Any], *, required: bool) -> None:
    """Validate the case-sheet fields of one task; `required` makes the core fields mandatory."""
    tid = task.get("id")
    present = [f for f in CASE_SHEET_FIELDS if f in task]
    if not required and not present:
        return

    def fail(msg: str) -> ValueError:
        return ValueError(f"Task {tid}: {msg}")

    for field in ("domain", "capabilities", "level", "provenance", "reference"):
        if required and field not in task:
            raise fail(f"{field} is required by {STANDARD_ID}")
    if required and not (is_number(task["reference"]) or _nonempty(task["reference"])):
        raise fail("reference must be a finite number or non-empty string")
    if "domain" in task and task["domain"] not in DOMAINS:
        raise fail(f"domain must be one of {', '.join(DOMAINS)}")
    if "capabilities" in task:
        caps = task["capabilities"]
        if not isinstance(caps, list) or not 1 <= len(caps) <= 3 or len(set(map(str, caps))) != len(caps):
            raise fail("capabilities must list 1 to 3 distinct values")
        if any(c not in CAPABILITIES for c in caps):
            raise fail(f"capabilities must come from {', '.join(CAPABILITIES)}")
    if "level" in task and task["level"] not in LEVELS:
        raise fail(f"level must be one of {', '.join(LEVELS)}")
    if "provenance" in task:
        prov = task["provenance"]
        if not isinstance(prov, dict) or prov.get("kind") not in PROVENANCE_KINDS:
            raise fail(f"provenance.kind must be one of {', '.join(PROVENANCE_KINDS)}")
        if not _nonempty(prov.get("source")):
            raise fail("provenance.source must be a non-empty string")
        if prov["kind"] == "literature" and not _DOI.match(prov["source"].strip()):
            raise fail("literature provenance needs a DOI as source")
    if "traps" in task:
        traps = task["traps"]
        if not isinstance(traps, list) or not all(_nonempty(t) for t in traps):
            raise fail("traps must be a list of non-empty strings")
    if "variant_of" in task and not _nonempty(task["variant_of"]):
        raise fail("variant_of must be a non-empty case id")
    max_points = float(task.get("max_points", 2.0))
    if task.get("level") == "L4" and "rubric" not in task:
        raise fail("L4 cases need a rubric")
    if "rubric" in task:
        rubric = task["rubric"]
        if not isinstance(rubric, list) or not rubric:
            raise fail("rubric must be a non-empty list of {criterion, points}")
        for item in rubric:
            if not isinstance(item, dict) or not _nonempty(item.get("criterion")) or not is_number(item.get("points")) \
                    or float(item["points"]) < 0:
                raise fail("each rubric item needs a criterion and non-negative points")
            if "checks" in item:
                item_checks = item["checks"]
                if not isinstance(item_checks, list):
                    raise fail("rubric item checks must be a list")
                for check in item_checks:
                    _validate_check(check, fail, allow_artifact=False)
        if abs(sum(float(i["points"]) for i in rubric) - max_points) > _EPS:
            raise fail(f"rubric points must sum to max_points ({max_points})")
    for check in task.get("checks", []):
        _validate_check(check, fail, allow_artifact=True)


def validate_task_file(task_data: dict[str, Any]) -> bool:
    """Validate the case sheets of a task file before any request; returns whether it declares the standard."""
    standard = is_standard(task_data)
    tasks = task_data.get("tasks", [])
    for task in tasks:
        validate_case_sheet(task, required=standard)
        if standard and task.get("level") != "L4" and not [
            c for c in task.get("checks", []) if c.get("kind") not in ARTIFACT_CHECK_KINDS
        ]:
            raise ValueError(f"Task {task.get('id')}: {STANDARD_ID} needs at least one content check")
    ids = {t.get("id") for t in tasks}
    for task in tasks:
        parent = task.get("variant_of")
        if parent is not None and (parent not in ids or parent == task.get("id")):
            raise ValueError(f"Task {task.get('id')}: variant_of {parent!r} is not another case in the file")
    return standard


# --- Outcome-only score ---------------------------------------------------------------------------------------

def score_rubric_checks(answer: str, rubric: list[dict[str, Any]]) -> tuple[float, int, int, list[dict[str, Any]]]:
    """Score each rubric item's checks deterministically when every item has non-empty checks."""
    if not _has_rubric_checks(rubric):
        raise ValueError("score_rubric_checks requires every rubric item to have a non-empty checks list")
    runner = _runner()
    total_points = 0.0
    total_passed = 0
    total_checks = 0
    rubric_scores: list[dict[str, Any]] = []
    for item in rubric:
        item_checks = item["checks"]
        item_passed = sum(1 for c in item_checks if runner.check_outcome(answer, c, None)[0])
        item_total = len(item_checks)
        item_points = float(item["points"])
        earned = item_points * (item_passed / item_total)
        total_points += earned
        total_passed += item_passed
        total_checks += item_total
        rubric_scores.append({
            "criterion": item["criterion"],
            "points": item_points,
            "earned": earned,
            "passed": item_passed,
            "total": item_total,
        })
    return total_points, total_passed, total_checks, rubric_scores


def score_outcome_only(answer: str | None, flow_state: str, task: dict[str, Any],
                       context: dict[str, Any] | None) -> tuple[float, int, int, list[str], dict[str, Any]]:
    """Score content checks only; artifact checks are recorded as tool path and never count in points.

    Returns (points, passed, total content checks, notes, extra repetition fields).
    """
    runner = _runner()
    checks = task.get("checks", [])
    content = [c for c in checks if c.get("kind") not in ARTIFACT_CHECK_KINDS]
    tool_checks = [c for c in checks if c.get("kind") in ARTIFACT_CHECK_KINDS]
    max_points = float(task.get("max_points", 2.0))

    tool_path: list[dict[str, Any]] = []
    for check in tool_checks:
        if not context or not context.get("data_root") or not context.get("thread_id"):
            tool_path.append({"kind": check.get("kind"), "passed": None, "note": "unavailable: no data root or thread"})
            continue
        ok, reason = runner.check_outcome(answer or "", check, context)
        tool_path.append({"kind": check.get("kind"), "passed": ok, **({"note": reason} if reason else {})})

    completed = flow_state in runner.COMPLETED_FLOW_STATES and bool(answer and answer.strip())
    right_tool = bool(tool_path) and all(t["passed"] is True for t in tool_path)
    rubric = task.get("rubric")
    if not content and _has_rubric_checks(rubric):
        assert isinstance(rubric, list)
        if completed:
            points, passed, total_checks, rubric_scores = score_rubric_checks(answer or "", rubric)
        else:
            points = 0.0
            passed = 0
            total_checks = sum(len(item["checks"]) for item in rubric)
            rubric_scores = [
                {
                    "criterion": item["criterion"],
                    "points": float(item["points"]),
                    "earned": 0.0,
                    "passed": 0,
                    "total": len(item["checks"]),
                }
                for item in rubric
            ]
        wrong = passed != total_checks
        extra = {
            "stage1_scored": True,
            "tool_path": tool_path,
            "outcome_label": LABEL_RIGHT_TOOL_WRONG_ANSWER if wrong and right_tool else None,
            "tool_calls_recorded": bool(context and context.get("data_root") and context.get("thread_id")),
            "rubric_scores": rubric_scores,
        }
        return points, passed, total_checks, [], extra

    passed = sum(1 for c in content if runner.check_outcome(answer or "", c, None)[0]) if completed else 0
    points = (passed / len(content)) * max_points if content and completed else 0.0
    wrong = bool(content) and passed != len(content)
    extra = {"stage1_scored": bool(content), "tool_path": tool_path,
             "outcome_label": LABEL_RIGHT_TOOL_WRONG_ANSWER if wrong and right_tool else None,
             "tool_calls_recorded": bool(context and context.get("data_root") and context.get("thread_id"))}
    return points, passed, len(content), [], extra


def rep_index(rep: dict[str, Any], position: int) -> int:
    val = rep.get("rep", position)
    return val if isinstance(val, int) and not isinstance(val, bool) else position


def find_rep(run: dict[str, Any], task_id: str, index: int) -> dict[str, Any] | None:
    entry = run["tasks"].get(task_id)
    if not entry:
        return None
    for pos, rep in enumerate(entry.get("repetitions", [])):
        if rep_index(rep, pos) == index:
            return rep
    return None


def rep_max_points(rep: dict[str, Any], task: dict[str, Any]) -> float:
    val = rep.get("max_points")
    return float(val) if is_number(val) else float(task.get("max_points", 2.0))


def score_repetition_content(rep: dict[str, Any], task: dict[str, Any]) -> tuple[float | None, bool | None]:
    """Recompute content-only (points, passed) from the saved answer using non-artifact checks."""
    runner = _runner()
    content_checks = [c for c in task.get("checks", []) if c.get("kind") not in ARTIFACT_CHECK_KINDS]
    rubric = task.get("rubric")
    use_rubric = not content_checks and _has_rubric_checks(rubric)
    if not content_checks and not use_rubric:
        if task.get("level") == "L4" and rubric:
            return None, None
        raise ValueError(f"Task {task.get('id', '<unknown>')} has no non-artifact checks for content scoring")
    max_points = float(task.get("max_points", 2.0))
    flow_state = str(rep.get("flow_state") or "")
    answer = rep.get("answer")
    if flow_state not in runner.COMPLETED_FLOW_STATES or not isinstance(answer, str) or not answer.strip():
        return 0.0, False
    if use_rubric:
        assert isinstance(rubric, list)
        total_points, total_passed, total_checks, _ = score_rubric_checks(answer, rubric)
        return total_points, total_passed == total_checks
    outcomes = [runner.check_outcome(answer, check, None)[0] for check in content_checks]
    passed_count = sum(1 for ok in outcomes if ok)
    return (passed_count / len(content_checks)) * max_points, passed_count == len(content_checks)


def rescore_saved_runs(tasks_path: Path | str, results_paths: list[Path | str]) -> dict[str, Any]:
    """Read saved result files and report their scores under the current checker without writing inputs."""
    task_bytes = Path(tasks_path).read_bytes()
    task_data = json.loads(task_bytes.decode("utf-8"))
    if not isinstance(task_data, dict) or not isinstance(task_data.get("tasks"), list):
        raise ValueError("Tasks file must be a JSON object with a tasks list")
    is_standard = validate_task_file(task_data)
    task_sha256 = hashlib.sha256(task_bytes).hexdigest()
    tasks_by_id = {task["id"]: task for task in task_data.get("tasks", []) if isinstance(task, dict) and "id" in task}
    arms: list[dict[str, Any]] = []
    labels: set[str] = set()

    for results_path in results_paths:
        results_file = Path(results_path)
        run = json.loads(results_file.read_text(encoding="utf-8"))
        if not isinstance(run, dict) or not isinstance(run.get("tasks"), dict):
            raise ValueError(f"{results_file} must contain agent_eval results with a tasks object")
        label = run.get("label")
        if not isinstance(label, str) or not label:
            label = results_file.parent.name if results_file.stem == "results" and results_file.parent.name else results_file.stem
        if label in labels:
            raise ValueError(f"Duplicate saved run label {label!r}")
        labels.add(label)

        changed: list[dict[str, Any]] = []
        unscorable: list[str] = []
        unmatched_task_ids: list[str] = []
        total_points = 0.0
        total_max_points = 0.0
        scored_repetitions = 0
        scored_tasks: set[str] = set()
        repetition_count = 0
        for task_id, entry in run["tasks"].items():
            if not isinstance(entry, dict):
                raise ValueError(f"Saved task {task_id} must be an object")
            task = tasks_by_id.get(task_id)
            if task is None:
                unmatched_task_ids.append(task_id)
                continue
            repetitions = entry.get("repetitions", [])
            if not isinstance(repetitions, list):
                raise ValueError(f"Saved task {task_id} repetitions must be a list")
            for position, repetition in enumerate(repetitions):
                if not isinstance(repetition, dict):
                    raise ValueError(f"Saved task {task_id} repetition {position} must be an object")
                repetition_count += 1
                score, passed = score_repetition_content(repetition, task)
                repetition_id = f"{task_id}/rep-{rep_index(repetition, position)}"
                if score is None or passed is None:
                    unscorable.append(repetition_id)
                    continue
                scored_repetitions += 1
                scored_tasks.add(task_id)
                max_points = float(task.get("max_points", 2.0))
                total_points += score
                total_max_points += max_points
                old_points = repetition.get("points")
                old_passed = repetition.get("passed")
                points_changed = is_number(old_points) and not math.isclose(
                    float(old_points), score, rel_tol=0.0, abs_tol=1e-4
                )
                pass_changed = isinstance(old_passed, bool) and old_passed != passed
                if points_changed or pass_changed:
                    changed.append({
                        "id": repetition_id,
                        "previous_points": old_points if is_number(old_points) else None,
                        "rescored_points": score,
                        "previous_passed": old_passed if isinstance(old_passed, bool) else None,
                        "rescored_passed": passed,
                    })

        recorded_sha = run.get("tasks_sha256")
        arms.append({
            "label": label,
            "recorded_tasks_sha256": recorded_sha,
            "task_hash_matches": recorded_sha == task_sha256 if isinstance(recorded_sha, str) else None,
            "reference_access": run.get("reference_access"),
            "access_condition": run.get("access_condition"),
            "network_condition": run.get("network_condition"),
            "web_condition": run.get("web_condition"),
            "task_count": len(scored_tasks),
            "repetition_count": repetition_count,
            "scored_repetitions": scored_repetitions,
            "unscorable_repetitions": unscorable,
            "unmatched_task_ids": sorted(unmatched_task_ids),
            "total_points": round(total_points, 8),
            "total_max_points": round(total_max_points, 8),
            "mean_points": round(total_points / scored_repetitions, 6) if scored_repetitions else None,
            "score_fraction": total_points / total_max_points if total_max_points else None,
            "changed_repetitions": changed,
        })

    return {
        "score_version": SCORE_VERSION,
        "standard": STANDARD_ID if is_standard else None,
        "tasks_sha256": task_sha256,
        "arms": arms,
    }


def content_summary(
    sub: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    label: str,
    content_overrides: dict[tuple[str, int], float] | None = None,
) -> dict[str, Any]:
    """Content-only summary stats with the same k and per-task SE as run_summary.

    `content_overrides` maps (task_id, rep index) to reviewer content points that replace the recomputed ones.
    """
    entries: dict[str, Any] = {}
    for tid, entry in sub.items():
        task_meta = tasks_by_id[tid]
        reps = entry.get("repetitions", [])
        if not reps:
            raise ValueError(f"Task {tid} in {label} has no repetitions")
        pts_list: list[float] = []
        flags: list[dict[str, Any]] = []
        for idx, rep in enumerate(reps):
            pts, ok = score_repetition_content(rep, task_meta)
            forced = (content_overrides or {}).get((tid, rep_index(rep, idx)))
            if forced is not None:
                pts = forced
                ok = forced >= float(task_meta.get("max_points", 2.0)) - _EPS
            if pts is None:
                return {key: None for key in ("content_mean_points", "content_mean_points_se",
                        "content_mean_pass_at_1", "content_pass_at_1_se", "content_mean_pass_at_k",
                        "content_pass_at_k_se")}
            pts_list.append(pts)
            flags.append({"passed": ok})
        entries[tid] = {"mean_score": round(sum(pts_list) / len(pts_list), 4), "repetitions": flags}
    cs = _runner().run_summary(entries)
    return {
        "content_mean_points": cs["mean_points"],
        "content_mean_points_se": cs["mean_points_se"],
        "content_mean_pass_at_1": cs["mean_pass_at_1"],
        "content_pass_at_1_se": cs["pass_at_1_se"],
        "content_mean_pass_at_k": cs["mean_pass_at_k"],
        "content_pass_at_k_se": cs["pass_at_k_se"],
    }


# --- Two-stage grading ----------------------------------------------------------------------------------------

def export_review(
    out_dir: Path | str,
    runs: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    common_ids: list[str],
    *,
    label_field: str = "run",
    seed: int = 418,
) -> None:
    """Write the shuffled, label-free answers for blind review plus the key that maps ids back."""
    if vault_guard.touches_vault(out_dir, vault_guard.vault_root()):
        raise PermissionError(vault_guard.REFUSED_MESSAGE)
    items: list[tuple[str, str, int, dict[str, Any]]] = []
    for name, run in runs.items():
        for tid in common_ids:
            for pos, rep in enumerate(run["tasks"][tid].get("repetitions", [])):
                items.append((name, tid, rep_index(rep, pos), rep))
    random.Random(seed).shuffle(items)
    key: dict[str, Any] = {}
    lines: list[str] = []
    for n, (name, tid, idx, rep) in enumerate(items):
        rid = f"r{n:04d}"
        task = tasks_by_id[tid]
        key[rid] = {label_field: name, "task_id": tid, "rep": idx}
        row: dict[str, Any] = {
            "review_id": rid,
            "task_id": tid,
            "prompt": task.get("prompt"),
            "answer": rep.get("answer"),
            "deterministic_points": rep.get("points") if score_repetition_content(rep, task)[0] is not None else None,
            "deterministic_content_points": score_repetition_content(rep, task)[0],
            "max_points": rep_max_points(rep, task),
            "check_notes": rep.get("check_notes", []),
        }
        for field in ("rubric", "traps", "reference"):
            if field in task:
                row[field] = task[field]
        lines.append(json.dumps(row, ensure_ascii=False))
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    (base / "answers.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (base / "key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def import_grades(
    review_dir: Path | str,
    runs: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    *,
    label_field: str = "run",
) -> tuple[dict[str, Any], int]:
    """Turn blind grades into the overrides structure; grades equal to the deterministic ones are confirmations.

    A grade with `invented` is always an override; its points are the would-be score.
    """
    base = Path(review_dir)
    key = json.loads((base / "key.json").read_text(encoding="utf-8"))
    meta = json.loads((base / "grades_meta.json").read_text(encoding="utf-8"))
    overrides: list[dict[str, Any]] = []
    confirmed = 0
    seen: set[str] = set()
    for line in (base / "grades.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        grade = json.loads(line)
        rid = grade.get("review_id")
        if rid not in key:
            raise ValueError(f"Grade has unknown review_id {rid!r}")
        if rid in seen:
            raise ValueError(f"Duplicate grade for review_id {rid!r}")
        seen.add(rid)
        ref = key[rid]
        rep = find_rep(runs[ref[label_field]], ref["task_id"], ref["rep"])
        if rep is None:
            raise ValueError(f"Review key {rid!r} points at a missing repetition")
        det_pts = float(rep.get("points", 0.0))
        det_content = score_repetition_content(rep, tasks_by_id[ref["task_id"]])[0]
        invented = grade.get("invented")
        if (
            invented is None
            and det_content is not None
            and is_number(grade.get("points"))
            and is_number(grade.get("content_points"))
            and abs(float(grade["points"]) - det_pts) <= _EPS
            and abs(float(grade["content_points"]) - det_content) <= _EPS
        ):
            confirmed += 1
            continue
        override = {**ref, "points": grade.get("points"), "content_points": grade.get("content_points"),
                    "reason": grade.get("reason")}
        if invented is not None:
            override["invented"] = invented
        overrides.append(override)
    missing = set(key) - seen
    if missing:
        raise ValueError(f"Missing grades for {len(missing)} review IDs")
    raw: dict[str, Any] = {
        "grader": meta.get("grader"),
        "guideline_version": meta.get("guideline_version"),
        "blind": meta.get("blind", True),
        "overrides": overrides,
    }
    if meta.get("grader_model") is not None:
        raw["grader_model"] = meta["grader_model"]
    return raw, confirmed


def validate_overrides(
    raw: dict[str, Any],
    runs: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    common_ids: list[str],
    *,
    label_field: str = "run",
) -> dict[str, Any]:
    """Validate a reviewer structure and attach the deterministic grades to each override.

    An override with `invented` scores 0; its `points`/`content_points` (default: the deterministic ones) are kept as
    the would-be score.
    """
    if not isinstance(raw, dict):
        raise ValueError("Overrides must be a JSON object")
    grader = raw.get("grader")
    version = raw.get("guideline_version")
    if not isinstance(grader, str) or not grader.strip():
        raise ValueError("Overrides need a non-empty grader")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Overrides need a non-empty guideline_version")
    if not isinstance(raw.get("blind"), bool):
        raise ValueError("Overrides need a boolean blind flag")
    grader_model = raw.get("grader_model")
    if grader_model is not None and not _nonempty(grader_model):
        raise ValueError("grader_model must be a non-empty string when given")
    items = raw.get("overrides")
    if not isinstance(items, list):
        raise ValueError("Overrides need an overrides list")

    seen: set[tuple[str, str, int]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each override must be an object")
        name, tid, rep_idx = item.get(label_field), item.get("task_id"), item.get("rep")
        if name not in runs:
            raise ValueError(f"Override has unknown {label_field} {name!r}")
        if tid not in common_ids:
            raise ValueError(f"Override has unknown task id {tid!r}")
        if not isinstance(rep_idx, int) or isinstance(rep_idx, bool):
            raise ValueError(f"Override for {name}/{tid} needs an integer rep")
        rep = find_rep(runs[name], tid, rep_idx)
        if rep is None:
            raise ValueError(f"Override rep {rep_idx} does not exist for {name}/{tid}")
        key = (name, tid, rep_idx)
        if key in seen:
            raise ValueError(f"Duplicate override for {name}/{tid}/rep {rep_idx}")
        seen.add(key)
        max_points = rep_max_points(rep, tasks_by_id[tid])
        det_pts = float(rep.get("points", 0.0))
        det_content = score_repetition_content(rep, tasks_by_id[tid])[0]
        invented = item.get("invented")
        if invented is not None and not _nonempty(invented):
            raise ValueError(f"Override for {name}/{tid}/rep {rep_idx}: invented must say what was invented")
        values: dict[str, float] = {}
        for field, default in (("points", det_pts), ("content_points", det_content)):
            val = item.get(field)
            if invented is not None and val is None:
                val = default
            if not is_number(val) or not -_EPS <= float(val) <= max_points + _EPS:
                raise ValueError(
                    f"Override {field} for {name}/{tid}/rep {rep_idx} must be a number within 0..{max_points}"
                )
            values[field] = float(val)
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Override for {name}/{tid}/rep {rep_idx} needs a non-empty reason")
        entry: dict[str, Any] = {
            label_field: name,
            "task_id": tid,
            "rep": rep_idx,
            "points": values["points"],
            "content_points": values["content_points"],
            "reason": reason.strip(),
            "max_points": max_points,
            "deterministic_points": det_pts if det_content is not None else None,
            "deterministic_content_points": det_content,
        }
        if invented is not None:
            entry.update({"invented": invented.strip(), "would_be_points": values["points"],
                          "would_be_content_points": values["content_points"],
                          "points": 0.0, "content_points": 0.0})
        out.append(entry)
    result: dict[str, Any] = {"grader": grader, "guideline_version": version, "blind": raw["blind"],
                              "overrides": out}
    if grader_model is not None:
        result["grader_model"] = grader_model.strip()
    return result


def reviewed_run_summary(
    label: str,
    run: dict[str, Any],
    common_ids: list[str],
    tasks_by_id: dict[str, dict[str, Any]],
    overrides: list[dict[str, Any]],
    *,
    label_field: str = "run",
) -> dict[str, Any]:
    """Final and content scores with reviewer grades replacing the overridden repetitions."""
    mine = {(o["task_id"], o["rep"]): o for o in overrides if o[label_field] == label}
    sub: dict[str, Any] = {}
    for tid in common_ids:
        entry = run["tasks"][tid]
        if not any(key[0] == tid for key in mine):
            sub[tid] = entry
            continue
        reps = []
        for pos, rep in enumerate(entry["repetitions"]):
            ov = mine.get((tid, rep_index(rep, pos)))
            if ov is None:
                reps.append(rep)
            else:
                reps.append({**rep, "points": ov["points"], "passed": ov["points"] >= ov["max_points"] - _EPS})
        pts = [float(r["points"]) for r in reps]
        sub[tid] = {**entry, "mean_score": round(sum(pts) / len(pts), 4), "repetitions": reps}
    summary = _runner().run_summary(sub)
    if any(
        score_repetition_content(rep, tasks_by_id[tid])[0] is None
        and (tid, rep_index(rep, pos)) not in mine
        for tid in common_ids for pos, rep in enumerate(run["tasks"][tid]["repetitions"])
    ):
        for key in ("mean_points", "mean_points_se", "mean_pass_at_1", "pass_at_1_se",
                    "mean_pass_at_k", "pass_at_k_se"):
            summary[key] = None
    content = content_summary(
        {tid: run["tasks"][tid] for tid in common_ids},
        tasks_by_id,
        label,
        {key: o["content_points"] for key, o in mine.items()},
    )
    return {**summary, **content, "overrides": len(mine)}


# --- Per-cell report ------------------------------------------------------------------------------------------

def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _rep_record(rep: dict[str, Any], task: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    max_points = rep_max_points(rep, task)
    det = score_repetition_content(rep, task)[0]
    rev = override["content_points"] if override else det
    steps = (rep.get("step_metrics") or {}).get("steps")
    in_tok, out_tok = rep.get("input_tokens"), rep.get("output_tokens")
    recorded = rep.get("tool_calls_recorded", True)
    return {
        "det": det / max_points if det is not None and max_points else None,
        "rev": rev / max_points if rev is not None and max_points else None,
        "overridden": override is not None,
        "invented": bool(override and override.get("invented")),
        "wall": float(rep["wall_time_s"]) if is_number(rep.get("wall_time_s")) else None,
        "in_tokens": float(in_tok) if is_number(in_tok) else None,
        "out_tokens": float(out_tok) if is_number(out_tok) else None,
        "tool_calls": float(rep["tool_calls"]) if recorded and is_number(rep.get("tool_calls")) else None,
        "steps": float(len(steps)) if isinstance(steps, list) and steps else None,
    }


def _aggregate(cases: set[str], records: list[dict[str, Any]], reviewed: bool) -> dict[str, Any]:
    def mean_of(key: str) -> float | None:
        return _mean([r[key] for r in records if r[key] is not None])

    return {
        "cases": len(cases),
        "repetitions": len(records),
        "det_score": mean_of("det") if all(r["det"] is not None for r in records) else None,
        "rev_score": mean_of("rev") if reviewed and all(r["rev"] is not None for r in records) else None,
        "overrides": sum(1 for r in records if r["overridden"]),
        "inventions": sum(1 for r in records if r["invented"]),
        "wall_time_s": mean_of("wall"),
        "input_tokens": mean_of("in_tokens"),
        "output_tokens": mean_of("out_tokens"),
        "tool_calls": mean_of("tool_calls"),
        "steps": mean_of("steps"),
    }


def run_cell_rows(
    label: str,
    run: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rows per domain x capability cell and per level for one run; each case counts in every capability it lists."""
    mine = {(o["task_id"], o["rep"]): o for o in (review or {}).get("overrides", []) if o["run"] == label}
    cells: dict[tuple[str, str], tuple[set[str], list[dict[str, Any]]]] = {}
    levels: dict[str, tuple[set[str], list[dict[str, Any]]]] = {}
    inventions: list[dict[str, Any]] = []
    for tid, entry in run["tasks"].items():
        task = tasks_by_id.get(tid)
        if task is None or "domain" not in task:
            continue
        records = []
        for pos, rep in enumerate(entry.get("repetitions", [])):
            idx = rep_index(rep, pos)
            ov = mine.get((tid, idx))
            records.append(_rep_record(rep, task, ov))
            if ov and ov.get("invented"):
                inventions.append({"task_id": tid, "rep": idx, "invented": ov["invented"],
                                   "would_be_points": ov["would_be_points"], "max_points": ov["max_points"]})
        groups = [cells.setdefault((task["domain"], cap), (set(), [])) for cap in task["capabilities"]]
        groups.append(levels.setdefault(task["level"], (set(), [])))
        for cases, recs in groups:
            cases.add(tid)
            recs.extend(records)
    reviewed = review is not None
    order_c = {c: i for i, c in enumerate(CAPABILITIES)}
    order_d = {d: i for i, d in enumerate(DOMAINS)}
    return {
        "label": label,
        "cells": [{"domain": d, "capability": c, **_aggregate(*cells[(d, c)], reviewed)}
                  for d, c in sorted(cells, key=lambda k: (order_d[k[0]], order_c[k[1]]))],
        "levels": [{"level": lv, **_aggregate(*levels[lv], reviewed)} for lv in sorted(levels)],
        "inventions": sorted(inventions, key=lambda i: (i["task_id"], i["rep"])),
    }


def _load_run(arg: dict[str, Any] | str | Path) -> dict[str, Any]:
    if isinstance(arg, (str, Path)):
        if vault_guard.touches_vault(arg, vault_guard.vault_root()):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
        data = _runner().load_run_results(arg)
    else:
        data = arg
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict) or not data["tasks"]:
        raise ValueError("A run must contain a nonempty tasks mapping")
    if data.get("complete", True) is not True:
        raise ValueError(f"The run {data.get('label')!r} is incomplete; finish it with run --resume")
    if not _nonempty(data.get("label")):
        raise ValueError("A run needs a label")
    return data


def build_report(
    run_args: list[dict[str, Any] | str | Path],
    tasks_path: Path | str,
    *,
    overrides: dict[str, Any] | None = None,
    review_dir: Path | str | None = None,
    export_review_dir: Path | str | None = None,
    allow_task_drift: bool = False,
) -> dict[str, Any]:
    """Per-cell comparison of one or more runs of a bench-standard-v1 task file, optionally with reviewer grades."""
    vault = vault_guard.vault_root()
    for p in (tasks_path, review_dir):
        if p is not None and vault_guard.touches_vault(p, vault):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
    if overrides is not None and review_dir is not None:
        raise ValueError("Give either overrides or a review directory, not both")
    runs: dict[str, dict[str, Any]] = {}
    for arg in run_args:
        run = _load_run(arg)
        if run["label"] in runs:
            raise ValueError(f"Duplicate run label {run['label']!r}")
        runs[run["label"]] = run
    if not runs:
        raise ValueError("Give at least one run")

    tasks_bytes = Path(tasks_path).read_bytes()
    task_data = json.loads(tasks_bytes.decode("utf-8"))
    if not validate_task_file(task_data):
        raise ValueError(f"Tasks file does not declare {STANDARD_ID!r}")
    sha = hashlib.sha256(tasks_bytes).hexdigest()
    drift = [name for name, run in runs.items() if run.get("tasks_sha256") not in (None, sha)]
    id_sets = [set(run["tasks"]) for run in runs.values()]
    if (drift or any(s != id_sets[0] for s in id_sets)) and not allow_task_drift:
        raise ValueError("Runs are not comparable with this task file (--allow-task-drift overrides)")
    tasks_by_id = {str(t["id"]): t for t in task_data["tasks"]}
    common_ids = sorted(set.intersection(*id_sets) & set(tasks_by_id))
    if not common_ids:
        raise ValueError("Runs share no task ids with the task file")

    if export_review_dir is not None:
        export_review(export_review_dir, runs, tasks_by_id, common_ids)
    confirmed = 0
    if review_dir is not None:
        overrides, confirmed = import_grades(review_dir, runs, tasks_by_id)
    review = validate_overrides(overrides, runs, tasks_by_id, common_ids) if overrides is not None else None
    if review is not None:
        review["confirmed"] = confirmed
    return {
        "set_id": task_data.get("set_id", "unknown"),
        "standard": STANDARD_ID,
        "tasks_count": len(common_ids),
        "review": review,
        "runs": [
            run_cell_rows(name, {**run, "tasks": {t: run["tasks"][t] for t in common_ids}}, tasks_by_id, review)
            for name, run in runs.items()
        ],
    }


def _fmt(val: float | None, digits: int = 2) -> str:
    return "n/d" if val is None else f"{val:.{digits}f}"


def _fmt_tokens(row: dict[str, Any]) -> str:
    if row["input_tokens"] is None and row["output_tokens"] is None:
        return "n/d"
    return f"{_fmt(row['input_tokens'], 0)} / {_fmt(row['output_tokens'], 0)}"


def _table(first: list[str], rows: list[dict[str, Any]], key: Any) -> list[str]:
    head = [*first, "Casi", "Punteggio deterministico", "Punteggio rivisto", "Correzioni", "Invenzioni",
            "Tempo medio (s)", "Token medi (in / out)", "Chiamate tool", "Passi"]
    lines = ["| " + " | ".join(head) + " |", "| " + " | ".join(["---"] * len(first) + ["---:"] * 9) + " |"]
    for row in rows:
        cells = [*key(row), str(row["cases"]), _fmt(row["det_score"], 3), _fmt(row["rev_score"], 3),
                 str(row["overrides"]) if row["rev_score"] is not None else "n/d",
                 str(row["inventions"]) if row["rev_score"] is not None else "n/d",
                 _fmt(row["wall_time_s"], 1), _fmt_tokens(row), _fmt(row["tool_calls"], 1), _fmt(row["steps"], 1)]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def render_report(report: dict[str, Any]) -> str:
    """Render the per-cell report in Italian Markdown; scores are shares of max points, metrics sit beside them."""
    review = report.get("review")
    lines = [
        "# Benchmark: risultati per dominio e capacità",
        "",
        f"- **Set di task**: `{report['set_id']}` ({report['tasks_count']} casi, standard `{report['standard']}`)",
        ("- **Punteggio**: quota dei punti massimi sul solo contenuto della risposta; tempo, token, chiamate tool e "
         "passi sono affiancati e non entrano nel punteggio. `n/d` = non disponibile, mai stimato."),
    ]
    if review:
        model = f", modello {review['grader_model']}" if review.get("grader_model") else ""
        lines.append(
            f"- **Revisione**: valutatore {review['grader']}{model}, linee guida {review['guideline_version']}, "
            f"cieca: {'sì' if review['blind'] else 'no'}, confermati: {review.get('confirmed', 0)}"
        )
    lines.append("")
    for run in report["runs"]:
        lines += [f"## Run `{run['label']}`", "", "### Per dominio e capacità", ""]
        lines += _table(["Dominio", "Capacità"], run["cells"], lambda r: [f"`{r['domain']}`", f"`{r['capability']}`"])
        lines += ["", "### Per livello", ""]
        lines += _table(["Livello"], run["levels"], lambda r: [r["level"]])
        if run["inventions"]:
            lines += ["", "### Invenzioni", ""]
            for inv in run["inventions"]:
                lines.append(
                    f"- `{inv['task_id']}` rep {inv['rep']}: sarebbe {100 * inv['would_be_points'] / inv['max_points'] if inv['max_points'] else 0.0:.1f}%, "
                    f"azzerato per invenzione: {inv['invented']}"
                )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def report_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agent_eval report",
        description="Italian per-cell report (domain x capability, level) for runs of a bench-standard-v1 task file.",
    )
    parser.add_argument("--tasks", required=True, help="bench-standard-v1 task file the runs were made with")
    parser.add_argument("--run", dest="runs", action="append", required=True,
                        help="Run directory or results JSON (repeat for several runs)")
    parser.add_argument("--overrides", help="Reviewer grades JSON")
    parser.add_argument("--overrides-from-review", help="Blind review directory with key.json and grades.jsonl")
    parser.add_argument("--export-review", help="Write the blind review export (answers.jsonl, key.json) here")
    parser.add_argument("--allow-task-drift", action="store_true")
    parser.add_argument("--out", help="Write the Markdown report here instead of stdout")
    args = parser.parse_args(argv)
    vault = vault_guard.vault_root()
    paths = [args.tasks, *args.runs, args.overrides, args.overrides_from_review, args.export_review, args.out]
    if any(p and vault_guard.touches_vault(p, vault) for p in paths):
        print(vault_guard.REFUSED_MESSAGE, file=sys.stderr)
        return vault_guard.REFUSED_EXIT
    try:
        overrides = json.loads(Path(args.overrides).read_text(encoding="utf-8")) if args.overrides else None
        report = build_report(
            args.runs, args.tasks, overrides=overrides, review_dir=args.overrides_from_review,
            export_review_dir=args.export_review, allow_task_drift=args.allow_task_drift,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error generating report: {exc}", file=sys.stderr)
        return 1
    md = render_report(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(md, encoding="utf-8")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(report_main())
