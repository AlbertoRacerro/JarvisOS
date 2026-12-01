"""Deterministic Pareto front and weighted ranking across the versions of a Design project (spec 398).

Read-only: KPIs come from each version's latest stored simulation results and, when a cost model exists,
its annualized cost. Weights come with the request; nothing is stored.
"""
from __future__ import annotations

import math
import sqlite3
from collections import Counter
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.modules.economics.service import get_workspace_economics_response
from app.modules.engineering.studies import non_dominated
from app.modules.workspaces import kpi_preferences
from app.modules.workspaces.version_diff import _collect_simulation_results, _parse_float

MAX_OBJECTIVES = 8
MAX_VERSIONS = 20
COST_KPI = "annualized_cost"
_SENSES = ("minimize", "maximize")


class ParetoObjective(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kpi: str = Field(min_length=1, max_length=200)
    sense: str = Field(max_length=32)
    weight: float = Field(default=1.0, allow_inf_nan=False)


class ParetoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_ids: list[str] | None = Field(default=None, max_length=200)
    objectives: list[ParetoObjective] | None = Field(default=None, max_length=200)


def _refuse(code: str, reason: str) -> dict[str, Any]:
    return {"status": "refused", "code": code, "reason": reason}


def _unit_key(unit: str | None) -> str:
    text = (unit or "").strip()
    return "" if text.lower() in ("", "unspecified") else text


def _unit_label(key: str) -> str:
    return key or "unspecified"


def _validate_objectives(objectives: list[dict]) -> dict[str, Any] | None:
    if not objectives:
        return _refuse("no_objectives", "Choose at least one KPI to compare.")
    if len(objectives) > MAX_OBJECTIVES:
        return _refuse("too_many_objectives", f"At most {MAX_OBJECTIVES} KPIs can be compared at once.")
    seen: set[str] = set()
    for objective in objectives:
        if objective["sense"] not in _SENSES:
            return _refuse("unknown_sense", f"Sense for {objective['kpi']} must be minimize or maximize.")
        weight = objective.get("weight", 1.0)
        if not isinstance(weight, (int, float)) or isinstance(weight, bool) or not math.isfinite(weight) or weight < 0:
            return _refuse("invalid_weight", f"Weight for {objective['kpi']} must be zero or positive.")
        if objective["kpi"] in seen:
            return _refuse("duplicate_objective", f"KPI {objective['kpi']} is listed twice.")
        seen.add(objective["kpi"])
    if not any(objective.get("weight", 1.0) > 0 for objective in objectives):
        return _refuse("zero_weights", "At least one weight must be greater than zero.")
    return None


def rank_versions(
    versions: list[dict],
    objectives: list[dict],
    *,
    weights_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Non-dominated set, per-version dominance evidence and weighted ranking over comparable versions."""
    refusal = _validate_objectives(objectives)
    if refusal is not None:
        return refusal
    source = weights_source if weights_source is not None else {"kind": "request"}
    objs = [{"kpi": o["kpi"], "sense": o["sense"], "weight": float(o.get("weight", 1.0))} for o in objectives]

    # Reference unit per KPI: the most common unit among versions holding a finite value (ties: sorted order).
    units: dict[str, str] = {}
    for obj in objs:
        counted = Counter(
            _unit_key((version["kpis"].get(obj["kpi"]) or {}).get("unit"))
            for version in versions
            if _finite((version["kpis"].get(obj["kpi"]) or {}).get("value")) is not None
        )
        if counted:
            units[obj["kpi"]] = sorted(counted.items(), key=lambda item: (-item[1], item[0]))[0][0]

    comparable: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for version in sorted(versions, key=lambda v: (v["label"], v["id"])):
        missing = []
        values: dict[str, float] = {}
        for obj in objs:
            entry = version["kpis"].get(obj["kpi"]) or {}
            value = _finite(entry.get("value"))
            if value is None:
                missing.append({"kpi": obj["kpi"], "reason": "missing"})
            elif _unit_key(entry.get("unit")) != units[obj["kpi"]]:
                missing.append({"kpi": obj["kpi"], "reason": "unit_mismatch",
                                "unit": _unit_label(_unit_key(entry.get("unit"))),
                                "expected_unit": _unit_label(units[obj["kpi"]])})
            else:
                values[obj["kpi"]] = value
        if missing:
            incomplete.append({"id": version["id"], "label": version["label"], "missing": missing})
        else:
            comparable.append({"id": version["id"], "label": version["label"], "values": values})

    if len(comparable) < 2:
        return _refuse("too_few_comparable_versions",
                       f"Only {len(comparable)} version(s) hold a comparable value for every chosen KPI; "
                       "at least 2 are needed." + (f" {len(incomplete)} lack a KPI or use a different unit."
                                                     if incomplete else ""))

    vectors = {
        index: tuple(row["values"][o["kpi"]] * (1 if o["sense"] == "minimize" else -1) for o in objs)
        for index, row in enumerate(comparable)
    }
    front = non_dominated(vectors)

    bounds = {o["kpi"]: (min(r["values"][o["kpi"]] for r in comparable),
                         max(r["values"][o["kpi"]] for r in comparable)) for o in objs}
    total_weight = sum(o["weight"] for o in objs)

    def score(row: dict[str, Any]) -> float:
        acc = 0.0
        for o in objs:
            low, high = bounds[o["kpi"]]
            if high == low:
                norm = 0.5
            else:
                norm = (row["values"][o["kpi"]] - low) / (high - low)
                if o["sense"] == "minimize":
                    norm = 1.0 - norm
            acc += o["weight"] * norm
        return acc / total_weight

    rows = []
    for index, row in enumerate(comparable):
        ranked: dict[str, Any] = {
            "id": row["id"], "label": row["label"], "on_front": index in front,
            "score": score(row), "values": row["values"], "dominated_by": [], "beaten_by": None,
        }
        if index not in front:
            dominators = [other for other, vec in vectors.items() if other != index
                          and all(a <= b for a, b in zip(vec, vectors[index], strict=True))
                          and any(a < b for a, b in zip(vec, vectors[index], strict=True))]
            ranked["dominated_by"] = [{"id": comparable[d]["id"], "label": comparable[d]["label"]} for d in dominators]
            first = comparable[dominators[0]]  # comparable is sorted by label, then id
            ranked["beaten_by"] = {
                "id": first["id"], "label": first["label"],
                "differences": [
                    {"kpi": o["kpi"], "unit": _unit_label(units[o["kpi"]]), "sense": o["sense"],
                     "value": row["values"][o["kpi"]], "better_value": first["values"][o["kpi"]],
                     "difference": first["values"][o["kpi"]] - row["values"][o["kpi"]],
                     "better_is_strict": (first["values"][o["kpi"]] != row["values"][o["kpi"]])}
                    for o in objs
                ],
            }
        rows.append(ranked)
    rows.sort(key=lambda r: (not r["on_front"], -r["score"], r["label"], r["id"]))

    front_labels = [r["label"] for r in rows if r["on_front"]]
    if source.get("kind") == "stored":
        best_phrase = f"Best by your saved weights (rev {source['revision']}): {rows[0]['label']}."
    else:
        best_phrase = f"Best by the weights in this request: {rows[0]['label']}."
    message = f"{len(front_labels)} of {len(rows)} versions are on the front: {', '.join(front_labels)}. {best_phrase}"
    if incomplete:
        message += f" {len(incomplete)} version{'s' if len(incomplete) != 1 else ''} lack a KPI."
    return {
        "status": "ok",
        "message": message,
        "objectives": objs,
        "weights_source": source,
        "units": {kpi: _unit_label(unit) for kpi, unit in units.items()},
        "front": [r["id"] for r in rows if r["on_front"]],
        "ranking": rows,
        "incomplete": incomplete,
    }


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    return _parse_float(value)


def _version_kpis(connection: sqlite3.Connection, workspace_id: str) -> tuple[dict[str, dict], bool | None]:
    kpis: dict[str, dict] = {}
    for name, row in _collect_simulation_results(connection, workspace_id).items():
        kpis[name] = {"value": _parse_float(row["value_text"]), "unit": row["unit"]}
    cost_complete: bool | None = None
    try:
        economics = get_workspace_economics_response(connection, workspace_id)
    except (HTTPException, OSError, ValueError):
        return kpis, None
    evaluation = economics.evaluation
    has_items = bool(economics.model.capex_items or economics.model.opex_items)
    if evaluation.total_annualized_cost > 0 or has_items:
        kpis[COST_KPI] = {"value": evaluation.total_annualized_cost, "unit": f"{evaluation.currency}/yr"}
        cost_complete = evaluation.is_complete
    return kpis, cost_complete


def pareto_for_project(
    connection: sqlite3.Connection,
    project_id: str,
    version_ids: list[str] | None,
    objectives: list[dict] | None,
) -> dict[str, Any]:
    """Collect each version's KPIs and rank them; raises 404 for an unknown project or foreign version."""
    project = connection.execute(
        "SELECT id FROM workspaces WHERE id = ? AND status != 'design_version'", (project_id,)
    ).fetchone()
    if project is None:
        raise HTTPException(404, detail="Project not found.")
    if version_ids is None:
        rows = connection.execute(
            "SELECT id, label, data_workspace_id FROM design_project_versions WHERE project_id = ? "
            "ORDER BY created_at, id", (project_id,)).fetchall()
    else:
        rows = []
        for version_id in dict.fromkeys(version_ids):
            row = connection.execute(
                "SELECT id, label, data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
                (version_id, project_id)).fetchone()
            if row is None:
                raise HTTPException(404, detail="Design version not found in this project.")
            rows.append(row)

    versions: list[dict] = []
    cost_complete: dict[str, bool] = {}
    if len(rows) <= MAX_VERSIONS:
        for row in rows:
            kpis, complete = _version_kpis(connection, row["data_workspace_id"])
            versions.append({"id": row["id"], "label": row["label"], "kpis": kpis})
            if complete is not None:
                cost_complete[row["id"]] = complete

    units_by_kpi: dict[str, Counter] = {}
    for version in versions:
        for name, entry in version["kpis"].items():
            if entry["value"] is not None:
                units_by_kpi.setdefault(name, Counter())[_unit_key(entry["unit"])] += 1
    available = [
        {"name": name, "unit": _unit_label(sorted(c.items(), key=lambda i: (-i[1], i[0]))[0][0]),
         "units": sorted(_unit_label(u) for u in c), "versions": sum(c.values())}
        for name, c in sorted(units_by_kpi.items())
    ]

    if len(rows) > MAX_VERSIONS:
        result = _refuse("too_many_versions", f"At most {MAX_VERSIONS} versions can be compared at once.")
    elif not objectives:
        try:
            saved = kpi_preferences.current(project_id, connection=connection)
        except kpi_preferences.DesignProjectNotFoundError:
            saved = None
        if saved is not None:
            result = rank_versions(
                versions,
                [objective.model_dump() for objective in saved.objectives],
                weights_source={"kind": "stored", "revision": saved.revision},
            )
        else:
            result = _refuse(
                "no_objectives",
                "No KPI preferences are saved for this project and no objectives were given; "
                "choose KPIs or save preferences first.",
            )
    else:
        result = rank_versions(versions, objectives, weights_source={"kind": "request"})
    result["available_kpis"] = available
    result["cost_complete"] = cost_complete
    result["version_count"] = len(rows)
    return result
