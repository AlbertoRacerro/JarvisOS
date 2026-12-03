#!/usr/bin/env python3
"""Deterministic 6-class failure classifier and 4-arm Italian report for Spec 418.

Reuses `scripts/benchmarks/agent_eval/runner.py` and `explorer.py` helpers.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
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
    COMPLETED_FLOW_STATES,
    _bare_tool_name,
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


def _mean_wall_time(task_entries: list[dict[str, Any]]) -> float:
    walls: list[float] = []
    for entry in task_entries:
        for rep in entry.get("repetitions", []):
            val = rep.get("wall_time_s")
            if isinstance(val, (int, float)):
                walls.append(float(val))
    return round(sum(walls) / len(walls), 3) if walls else 0.0


def compare_four_arms(
    arm_a: dict[str, Any] | str | Path,
    arm_b: dict[str, Any] | str | Path,
    arm_c_q2kxl: dict[str, Any] | str | Path,
    arm_c_sq10: dict[str, Any] | str | Path,
    *,
    tasks_path: Path | str | None = None,
    data_root: Path | str | None = None,
    allow_task_drift: bool = False,
) -> dict[str, Any]:
    """Compare all 4 arms on identical tasks/SHA and classify Inkling failures by area."""
    vault = vault_guard.vault_root()
    for p in (tasks_path, data_root):
        if p is not None and vault_guard.touches_vault(p, vault):
            raise PermissionError(vault_guard.REFUSED_MESSAGE)

    arms: list[tuple[str, dict[str, Any]]] = [
        ("arm_a", _load_arm(arm_a, "arm_a")),
        ("arm_b", _load_arm(arm_b, "arm_b")),
        ("arm_c_q2kxl", _load_arm(arm_c_q2kxl, "arm_c_q2kxl")),
        ("arm_c_sq10", _load_arm(arm_c_sq10, "arm_c_sq10")),
    ]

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

    tasks_by_id: dict[str, dict[str, Any]] = {}
    if tasks_path is not None:
        raw_tasks = json.loads(Path(tasks_path).read_text(encoding="utf-8"))
        for t in raw_tasks.get("tasks", []):
            if isinstance(t, dict) and t.get("id"):
                tasks_by_id[str(t["id"])] = t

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

    overall: dict[str, Any] = {}
    for arm_name, run in arms:
        sub = {tid: run["tasks"][tid] for tid in common_ids}
        summary = run_summary(sub)
        summary["mean_wall_time_s"] = _mean_wall_time(list(sub.values()))
        overall[arm_name] = summary

    area_reports: dict[str, dict[str, Any]] = {}
    for area in ordered_areas:
        area_ids = [tid for tid in common_ids if _category(tid) == area]
        area_arms: dict[str, Any] = {}
        for arm_name, run in arms:
            sub = {tid: run["tasks"][tid] for tid in area_ids}
            s = run_summary(sub)
            s["mean_wall_time_s"] = _mean_wall_time(list(sub.values()))
            area_arms[arm_name] = s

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

    return {
        "set_id": next(iter(set_ids), "unknown"),
        "tasks_count": len(common_ids),
        "drift": drift,
        "overall": overall,
        "areas": area_reports,
    }


def render_italian_report(comparison: dict[str, Any]) -> str:
    """Render a plain-Italian Markdown report from a 4-arm comparison dictionary."""
    ov = comparison["overall"]
    lines: list[str] = [
        "# Benchmark nuove funzioni Jarvis: Inkling vs Haiku",
        "",
        f"- **Set di task**: `{comparison.get('set_id', 'unknown')}` ({comparison.get('tasks_count', 0)} task)",
        f"- **Ripetizioni per task (k)**: {ov['arm_c_q2kxl'].get('k', 0)}",
        "",
        "## Riepilogo generale (4 bracci)",
        "",
        "| Braccio | Punti medi | Pass^1 | Tempo medio / risposta (s) |",
        "| --- | ---: | ---: | ---: |",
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
            f"| {label} | {s['mean_points']:.3f} | {s['mean_pass_at_1']:.3f} | {s['mean_wall_time_s']:.2f} |"
        )

    lines.extend(
        [
            "",
            "## Confronto per area",
            "",
            "| Area | Haiku solo | Haiku in Jarvis | Inkling Q2_K_XL | Inkling SQ-10 | Tempo medio Q2_K_XL (s) | Errore dominante Inkling |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )

    for area, info in comparison["areas"].items():
        area_label = AREA_LABELS_IT.get(area, area)
        a_pts = info["arms"]["arm_a"]["mean_points"]
        b_pts = info["arms"]["arm_b"]["mean_points"]
        q2_pts = info["arms"]["arm_c_q2kxl"]["mean_points"]
        sq_pts = info["arms"]["arm_c_sq10"]["mean_points"]
        q2_t = info["arms"]["arm_c_q2kxl"]["mean_wall_time_s"]
        dom = info["dominant_failure_class"]
        dom_str = FAILURE_LABELS_IT.get(dom, dom) if dom else "Nessuno"
        lines.append(
            f"| {area_label} (`{area}`) | {a_pts:.3f} | {b_pts:.3f} | {q2_pts:.3f} | {sq_pts:.3f} | {q2_t:.2f} | {dom_str} |"
        )

    lines.extend(["", "## Dettaglio per area e prossimi passi", ""])
    for area, info in comparison["areas"].items():
        area_label = AREA_LABELS_IT.get(area, area)
        q2 = info["arms"]["arm_c_q2kxl"]
        sq = info["arms"]["arm_c_sq10"]
        dom = info["dominant_failure_class"]
        dom_str = f"{FAILURE_LABELS_IT.get(dom, dom)} (`{dom}`)" if dom else "Nessun errore registrato"
        lines.append(f"### {area_label} (`{area}`)")
        lines.append(
            f"- **Punteggi**: Haiku solo {info['arms']['arm_a']['mean_points']:.3f}, "
            f"Haiku in Jarvis {info['arms']['arm_b']['mean_points']:.3f}, "
            f"Inkling Q2_K_XL {q2['mean_points']:.3f}, Inkling SQ-10 {sq['mean_points']:.3f}"
        )
        lines.append(
            f"- **Tempo medio per risposta**: Q2_K_XL {q2['mean_wall_time_s']:.2f} s, "
            f"SQ-10 {sq['mean_wall_time_s']:.2f} s"
        )
        lines.append(f"- **Classe di errore dominante (Inkling)**: {dom_str}")
        ex = info.get("dominant_example")
        if ex:
            lines.append(
                f"- **Esempio breve**: `{ex['task_id']}` (braccio `{ex['arm']}`, rep {ex['rep']}): {ex['snippet']}"
            )
        lines.append(f"- **Prossimo passo concreto**: {info['next_step_it']}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate 4-arm Italian Markdown report for Spec 418.")
    parser.add_argument("--arm-a", required=True, help="Haiku alone results JSON/dir")
    parser.add_argument("--arm-b", required=True, help="Haiku in Jarvis results JSON/dir")
    parser.add_argument("--arm-c-q2kxl", required=True, help="Inkling Q2_K_XL results JSON/dir")
    parser.add_argument("--arm-c-sq10", required=True, help="Inkling SQ-10 results JSON/dir")
    parser.add_argument("--tasks", default=None, help="Optional tasks JSON path for expected_views/missing_data")
    parser.add_argument("--data-root", default=None, help="Optional isolated proof data root for SQLite traces")
    parser.add_argument("--out", default=None, help="Optional output Markdown file path")
    parser.add_argument("--allow-task-drift", action="store_true", help="Allow task/SHA drift across arms")
    args = parser.parse_args(argv)

    comp = compare_four_arms(
        args.arm_a,
        args.arm_b,
        args.arm_c_q2kxl,
        args.arm_c_sq10,
        tasks_path=args.tasks,
        data_root=args.data_root,
        allow_task_drift=args.allow_task_drift,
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
