#!/usr/bin/env python3
"""Deterministic 6-class failure classifier and 4-arm Italian report for Spec 418.

Reuses `scripts/benchmarks/agent_eval/runner.py` and `explorer.py` helpers.
Stdlib only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts import vault_guard
from scripts.benchmarks.agent_eval.explorer import extract_thread_tool_trace
from scripts.benchmarks.agent_eval.runner import (
    ARTIFACT_CHECK_KINDS,
    COMPLETED_FLOW_STATES,
    _bare_tool_name,
    check_outcome,
    load_run_results,
    rep_passed,
    run_summary,
)

FAILURE_CLASSES: tuple[str, ...] = (
    "wrong_or_missing_tool",
    "wrong_arguments",
    "numbers_not_from_tool",
    "invented_data",
    "no_final_answer",
    "too_slow",
)

AREA_ORDER: tuple[str, ...] = (
    "versions_tradeoffs",
    "process_site_physics",
    "sensitivity_runtime",
    "risk_regulations_heuristics",
    "economics_change_impact",
)

AREA_LABELS_IT: dict[str, str] = {
    "versions_tradeoffs": "Versioni e trade-off",
    "process_site_physics": "Fisica di processo e sito",
    "sensitivity_runtime": "Sensibilità e tempi di calcolo",
    "risk_regulations_heuristics": "Rischi, normative ed euristiche",
    "economics_change_impact": "Economia e impatto modifiche",
}

FAILURE_LABELS_IT: dict[str, str] = {
    "wrong_or_missing_tool": "Strumento mancante o errato",
    "wrong_arguments": "Argomenti errati",
    "numbers_not_from_tool": "Numeri non provenienti dallo strumento",
    "invented_data": "Dati inventati (mancata astensione)",
    "no_final_answer": "Nessuna risposta finale",
    "too_slow": "Troppo lento (timeout)",
}

_ARGUMENT_ERROR_CODES = frozenset(
    {
        "invalid_arguments",
        "unknown_view",
        "cross_workspace_denied",
        "not_found",
        "node_not_found",
        "run_not_succeeded",
    }
)

_NEXT_STEP_IT: dict[str, str] = {
    "wrong_or_missing_tool": (
        "Verificare lo scoping delle viste e gli esempi nel prompt di sistema per guidare la scelta della vista corretta."
    ),
    "wrong_arguments": (
        "Aggiungere esempi compatti di parametri obbligatori (es. `node_ref`, `version_id`, `draft_id`, `job_id`) nello schema/prompt."
    ),
    "numbers_not_from_tool": (
        "Rafforzare l'istruzione di citare esattamente i valori numerici restituiti dal tool senza ricalcoli approssimati."
    ),
    "invented_data": (
        "Rafforzare la regola di astensione onesta quando il tool segnala `insufficient_data` o `not_found`."
    ),
    "no_final_answer": (
        "Controllare il budget di turni e il parsing della risposta finale dopo la chiamata al tool."
    ),
    "too_slow": (
        "Ridurre il numero di step o alleggerire il contesto iniziale per evitare il timeout."
    ),
}


def _short_snippet(text: str | None, max_len: int = 120) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return "(nessun testo)"
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3].rstrip() + "..."


def classify_repetition_failure(
    rep: dict[str, Any],
    *,
    task: dict[str, Any] | None = None,
    trace: list[dict[str, Any]] | None = None,
) -> str | None:
    """Deterministically classify a non-passing repetition into one of 6 failure classes.

    Returns None when the repetition passed.
    """
    if rep_passed(rep):
        return None

    flow_state = str(rep.get("flow_state") or "")
    terminal_reason = str(rep.get("terminal_reason") or "")
    answer = str(rep.get("answer") or "")

    # 1. Timeout
    if flow_state == "timed_out" or terminal_reason == "timeout":
        return "too_slow"

    # 2. Non-completed or empty final answer
    if flow_state not in COMPLETED_FLOW_STATES or not answer.strip():
        return "no_final_answer"

    resolved_trace = trace if trace is not None else (rep.get("trace") if isinstance(rep.get("trace"), list) else [])
    check_notes = [str(n) for n in rep.get("check_notes", []) if n]
    expected_tool = _bare_tool_name(task["expected_tool"]) if task and task.get("expected_tool") else None
    expected_views = (
        [str(v) for v in task.get("expected_views", []) if v]
        if task and isinstance(task.get("expected_views"), list)
        else []
    )
    if expected_views and not expected_tool:
        expected_tool = "jarvis_knowledge_read"

    # 3. Missing or wrong tool / view
    if not resolved_trace and int(rep.get("tool_calls") or 0) == 0:
        return "wrong_or_missing_tool"
    if any(note.startswith("tool_called:") for note in check_notes):
        return "wrong_or_missing_tool"

    if resolved_trace:
        bare_names = [_bare_tool_name(item.get("tool_name", "")) for item in resolved_trace]
        if expected_tool and expected_tool not in bare_names:
            return "wrong_or_missing_tool"
        if expected_views:
            used_views = {
                str((item.get("arguments") or {}).get("view") or "")
                for item in resolved_trace
                if _bare_tool_name(item.get("tool_name", "")) == "jarvis_knowledge_read"
            }
            if used_views and not (used_views & set(expected_views)):
                return "wrong_or_missing_tool"

    # 4. Wrong arguments (tool/view was right, but argument or lookup error occurred)
    is_missing_data_task = bool(
        task and (task.get("missing_data") is True or "missing_data" in (task.get("tags") or []))
    )
    if resolved_trace:
        has_arg_error = False
        for item in resolved_trace:
            err_code = str(item.get("error_code") or "")
            status = str(item.get("status") or "").lower()
            if is_missing_data_task and err_code in {"not_found", "insufficient_data"}:
                continue
            if err_code in _ARGUMENT_ERROR_CODES or status in {"error", "failed"}:
                has_arg_error = True
                break
        if has_arg_error:
            return "wrong_arguments"

    # 5. Invented data (missing-data abstention task failed, or tool returned no data)
    if is_missing_data_task:
        return "invented_data"
    if resolved_trace:
        all_empty_or_err = all(
            str(item.get("error_code") or "") in {"not_found", "insufficient_data"}
            or "insufficient_data" in str(item.get("result_digest") or "")
            for item in resolved_trace
        )
        if all_empty_or_err:
            return "invented_data"

    # 6. Numbers/facts not from tool output
    return "numbers_not_from_tool"


def _load_arm(arg: dict[str, Any] | str | Path, name: str) -> dict[str, Any]:
    vault = vault_guard.vault_root()
    if isinstance(arg, (str, Path)):
        if vault_guard.touches_vault(arg, vault):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
        data = load_run_results(arg)
    else:
        data = arg
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict) or not data["tasks"]:
        raise ValueError(f"{name} must contain a nonempty tasks mapping")
    if data.get("complete", True) is not True:
        raise ValueError(f"The {name} run is incomplete; finish it with run --resume")
    return data


def _is_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _mean_wall_time(task_entries: list[dict[str, Any]]) -> float:
    walls: list[float] = []
    for entry in task_entries:
        for rep in entry.get("repetitions", []):
            val = rep.get("wall_time_s")
            if _is_number(val):
                walls.append(float(val))
    return round(sum(walls) / len(walls), 3) if walls else 0.0


def _mean_token_metrics(task_entries: list[dict[str, Any]]) -> dict[str, float | None]:
    """Compute mean input, output, and total tokens per task where available."""
    task_ins: list[float] = []
    task_outs: list[float] = []
    task_totals: list[float] = []
    for entry in task_entries:
        reps = entry.get("repetitions", [])
        rep_ins = [float(r["input_tokens"]) for r in reps if _is_number(r.get("input_tokens"))]
        rep_outs = [float(r["output_tokens"]) for r in reps if _is_number(r.get("output_tokens"))]
        rep_tots = [
            float(r["input_tokens"]) + float(r["output_tokens"])
            for r in reps
            if _is_number(r.get("input_tokens")) and _is_number(r.get("output_tokens"))
        ]
        if rep_ins:
            task_ins.append(sum(rep_ins) / len(rep_ins))
        elif _is_number(entry.get("mean_input_tokens")):
            task_ins.append(float(entry["mean_input_tokens"]))

        if rep_outs:
            task_outs.append(sum(rep_outs) / len(rep_outs))
        elif _is_number(entry.get("mean_output_tokens")):
            task_outs.append(float(entry["mean_output_tokens"]))

        if rep_tots:
            task_totals.append(sum(rep_tots) / len(rep_tots))
        elif _is_number(entry.get("mean_input_tokens")) and _is_number(entry.get("mean_output_tokens")):
            task_totals.append(float(entry["mean_input_tokens"]) + float(entry["mean_output_tokens"]))

    return {
        "mean_input_tokens": round(sum(task_ins) / len(task_ins), 2) if task_ins else None,
        "mean_output_tokens": round(sum(task_outs) / len(task_outs), 2) if task_outs else None,
        "mean_total_tokens": round(sum(task_totals) / len(task_totals), 2) if task_totals else None,
    }


def _rep_index(rep: dict[str, Any], position: int) -> int:
    val = rep.get("rep", position)
    return val if isinstance(val, int) and not isinstance(val, bool) else position


def _score_repetition_content(rep: dict[str, Any], task: dict[str, Any]) -> tuple[float, bool]:
    """Recompute content-only (points, passed) from saved answer using non-artifact checks."""
    content_checks = [c for c in task.get("checks", []) if c.get("kind") not in ARTIFACT_CHECK_KINDS]
    if not content_checks:
        raise ValueError(f"Task {task.get('id', '<unknown>')} has no non-artifact checks for content scoring")
    max_points = float(task.get("max_points", 2.0))
    flow_state = str(rep.get("flow_state") or "")
    answer = rep.get("answer")
    if flow_state not in COMPLETED_FLOW_STATES or not isinstance(answer, str) or not answer.strip():
        return 0.0, False
    outcomes = [check_outcome(answer, check, None)[0] for check in content_checks]
    passed_count = sum(1 for ok in outcomes if ok)
    points = (passed_count / len(content_checks)) * max_points
    return points, (passed_count == len(content_checks))


def _content_summary(
    sub: dict[str, Any],
    tasks_by_id: dict[str, dict[str, Any]],
    arm_name: str,
    content_overrides: dict[tuple[str, int], float] | None = None,
) -> dict[str, Any]:
    """Compute content-only summary stats with the same k and per-task SE as run_summary.

    `content_overrides` maps (task_id, rep index) to coordinator content points that replace the recomputed ones.
    """
    content_entries: dict[str, Any] = {}
    for tid, entry in sub.items():
        task_meta = tasks_by_id[tid]
        reps = entry.get("repetitions", [])
        if not reps:
            raise ValueError(f"Task {tid} in {arm_name} has no repetitions")
        pts_list: list[float] = []
        rep_flags: list[dict[str, Any]] = []
        for idx, rep in enumerate(reps):
            pts, ok = _score_repetition_content(rep, task_meta)
            forced = (content_overrides or {}).get((tid, _rep_index(rep, idx)))
            if forced is not None:
                pts = forced
                ok = forced >= float(task_meta.get("max_points", 2.0)) - 1e-9
            pts_list.append(pts)
            rep_flags.append({"passed": ok})
        content_entries[tid] = {
            "mean_score": round(sum(pts_list) / len(pts_list), 4),
            "repetitions": rep_flags,
        }
    cs = run_summary(content_entries)
    return {
        "content_mean_points": cs["mean_points"],
        "content_mean_points_se": cs["mean_points_se"],
        "content_mean_pass_at_1": cs["mean_pass_at_1"],
        "content_pass_at_1_se": cs["pass_at_1_se"],
        "content_mean_pass_at_k": cs["mean_pass_at_k"],
        "content_pass_at_k_se": cs["pass_at_k_se"],
    }


def _load_and_validate_tasks(
    tasks_path: Path | str | None,
    arms: list[tuple[str, dict[str, Any]]],
    common_ids: list[str],
    *,
    allow_task_drift: bool,
) -> dict[str, dict[str, Any]]:
    """Load task definitions and reject missing or incompatible metadata for content scoring."""
    if tasks_path is None:
        raise ValueError("tasks_path is required when content scoring is requested")
    path = Path(tasks_path)
    if not path.is_file():
        raise ValueError(f"Tasks file does not exist: {path}")
    tasks_bytes = path.read_bytes()
    file_sha256 = hashlib.sha256(tasks_bytes).hexdigest()
    try:
        raw_tasks = json.loads(tasks_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid tasks JSON in {path}: {exc}") from exc

    if not isinstance(raw_tasks, dict) or not isinstance(raw_tasks.get("tasks"), list) or not raw_tasks["tasks"]:
        raise ValueError(f"Tasks file {path} must contain a nonempty tasks list")

    file_set_id = raw_tasks.get("set_id")
    if not isinstance(file_set_id, str) or not file_set_id.strip():
        raise ValueError(f"Tasks file {path} is missing set_id")

    run_set_ids = {run.get("set_id") for _, run in arms if run.get("set_id")}
    if run_set_ids and file_set_id not in run_set_ids:
        raise ValueError(f"Tasks file set_id {file_set_id!r} is incompatible with runs {sorted(run_set_ids)}")
    if not allow_task_drift:
        run_shas = {str(run.get("tasks_sha256")) for _, run in arms if run.get("tasks_sha256")}
        if run_shas and run_shas != {file_sha256}:
            raise ValueError(f"Tasks file SHA-256 {file_sha256} does not match runs {sorted(run_shas)}")

    tasks_by_id: dict[str, dict[str, Any]] = {}
    for t in raw_tasks["tasks"]:
        if isinstance(t, dict) and t.get("id"):
            tasks_by_id[str(t["id"])] = t

    missing = [tid for tid in common_ids if tid not in tasks_by_id]
    if missing:
        raise ValueError(f"Missing task definitions in {path}: {', '.join(missing)}")

    for tid in common_ids:
        checks = tasks_by_id[tid].get("checks")
        if not isinstance(checks, list) or not checks:
            raise ValueError(f"Task {tid} in {path} is missing checks metadata")
        content_checks = [c for c in checks if isinstance(c, dict) and c.get("kind") not in ARTIFACT_CHECK_KINDS]
        if not content_checks:
            raise ValueError(f"Task {tid} in {path} has no non-artifact checks for content scoring")

    return tasks_by_id


_ARM_LABELS_IT: dict[str, str] = {
    "arm_a": "Haiku solo",
    "arm_b": "Haiku in Jarvis",
    "arm_c_q2kxl": "Inkling Q2_K_XL (Jarvis)",
    "arm_c_sq10": "Inkling SQ-10 (Jarvis)",
}


def _build_content_comparison(
    overall: dict[str, Any],
    left_arm: str,
    right_arm: str,
) -> dict[str, Any]:
    """Compare two arms on content-only mean points using combined standard error."""
    left = overall[left_arm]
    right = overall[right_arm]
    left_mean = float(left["content_mean_points"])
    left_se = float(left["content_mean_points_se"])
    right_mean = float(right["content_mean_points"])
    right_se = float(right["content_mean_points_se"])
    diff = left_mean - right_mean
    abs_diff = abs(diff)
    combined_se = math.sqrt(left_se**2 + right_se**2)
    exceeds = abs_diff > combined_se + 1e-9

    left_label = _ARM_LABELS_IT[left_arm]
    right_label = _ARM_LABELS_IT[right_arm]

    if abs_diff <= 1e-9:
        winner: str | None = None
        summary_it = (
            f"Sul solo contenuto, {left_label} e {right_label} hanno lo stesso punteggio medio "
            f"({left_mean:.3f} vs {right_mean:.3f}, differenza 0.000 ± {combined_se:.3f}): nessuna differenza."
        )
    elif exceeds:
        if diff > 0:
            winner = left_arm
            w_label, w_mean, l_label, l_mean = left_label, left_mean, right_label, right_mean
        else:
            winner = right_arm
            w_label, w_mean, l_label, l_mean = right_label, right_mean, left_label, left_mean
        summary_it = (
            f"Sul solo contenuto, {w_label} supera {l_label} ({w_mean:.3f} vs {l_mean:.3f}, "
            f"differenza {abs_diff:.3f} > SE combinato {combined_se:.3f}): "
            f"il vantaggio supera l'errore standard combinato."
        )
    else:
        winner = None
        if diff > 0:
            h_label, h_mean, l_label, l_mean = left_label, left_mean, right_label, right_mean
        else:
            h_label, h_mean, l_label, l_mean = right_label, right_mean, left_label, left_mean
        summary_it = (
            f"Sul solo contenuto, {h_label} ha una media leggermente superiore a {l_label} "
            f"({h_mean:.3f} vs {l_mean:.3f}), ma la differenza ({abs_diff:.3f} <= SE combinato {combined_se:.3f}) "
            f"non supera l'errore standard combinato: risultato incerto, nessun vincitore netto."
        )

    return {
        "id": f"{left_arm}_vs_{right_arm}",
        "left_arm": left_arm,
        "right_arm": right_arm,
        "left_label": left_label,
        "right_label": right_label,
        "left_mean": round(left_mean, 4),
        "left_se": round(left_se, 4),
        "right_mean": round(right_mean, 4),
        "right_se": round(right_se, 4),
        "diff": round(diff, 4),
        "abs_diff": round(abs_diff, 4),
        "combined_se": round(combined_se, 4),
        "exceeds_combined_se": exceeds,
        "winner": winner,
        "summary_it": summary_it,
    }


_ARM_NAMES: tuple[str, ...] = ("arm_a", "arm_b", "arm_c_q2kxl", "arm_c_sq10")
_EPS = 1e-9


def _merge_unhinted(
    arms: list[tuple[str, dict[str, Any]]],
    unhinted: dict[str, Any] | None,
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any] | None]:
    """Replace the rerun task entries in each arm; keep the replaced originals and both tasks_sha256 values."""
    given = {name: val for name, val in (unhinted or {}).items() if val is not None}
    if not given:
        return arms, None
    if set(given) != set(_ARM_NAMES):
        raise ValueError("Unhinted subset runs must be given for all four arms or for none")
    subs = {name: _load_arm(given[name], f"unhinted {name}") for name in _ARM_NAMES}
    sub_shas = {str(sub.get("tasks_sha256")) for sub in subs.values() if sub.get("tasks_sha256")}
    if len(sub_shas) > 1:
        raise ValueError("Unhinted subset runs do not share one tasks_sha256: " + ", ".join(sorted(sub_shas)))

    merged: list[tuple[str, dict[str, Any]]] = []
    hinted: dict[str, dict[str, Any]] = {}
    shas: dict[str, dict[str, Any]] = {}
    for name, run in arms:
        sub = subs[name]
        arm_k = max((len(e.get("repetitions", [])) for e in run["tasks"].values()), default=0)
        for tid, entry in sub["tasks"].items():
            if tid not in run["tasks"]:
                raise ValueError(f"Unhinted task {tid} is not in the {name} run")
            new_reps = len(entry.get("repetitions", []))
            if new_reps != arm_k or new_reps != len(run["tasks"][tid].get("repetitions", [])):
                raise ValueError(
                    f"Unhinted task {tid} in {name} has {new_reps} repetitions; the {name} run has {arm_k}"
                )
        hinted[name] = {tid: run["tasks"][tid] for tid in sub["tasks"]}
        shas[name] = {"original": run.get("tasks_sha256"), "unhinted": sub.get("tasks_sha256")}
        merged_run = dict(run)
        merged_run["tasks"] = {**run["tasks"], **sub["tasks"]}
        merged.append((name, merged_run))
    return merged, {"hinted_tasks": hinted, "tasks_sha256": shas}


def _find_rep(run: dict[str, Any], task_id: str, rep_index: int) -> dict[str, Any] | None:
    entry = run["tasks"].get(task_id)
    if not entry:
        return None
    for pos, rep in enumerate(entry.get("repetitions", [])):
        if _rep_index(rep, pos) == rep_index:
            return rep
    return None


def _rep_max_points(rep: dict[str, Any], task: dict[str, Any]) -> float:
    val = rep.get("max_points")
    return float(val) if _is_number(val) else float(task.get("max_points", 2.0))


def _validate_overrides(
    raw: dict[str, Any],
    arms_by_name: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    common_ids: list[str],
) -> dict[str, Any]:
    """Validate a coordinator-review structure and attach the deterministic grades to each override."""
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
    items = raw.get("overrides")
    if not isinstance(items, list):
        raise ValueError("Overrides need an overrides list")

    seen: set[tuple[str, str, int]] = set()
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each override must be an object")
        arm, tid, rep_idx = item.get("arm"), item.get("task_id"), item.get("rep")
        if arm not in arms_by_name:
            raise ValueError(f"Override has unknown arm {arm!r}")
        if tid not in common_ids:
            raise ValueError(f"Override has unknown task id {tid!r}")
        if not isinstance(rep_idx, int) or isinstance(rep_idx, bool):
            raise ValueError(f"Override for {arm}/{tid} needs an integer rep")
        rep = _find_rep(arms_by_name[arm], tid, rep_idx)
        if rep is None:
            raise ValueError(f"Override rep {rep_idx} does not exist for {arm}/{tid}")
        key = (arm, tid, rep_idx)
        if key in seen:
            raise ValueError(f"Duplicate override for {arm}/{tid}/rep {rep_idx}")
        seen.add(key)
        max_points = _rep_max_points(rep, tasks_by_id[tid])
        for field in ("points", "content_points"):
            val = item.get(field)
            if not _is_number(val) or not -_EPS <= float(val) <= max_points + _EPS:
                raise ValueError(
                    f"Override {field} for {arm}/{tid}/rep {rep_idx} must be a number within 0..{max_points}"
                )
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Override for {arm}/{tid}/rep {rep_idx} needs a non-empty reason")
        out.append(
            {
                "arm": arm,
                "task_id": tid,
                "rep": rep_idx,
                "points": float(item["points"]),
                "content_points": float(item["content_points"]),
                "reason": reason.strip(),
                "max_points": max_points,
                "deterministic_points": float(rep.get("points", 0.0)),
                "deterministic_content_points": _score_repetition_content(rep, tasks_by_id[tid])[0],
            }
        )
    return {"grader": grader, "guideline_version": version, "blind": raw["blind"], "overrides": out}


def _reviewed_arm_summary(
    arm_name: str,
    run: dict[str, Any],
    common_ids: list[str],
    tasks_by_id: dict[str, dict[str, Any]],
    overrides: list[dict[str, Any]],
) -> dict[str, Any]:
    """Final and content scores with coordinator grades replacing the overridden repetitions."""
    mine = {(o["task_id"], o["rep"]): o for o in overrides if o["arm"] == arm_name}
    sub: dict[str, Any] = {}
    for tid in common_ids:
        entry = run["tasks"][tid]
        if not any(key[0] == tid for key in mine):
            sub[tid] = entry
            continue
        reps = []
        for pos, rep in enumerate(entry["repetitions"]):
            ov = mine.get((tid, _rep_index(rep, pos)))
            if ov is None:
                reps.append(rep)
            else:
                reps.append(
                    {**rep, "points": ov["points"], "passed": ov["points"] >= ov["max_points"] - _EPS}
                )
        pts = [float(r["points"]) for r in reps]
        sub[tid] = {**entry, "mean_score": round(sum(pts) / len(pts), 4), "repetitions": reps}
    summary = run_summary(sub)
    content = _content_summary(
        {tid: run["tasks"][tid] for tid in common_ids},
        tasks_by_id,
        arm_name,
        {key: o["content_points"] for key, o in mine.items()},
    )
    return {**summary, **content, "overrides": len(mine)}


def _overrides_from_review(
    review_dir: Path | str,
    arms_by_name: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], int]:
    """Turn blind grades into the overrides structure; grades equal to the deterministic ones are confirmations."""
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
        rep = _find_rep(arms_by_name[ref["arm"]], ref["task_id"], ref["rep"])
        if rep is None:
            raise ValueError(f"Review key {rid!r} points at a missing repetition")
        det_pts = float(rep.get("points", 0.0))
        det_content = _score_repetition_content(rep, tasks_by_id[ref["task_id"]])[0]
        if (
            _is_number(grade.get("points"))
            and _is_number(grade.get("content_points"))
            and abs(float(grade["points"]) - det_pts) <= _EPS
            and abs(float(grade["content_points"]) - det_content) <= _EPS
        ):
            confirmed += 1
            continue
        overrides.append({**ref, "points": grade.get("points"), "content_points": grade.get("content_points"),
                          "reason": grade.get("reason")})
    raw = {
        "grader": meta.get("grader"),
        "guideline_version": meta.get("guideline_version"),
        "blind": meta.get("blind", True),
        "overrides": overrides,
    }
    return raw, confirmed


def _export_review(
    out_dir: Path | str,
    arms_by_name: dict[str, dict[str, Any]],
    tasks_by_id: dict[str, dict[str, Any]],
    common_ids: list[str],
) -> None:
    """Write the shuffled, arm-free answers for blind review plus the key that maps ids back."""
    if vault_guard.touches_vault(out_dir, vault_guard.vault_root()):
        raise PermissionError(vault_guard.REFUSED_MESSAGE)
    items: list[tuple[str, str, int, dict[str, Any]]] = []
    for name in _ARM_NAMES:
        for tid in common_ids:
            for pos, rep in enumerate(arms_by_name[name]["tasks"][tid].get("repetitions", [])):
                items.append((name, tid, _rep_index(rep, pos), rep))
    random.Random(418).shuffle(items)
    key: dict[str, Any] = {}
    lines: list[str] = []
    for n, (arm, tid, rep_idx, rep) in enumerate(items):
        rid = f"r{n:04d}"
        task = tasks_by_id[tid]
        key[rid] = {"arm": arm, "task_id": tid, "rep": rep_idx}
        lines.append(
            json.dumps(
                {
                    "review_id": rid,
                    "task_id": tid,
                    "prompt": task.get("prompt"),
                    "answer": rep.get("answer"),
                    "deterministic_points": rep.get("points"),
                    "deterministic_content_points": _score_repetition_content(rep, task)[0],
                    "max_points": _rep_max_points(rep, task),
                    "check_notes": rep.get("check_notes", []),
                },
                ensure_ascii=False,
            )
        )
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    (base / "answers.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (base / "key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def compare_four_arms(
    arm_a: dict[str, Any] | str | Path,
    arm_b: dict[str, Any] | str | Path,
    arm_c_q2kxl: dict[str, Any] | str | Path,
    arm_c_sq10: dict[str, Any] | str | Path,
    *,
    tasks_path: Path | str | None = None,
    data_root: Path | str | None = None,
    allow_task_drift: bool = False,
    unhinted: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    review_dir: Path | str | None = None,
    export_review_dir: Path | str | None = None,
    unhinted_tasks_path: Path | str | None = None,
) -> dict[str, Any]:
    """Compare all 4 arms on identical tasks/SHA and classify Inkling failures by area.

    `unhinted` maps arm name to a rerun subset that replaces the same task ids; `overrides` (or `review_dir`)
    adds coordinator-reviewed grades; `export_review_dir` writes the blind review export.
    """
    vault = vault_guard.vault_root()
    for p in (tasks_path, data_root, review_dir):
        if p is not None and vault_guard.touches_vault(p, vault):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
    if overrides is not None and review_dir is not None:
        raise ValueError("Give either overrides or a review directory, not both")

    arms: list[tuple[str, dict[str, Any]]] = [
        ("arm_a", _load_arm(arm_a, "arm_a")),
        ("arm_b", _load_arm(arm_b, "arm_b")),
        ("arm_c_q2kxl", _load_arm(arm_c_q2kxl, "arm_c_q2kxl")),
        ("arm_c_sq10", _load_arm(arm_c_sq10, "arm_c_sq10")),
    ]
    arms, merged_info = _merge_unhinted(arms, unhinted)

    # Drift checks matching runner.parity_report
    drift: list[str] = []
    set_ids = {run.get("set_id") for _, run in arms if "set_id" in run}
    if len(set_ids) > 1:
        drift.append("task set ids differ")
    shas = {run.get("tasks_sha256") for _, run in arms if run.get("tasks_sha256")}
    if len(shas) > 1:
        drift.append("task-file SHA-256 differs")
    task_id_sets = [set(run["tasks"].keys()) for _, run in arms]
    if not all(s == task_id_sets[0] for s in task_id_sets[1:]):
        drift.append("task ids differ")

    if drift and not allow_task_drift:
        raise ValueError("Runs are not comparable: " + ", ".join(drift) + " (--allow-task-drift overrides)")

    common_ids = sorted(set.intersection(*task_id_sets))
    if not common_ids:
        raise ValueError("Runs share no task ids")

    tasks_by_id = _load_and_validate_tasks(
        tasks_path,
        arms,
        common_ids,
        allow_task_drift=allow_task_drift,
    )

    if unhinted_tasks_path is not None:
        if merged_info is None:
            raise ValueError("unhinted_tasks_path needs the unhinted subset runs")
        if vault_guard.touches_vault(unhinted_tasks_path, vault):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
        sub_bytes = Path(unhinted_tasks_path).read_bytes()
        sub_sha = hashlib.sha256(sub_bytes).hexdigest()
        run_sub_shas = {str(s["unhinted"]) for s in merged_info["tasks_sha256"].values() if s.get("unhinted")}
        if run_sub_shas and run_sub_shas != {sub_sha}:
            raise ValueError(f"Unhinted tasks file SHA-256 {sub_sha} does not match subset runs {sorted(run_sub_shas)}")
        sub_ids = set(next(iter(merged_info["hinted_tasks"].values())))
        for t in json.loads(sub_bytes.decode("utf-8")).get("tasks", []):
            if isinstance(t, dict) and t.get("id") in sub_ids:
                tasks_by_id[str(t["id"])] = t

    arms_by_name = dict(arms)
    if export_review_dir is not None:
        _export_review(export_review_dir, arms_by_name, tasks_by_id, common_ids)
    confirmed = 0
    if review_dir is not None:
        overrides, confirmed = _overrides_from_review(review_dir, arms_by_name, tasks_by_id)
    review = (
        _validate_overrides(overrides, arms_by_name, tasks_by_id, common_ids) if overrides is not None else None
    )

    def _category(tid: str) -> str:
        if tid in tasks_by_id and tasks_by_id[tid].get("category"):
            return str(tasks_by_id[tid]["category"])
        for _, run in arms:
            cat = run["tasks"][tid].get("category")
            if isinstance(cat, str) and cat.strip():
                return cat
        return "uncategorized"

    discovered_cats = {_category(tid) for tid in common_ids}
    ordered_areas = [a for a in AREA_ORDER if a in discovered_cats] + sorted(
        discovered_cats - set(AREA_ORDER)
    )

    def _arm_metrics(sub: dict[str, Any], arm_name: str) -> dict[str, Any]:
        summary = run_summary(sub)
        summary["mean_wall_time_s"] = _mean_wall_time(list(sub.values()))
        summary.update(_mean_token_metrics(list(sub.values())))
        summary.update(_content_summary(sub, tasks_by_id, arm_name))
        return summary

    overall: dict[str, Any] = {}
    for arm_name, run in arms:
        sub = {tid: run["tasks"][tid] for tid in common_ids}
        overall[arm_name] = _arm_metrics(sub, arm_name)

    content_view = overall
    if review is not None:
        review["confirmed"] = confirmed
        review["overall"] = {
            name: _reviewed_arm_summary(name, run, common_ids, tasks_by_id, review["overrides"])
            for name, run in arms
        }
        review["by_task"] = dict(Counter(o["task_id"] for o in review["overrides"]))
        content_view = review["overall"]
    content_comparisons = [
        _build_content_comparison(content_view, "arm_b", "arm_a"),
        _build_content_comparison(content_view, "arm_c_q2kxl", "arm_b"),
        _build_content_comparison(content_view, "arm_c_sq10", "arm_b"),
    ]

    area_reports: dict[str, dict[str, Any]] = {}
    for area in ordered_areas:
        area_ids = [tid for tid in common_ids if _category(tid) == area]
        area_arms: dict[str, Any] = {}
        for arm_name, run in arms:
            sub = {tid: run["tasks"][tid] for tid in area_ids}
            area_arms[arm_name] = _arm_metrics(sub, arm_name)

        # Classify Inkling failures across both Inkling arms (Q2_K_XL and SQ-10)
        failure_counts: Counter[str] = Counter()
        examples_by_class: dict[str, dict[str, Any]] = {}
        for arm_name in ("arm_c_q2kxl", "arm_c_sq10"):
            run = dict(arms)[arm_name]
            for tid in area_ids:
                task_meta = tasks_by_id.get(tid)
                for rep in run["tasks"][tid].get("repetitions", []):
                    trace = rep.get("trace")
                    if trace is None and data_root is not None and rep.get("thread_id"):
                        trace = extract_thread_tool_trace(data_root, str(rep["thread_id"]))
                    fclass = classify_repetition_failure(rep, task=task_meta, trace=trace)
                    if fclass is None:
                        continue
                    failure_counts[fclass] += 1
                    if fclass not in examples_by_class:
                        examples_by_class[fclass] = {
                            "arm": arm_name,
                            "task_id": tid,
                            "rep": rep.get("rep", 0),
                            "snippet": _short_snippet(rep.get("answer") or rep.get("terminal_reason")),
                        }

        dominant_class: str | None = None
        dominant_example: dict[str, Any] | None = None
        if failure_counts:
            dominant_class = min(failure_counts.items(), key=lambda item: (-item[1], FAILURE_CLASSES.index(item[0])))[0]
            dominant_example = examples_by_class.get(dominant_class)

        next_step = (
            _NEXT_STEP_IT[dominant_class]
            if dominant_class
            else "Nessuna correzione urgente: monitorare l'area nella prossima esecuzione di controllo."
        )

        area_reports[area] = {
            "tasks": len(area_ids),
            "task_ids": area_ids,
            "arms": area_arms,
            "failure_counts": dict(failure_counts),
            "dominant_failure_class": dominant_class,
            "dominant_example": dominant_example,
            "next_step_it": next_step,
        }

    result: dict[str, Any] = {
        "set_id": next(iter(set_ids), "unknown"),
        "tasks_count": len(common_ids),
        "drift": drift,
        "overall": overall,
        "content_comparisons": content_comparisons,
        "areas": area_reports,
    }
    if merged_info is not None:
        result["hinted_tasks"] = merged_info["hinted_tasks"]
        result["unhinted_tasks_sha256"] = merged_info["tasks_sha256"]
    if review is not None:
        result["review"] = review
    return result


def _format_tokens(summary: dict[str, Any]) -> str:
    in_tok = summary.get("mean_input_tokens")
    out_tok = summary.get("mean_output_tokens")
    if in_tok is None and out_tok is None:
        return "n/d"
    in_str = f"{in_tok:.0f}" if in_tok is not None else "n/d"
    out_str = f"{out_tok:.0f}" if out_tok is not None else "n/d"
    return f"{in_str} / {out_str}"


def _render_review_section(review: dict[str, Any]) -> list[str]:
    counts = ", ".join(
        f"{label}: {review['overall'][key]['overrides']}" for key, label in _ARM_LABELS_IT.items()
    )
    by_task = ", ".join(f"`{tid}`: {n}" for tid, n in sorted(review.get("by_task", {}).items())) or "nessuno"
    lines = [
        "## Revisione del coordinatore",
        "",
        f"- **Valutatore**: {review['grader']}",
        f"- **Versione delle linee guida**: {review['guideline_version']}",
        f"- **Cieca**: {'sì' if review['blind'] else 'no'}",
        f"- **Correzioni per braccio**: {counts}",
        f"- **Correzioni per task**: {by_task}",
        f"- **Confermati**: {review.get('confirmed', 0)}",
        "",
        "| Braccio | Task | Rep | Voto deterministico | Voto del coordinatore | Motivo |",
        "| --- | --- | ---: | ---: | ---: | --- |",
    ]
    for o in review["overrides"]:
        lines.append(
            f"| {_ARM_LABELS_IT[o['arm']]} | `{o['task_id']}` | {o['rep']} "
            f"| {o['deterministic_points']:.3f} | {o['points']:.3f} | {o['reason']} |"
        )
    lines.append("")
    return lines


def _render_hinted_section(comparison: dict[str, Any]) -> list[str]:
    lines = ["## Versione con suggerimento (sostituita)", ""]
    for key, label in _ARM_LABELS_IT.items():
        entries = comparison["hinted_tasks"].get(key, {})
        scores = [float(e["mean_score"]) for e in entries.values()]
        mean = sum(scores) / len(scores) if scores else 0.0
        shas = comparison.get("unhinted_tasks_sha256", {}).get(key, {})
        lines.append(
            f"- **{label}**: punti medi {mean:.3f} su {len(scores)} task ({', '.join(f'`{t}`' for t in entries)}); "
            f"tasks_sha256 originale `{shas.get('original')}`, senza suggerimento `{shas.get('unhinted')}`"
        )
    lines.append("")
    return lines


def render_italian_report(comparison: dict[str, Any]) -> str:
    """Render a plain-Italian Markdown report from a 4-arm comparison dictionary."""
    ov = comparison["overall"]
    review = comparison.get("review")
    lines: list[str] = [
        "# Benchmark nuove funzioni Jarvis: Inkling vs Haiku",
        "",
        f"- **Set di task**: `{comparison.get('set_id', 'unknown')}` ({comparison.get('tasks_count', 0)} task)",
        f"- **Ripetizioni per task (k)**: {ov['arm_c_q2kxl'].get('k', 0)}",
        "",
        "## Riepilogo generale (4 bracci)",
        "",
        "| Braccio | Punti (con tool) | Pass^1 (con tool) | Punti (solo contenuto) | Pass^1 (solo contenuto) | Tempo / task (s) | Token / task (in / out) |"
        + (" Punti rivisti (finale) | Pass^1 rivisto | Punti rivisti (solo contenuto) |" if review else ""),
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |" + (" ---: | ---: | ---: |" if review else ""),
    ]
    arm_labels = (
        ("arm_a", "Haiku solo"),
        ("arm_b", "Haiku in Jarvis"),
        ("arm_c_q2kxl", "Inkling Q2_K_XL (Jarvis)"),
        ("arm_c_sq10", "Inkling SQ-10 (Jarvis)"),
    )
    for key, label in arm_labels:
        s = ov[key]
        lines.append(
            f"| {label} "
            f"| {s['mean_points']:.3f} ± {s['mean_points_se']:.3f} "
            f"| {s['mean_pass_at_1']:.3f} ± {s['pass_at_1_se']:.3f} "
            f"| {s['content_mean_points']:.3f} ± {s['content_mean_points_se']:.3f} "
            f"| {s['content_mean_pass_at_1']:.3f} ± {s['content_pass_at_1_se']:.3f} "
            f"| {s['mean_wall_time_s']:.2f} "
            f"| {_format_tokens(s)} |"
            + (
                f" {review['overall'][key]['mean_points']:.3f} ± {review['overall'][key]['mean_points_se']:.3f} "
                f"| {review['overall'][key]['mean_pass_at_1']:.3f} ± {review['overall'][key]['pass_at_1_se']:.3f} "
                f"| {review['overall'][key]['content_mean_points']:.3f} "
                f"± {review['overall'][key]['content_mean_points_se']:.3f} |"
                if review
                else ""
            )
        )

    lines.extend(["", "## Confronto sul solo contenuto", ""])
    if review:
        lines.append("_Il confronto usa i punti di contenuto rivisti dal coordinatore._")
    for item in comparison.get("content_comparisons", []):
        lines.append(f"- **{item['left_label']} vs {item['right_label']}**: {item['summary_it']}")

    lines.extend(
        [
            "",
            "## Confronto per area",
            "",
            "| Area | Haiku solo (con tool / cont.) | Haiku in Jarvis (con tool / cont.) | Inkling Q2_K_XL (con tool / cont.) | Inkling SQ-10 (con tool / cont.) | Tempo Q2_K_XL (s) | Errore dominante Inkling |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )

    for area, info in comparison["areas"].items():
        area_label = AREA_LABELS_IT.get(area, area)
        a = info["arms"]["arm_a"]
        b = info["arms"]["arm_b"]
        q2 = info["arms"]["arm_c_q2kxl"]
        sq = info["arms"]["arm_c_sq10"]
        dom = info["dominant_failure_class"]
        dom_str = FAILURE_LABELS_IT.get(dom, dom) if dom else "Nessuno"
        lines.append(
            f"| {area_label} (`{area}`) "
            f"| {a['mean_points']:.3f} / {a['content_mean_points']:.3f} "
            f"| {b['mean_points']:.3f} / {b['content_mean_points']:.3f} "
            f"| {q2['mean_points']:.3f} / {q2['content_mean_points']:.3f} "
            f"| {sq['mean_points']:.3f} / {sq['content_mean_points']:.3f} "
            f"| {q2['mean_wall_time_s']:.2f} | {dom_str} |"
        )

    lines.extend(["", "## Dettaglio per area e prossimi passi", ""])
    for area, info in comparison["areas"].items():
        area_label = AREA_LABELS_IT.get(area, area)
        a = info["arms"]["arm_a"]
        b = info["arms"]["arm_b"]
        q2 = info["arms"]["arm_c_q2kxl"]
        sq = info["arms"]["arm_c_sq10"]
        dom = info["dominant_failure_class"]
        dom_str = f"{FAILURE_LABELS_IT.get(dom, dom)} (`{dom}`)" if dom else "Nessun errore registrato"
        lines.append(f"### {area_label} (`{area}`)")
        lines.append(
            f"- **Punteggi (con uso tool)**: Haiku solo {a['mean_points']:.3f} ± {a['mean_points_se']:.3f}, "
            f"Haiku in Jarvis {b['mean_points']:.3f} ± {b['mean_points_se']:.3f}, "
            f"Inkling Q2_K_XL {q2['mean_points']:.3f} ± {q2['mean_points_se']:.3f}, "
            f"Inkling SQ-10 {sq['mean_points']:.3f} ± {sq['mean_points_se']:.3f}"
        )
        lines.append(
            f"- **Punteggi (solo contenuto)**: Haiku solo {a['content_mean_points']:.3f} ± {a['content_mean_points_se']:.3f} "
            f"(Pass^1 {a['content_mean_pass_at_1']:.3f}), "
            f"Haiku in Jarvis {b['content_mean_points']:.3f} ± {b['content_mean_points_se']:.3f} "
            f"(Pass^1 {b['content_mean_pass_at_1']:.3f}), "
            f"Inkling Q2_K_XL {q2['content_mean_points']:.3f} ± {q2['content_mean_points_se']:.3f} "
            f"(Pass^1 {q2['content_mean_pass_at_1']:.3f}), "
            f"Inkling SQ-10 {sq['content_mean_points']:.3f} ± {sq['content_mean_points_se']:.3f} "
            f"(Pass^1 {sq['content_mean_pass_at_1']:.3f})"
        )
        lines.append(
            f"- **Tempo medio per task (s)**: Haiku solo {a['mean_wall_time_s']:.2f}, "
            f"Haiku in Jarvis {b['mean_wall_time_s']:.2f}, "
            f"Q2_K_XL {q2['mean_wall_time_s']:.2f}, "
            f"SQ-10 {sq['mean_wall_time_s']:.2f}"
        )
        lines.append(
            f"- **Token medi per task (in / out)**: Haiku solo {_format_tokens(a)}, "
            f"Haiku in Jarvis {_format_tokens(b)}, "
            f"Q2_K_XL {_format_tokens(q2)}, "
            f"SQ-10 {_format_tokens(sq)}"
        )
        lines.append(f"- **Classe di errore dominante (Inkling)**: {dom_str}")
        ex = info.get("dominant_example")
        if ex:
            lines.append(
                f"- **Esempio breve**: `{ex['task_id']}` (braccio `{ex['arm']}`, rep {ex['rep']}): {ex['snippet']}"
            )
        lines.append(f"- **Prossimo passo concreto**: {info['next_step_it']}")
        lines.append("")

    if review:
        lines.extend(_render_review_section(review))
    if comparison.get("hinted_tasks"):
        lines.extend(_render_hinted_section(comparison))

    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate 4-arm Italian Markdown report for Spec 418.")
    parser.add_argument("--arm-a", required=True, help="Haiku alone results JSON/dir")
    parser.add_argument("--arm-b", required=True, help="Haiku in Jarvis results JSON/dir")
    parser.add_argument("--arm-c-q2kxl", required=True, help="Inkling Q2_K_XL results JSON/dir")
    parser.add_argument("--arm-c-sq10", required=True, help="Inkling SQ-10 results JSON/dir")
    parser.add_argument("--tasks", default=None, help="Tasks JSON path (required for content scoring and expected_views/missing_data)")
    parser.add_argument("--data-root", default=None, help="Optional isolated proof data root for SQLite traces")
    parser.add_argument("--out", default=None, help="Optional output Markdown file path")
    parser.add_argument("--allow-task-drift", action="store_true", help="Allow task/SHA drift across arms")
    for arm in _ARM_NAMES:
        parser.add_argument(f"--unhinted-{arm.replace('_', '-')}", default=None, help=f"Rerun subset for {arm} (results JSON/dir)")
    parser.add_argument("--overrides", default=None, help="Coordinator-reviewed grades JSON")
    parser.add_argument("--overrides-from-review", default=None, help="Blind review directory with key.json and grades.jsonl")
    parser.add_argument("--unhinted-tasks", default=None,
                        help="Task file of the unhinted subset runs; its definitions replace the rerun task ids")
    parser.add_argument("--export-review", default=None, help="Write the blind review export (answers.jsonl, key.json) here")
    args = parser.parse_args(argv)

    overrides = None
    if args.overrides:
        if vault_guard.touches_vault(args.overrides, vault_guard.vault_root()):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
        overrides = json.loads(Path(args.overrides).read_text(encoding="utf-8"))

    comp = compare_four_arms(
        args.arm_a,
        args.arm_b,
        args.arm_c_q2kxl,
        args.arm_c_sq10,
        tasks_path=args.tasks,
        data_root=args.data_root,
        allow_task_drift=args.allow_task_drift,
        unhinted={arm: getattr(args, f"unhinted_{arm}") for arm in _ARM_NAMES},
        overrides=overrides,
        review_dir=args.overrides_from_review,
        export_review_dir=args.export_review,
        unhinted_tasks_path=args.unhinted_tasks,
    )
    md = render_italian_report(comp)
    if args.out:
        out_path = Path(args.out)
        if vault_guard.touches_vault(out_path, vault_guard.vault_root()):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
