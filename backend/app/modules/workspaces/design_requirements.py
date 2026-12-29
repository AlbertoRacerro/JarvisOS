"""Requirements set on a calculated number, checked against the newest calculation (process, flow, structure, costs).

Nothing here decides a requirement: the engineer picks a number a simulation produced and says what it must respect.
Requirements belong to the project, so every design version is read against the same ones; the numbers belong to the
version that is open. Rows live in the project's ``requirements`` table like every other requirement.
"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pint.errors import PintError
from pydantic import BaseModel, ConfigDict, Field

from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.freecad_fem import service as fem_service
from app.modules.bluecad.freecad_fem.execution import FemExecutionError
from app.modules.economics.service import get_workspace_economics_response
from app.modules.modeling.models import RequirementCreate
from app.modules.modeling.project_knowledge_owner import (
    create_requirement_in_transaction,
    save_result_requirement_in_transaction,
)
from app.modules.process_kernel.errors import ProcessKernelError
from app.modules.process_kernel.units import parse_unit_token, unit_registry
from app.modules.process_stack import draft, results_view
from app.modules.workspaces.design_generic_cfd import _list_generic_cfd_runs_internal

router = APIRouter(prefix="/workspaces/{project_id}/design-versions/{version_id}/requirements", tags=["design"])

RULE = "result-number.v1"
Verdict = Literal["met", "at_limit", "violated", "no_result", "unit_mismatch"]
STREAM_LABELS = {"temperature": "Temperatura", "pressure": "Pressione", "mass_flow": "Portata in massa",
                 "volumetric_flow": "Portata volumetrica", "vapor_fraction": "Frazione vapore"}
# How DWSIM and the Jarvis units name their results, in the words the pages use.
UNIT_LABELS = {"head": "Prevalenza", "power": "Potenza", "power required": "Potenza", "efficiency": "Rendimento", "duty": "Potenza termica",
               "heat load": "Potenza termica", "npsh available": "NPSH disponibile", "available npsh": "NPSH disponibile",
               "pressure drop": "Perdita di carico", "delta p": "Salto di pressione", "pressure increase": "Salto di pressione",
               "temperature difference": "Salto di temperatura", "outlet temperature": "Temperatura in uscita",
               "outlet pressure": "Pressione in uscita", "velocity": "Velocità", "reynolds": "Reynolds", "volume": "Volume",
               "residence time": "Tempo di permanenza", "prop pu 8": "Velocità di rotazione", "temperature drop": "Calo di temperatura",
               "fittings loss": "Perdite nei raccordi", "friction loss": "Perdite per attrito", "height loss": "Perdita per dislivello",
               "friction factor": "Fattore di attrito", "reynolds number": "Reynolds", "actual flow coefficient": "Coefficiente di efflusso"}
KPI_LABELS = {"water_input": "Acqua in ingresso", "mass_balance_closure": "Chiusura del bilancio di massa"}


class DesignNumber(BaseModel):
    """One calculated number, named so that the same quantity is found again after the next calculation."""

    key: str
    source: Literal["process", "flow", "structure", "costs"]
    where: str
    label: str
    value: float
    unit: str
    component_id: str | None = None
    calculated_at: str | None = None
    stale: bool = False
    caution: str | None = None
    source_id: str | None = None
    source_draft_id: str | None = None
    converged: bool | None = None


class RequirementWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=300)
    operator: Literal["<=", ">="]
    limit: float
    unit: str = Field(max_length=60)
    margin_percent: float = Field(default=0, ge=0, le=90)
    reason: str = Field(default="", max_length=1000)


class RequirementCheck(BaseModel):
    id: str
    key: str
    source: str
    where: str
    label: str
    operator: Literal["<=", ">="]
    limit: float
    unit: str
    margin_percent: float
    reason: str
    verdict: Verdict
    value: float | None = None
    room_percent: float | None = None
    stale: bool = False
    caution: str | None = None
    calculated_at: str | None = None
    component_id: str | None = None
    set_from: dict[str, Any] | None = None
    updated_at: str


class DesignRequirements(BaseModel):
    numbers: list[DesignNumber]
    requirements: list[RequirementCheck]
    unreadable: list[str] = Field(default_factory=list)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _words(key: str) -> str:
    return key.replace("_", " ").strip().capitalize()


def _process_numbers(workspace_id: str, *, settle: bool = True) -> list[DesignNumber]:
    read_only = not settle
    draft_id = draft.latest_draft_id(workspace_id, read_only=read_only)
    if draft_id is None:
        return []
    directory = draft.draft_dir(workspace_id, draft_id, read_only=read_only)
    state = draft.projection(workspace_id, draft_id, read_only=read_only)["results"]
    runs = draft.list_runs(directory) if settle else draft.list_runs(directory, strict=True)
    run = next((item for item in runs if item.get("run_id") == state.get("run_id")), None)
    if run is None:
        return []
    document = draft.load_revision(directory, run["draft_revision"])["document"]
    view = results_view.build(run, document, workspace_id=workspace_id)
    common: dict[str, Any] = {"source": "process", "source_id": run.get("run_id"),
                              "source_draft_id": draft_id, "calculated_at": run.get("started_at"),
                              "stale": state["state"] != "current"}
    rows: list[DesignNumber] = []

    def add(key: str, where: str, label: str, item: Any) -> None:
        value = _finite(item.get("value")) if isinstance(item, dict) else None
        if value is not None and not any((row.where, row.label, row.value) == (where, label, value) for row in rows):
            rows.append(DesignNumber(key=key, where=where, label=label, value=value, unit=str(item.get("unit") or ""), **common))

    for kpi in view["kpis"]:
        add(f"process/kpi/{kpi['id']}", "Impianto", KPI_LABELS.get(kpi["id"]) or str(kpi["label"]), kpi)
    for tag, unit in sorted(view["units"].items()):
        for name, item in unit["quantities"].items():
            add(f"process/unit/{tag}/{name}", tag, UNIT_LABELS.get(name.replace("_", " ").lower()) or item.get("label") or _words(name), item)
    for tag, stream in sorted(view["streams"].items()):
        for name, label in STREAM_LABELS.items():
            add(f"process/stream/{tag}/{name}", tag, label, stream.get(name))
    return rows


def _flow_numbers(connection: sqlite3.Connection, workspace_id: str, components: list[dict[str, str]],
                  *, settle: bool = True) -> list[DesignNumber]:
    rows: list[DesignNumber] = []
    for component in components:
        templates = {row["regime"]: row["template_digest"] for row in connection.execute(
            "SELECT regime, template_digest FROM design_component_study_templates WHERE component_id = ?", (component["id"],))}
        runs = (case_runs.list_runs(workspace_id, component["id"], limit=50) if settle else
                case_runs.list_runs(workspace_id, component["id"], limit=None, settle=False))
        record = next((item for item in runs
                       if (item.get("measurement") or {}).get("status") == "measured"), None)
        if record is None:
            continue
        measured = record["measurement"]
        used, now = record.get("template_digest"), templates.get(measured.get("regime"))
        common: dict[str, Any] = {
            "source": "flow", "where": component["name"], "component_id": component["id"],
            "calculated_at": record.get("finished_at"), "stale": bool(used and now and used != now),
            "source_id": record.get("run_id"),
            "converged": record.get("residual_converged") if isinstance(record.get("residual_converged"), bool) else None,
            "caution": "residui non a convergenza" if record.get("residual_converged") is False else None}
        values = [("pressure_gradient", "Perdita di carico per metro", measured.get("pressure_gradient_pa_m"), "Pa/m"),
                  ("wall_shear", "Sforzo a parete", measured.get("wall_shear_pa"), "Pa")]
        try:
            length = case_runs.read_run_contract(workspace_id, component["id"], record["run_id"]).domain.length_m
            values.insert(0, ("pressure_drop", "Perdita di carico nel tratto", measured["pressure_gradient_pa_m"] * length, "Pa"))
        except (case_runs.CaseRunError, AttributeError, KeyError, TypeError):
            pass  # the drop per metre is still there
        rows.extend(DesignNumber(key=f"flow/{component['name']}/{name}", label=label, value=value, unit=unit, **common)
                    for name, label, raw, unit in values if (value := _finite(raw)) is not None)
    return rows


def _free_shape_numbers(project_id: str, version_id: str, components: list[dict[str, str]],
                        *, settle: bool = True) -> list[DesignNumber]:
    rows: list[DesignNumber] = []
    for component in components:
        runs = (_list_generic_cfd_runs_internal(project_id, version_id, component["id"]) if settle else
                _list_generic_cfd_runs_internal(project_id, version_id, component["id"], settle=False, limit=None))
        record = next((item for item in runs
                       if item.get("state") == "finished" and item.get("observables")), None)
        if record is None:
            continue
        seen = record["observables"]
        common: dict[str, Any] = {
            "source": "flow", "where": component["name"], "component_id": component["id"],
            "calculated_at": record.get("finished_at"), "stale": bool(record.get("stale")),
            "source_id": record.get("run_id"),
            "converged": record.get("residual_converged") if isinstance(record.get("residual_converged"), bool) else None,
            "caution": "residui non a convergenza" if record.get("residual_converged") is False else None}
        values = (("pressure_drop", "Perdita di carico, forma libera", seen.get("pressure_drop_pa"), "Pa"),
                  ("max_wall_shear", "Sforzo a parete massimo", seen.get("max_wall_shear_pa"), "Pa"),
                  ("force", "Forza sul corpo immerso", seen.get("solid_total_force_mag_n"), "N"),
                  ("outlet_temperature", "Temperatura in uscita", seen.get("outlet_temp_k"), "K"))
        rows.extend(DesignNumber(key=f"flow/{component['name']}/free/{name}", label=label, value=value, unit=unit, **common)
                    for name, label, raw, unit in values if (value := _finite(raw)) is not None)
    return rows


def _setup_changed(workspace_id: str, record: dict[str, Any]) -> bool:
    """Loads, supports or material of the same part were edited after this analysis started."""
    changed = fem_service.get_setup(workspace_id, record["file_sha256"]).get("updated_at")
    return bool(changed and record.get("created_at") and str(changed) > str(record["created_at"]))


def _structure_numbers(workspace_id: str, *, settle: bool = True) -> list[DesignNumber]:
    rows: list[DesignNumber] = []
    seen: set[str] = set()
    runs = (fem_service.list_runs(workspace_id) if settle else
            fem_service.list_runs(workspace_id, limit=None, settle=False))
    for summary in runs:
        if summary.get("status") != "completed" or not summary.get("verdict"):
            continue
        record = (fem_service.get_run(workspace_id, summary["run_id"]) if settle else
                  fem_service.get_run(workspace_id, summary["run_id"], settle=False))
        result = record.get("results") or {}
        name = str(record.get("object_name") or "Pezzo")
        if name in seen or not isinstance(result, dict):
            continue
        seen.add(name)
        try:
            stale = _setup_changed(workspace_id, record)
        except (FemExecutionError, OSError, ValueError, KeyError):
            stale = True  # the part this analysis was run on is no longer there
        common: dict[str, Any] = {"source": "structure", "where": name, "source_id": record.get("run_id"),
                                  "calculated_at": record.get("finished_at"), "stale": stale,
                                  "caution": None if summary["verdict"] == "pass" else "analisi con avvisi"}
        for key, label, raw, unit in (
            ("max_von_mises", "Tensione massima", (result.get("max_von_mises") or {}).get("value_mpa"), "MPa"),
            ("max_displacement", "Spostamento massimo", (result.get("max_displacement") or {}).get("value_mm"), "mm"),
            ("utilisation", "Tensione su snervamento", (result.get("utilisation") or {}).get("value"), "1"),
        ):
            if (value := _finite(raw)) is not None:
                rows.append(DesignNumber(key=f"structure/{name}/{key}", label=label, value=value, unit=unit, **common))
    return rows


def _cost_numbers(connection: sqlite3.Connection, workspace_id: str) -> list[DesignNumber]:
    response = get_workspace_economics_response(connection, workspace_id)
    if not (response.model.capex_items or response.model.opex_items):
        return []
    result = response.evaluation
    caution = None if result.is_complete else "voci di costo mancanti"
    values = (("capex", "Investimento con imprevisti", result.total_capex_with_contingency, result.currency),
              ("opex", "Costi operativi annui", result.total_annual_opex, f"{result.currency}/year"),
              ("annualized", "Costo annuo totale", result.total_annualized_cost, f"{result.currency}/year"),
              ("per_kg", "Costo per kg prodotto", result.cost_per_kg_dry_weight, f"{result.currency}/kg"))
    return [DesignNumber(key=f"costs/{key}", source="costs", where="Costi", label=label, value=value, unit=unit, caution=caution)
            for key, label, raw, unit in values if (value := _finite(raw)) is not None]


def collect_numbers(connection: sqlite3.Connection, project_id: str, version: sqlite3.Row,
                    *, settle: bool = True) -> tuple[list[DesignNumber], list[str]]:
    """Every number the newest calculations of a version hold; a source that cannot be read is named, not hidden."""
    workspace_id = version["data_workspace_id"]
    # Versions share requirements, and a copied version has new ids: a component is found again by its name, and
    # by its place among the namesakes when two carry the same one.
    components: list[dict[str, str]] = []
    seen: dict[str, int] = {}
    for row in connection.execute("SELECT id, name FROM design_components WHERE version_id = ? ORDER BY created_at, id", (version["id"],)):
        seen[row["name"]] = count = seen.get(row["name"], 0) + 1
        components.append({"id": row["id"], "name": row["name"] if count == 1 else f"{row['name']} ({count})"})
    rows: list[DesignNumber] = []
    unreadable: list[str] = []
    for name, read in (("Impianto", lambda: _process_numbers(workspace_id) if settle else
                        _process_numbers(workspace_id, settle=False)),
                       ("Fluido", lambda: _flow_numbers(connection, workspace_id, components) if settle else
                        _flow_numbers(connection, workspace_id, components, settle=False)),
                       ("Forme libere", lambda: _free_shape_numbers(project_id, version["id"], components) if settle else
                        _free_shape_numbers(project_id, version["id"], components, settle=False)),
                       ("Strutture", lambda: _structure_numbers(workspace_id) if settle else
                        _structure_numbers(workspace_id, settle=False)),
                       ("Costi", lambda: _cost_numbers(connection, workspace_id))):
        try:
            rows.extend(read())
        except (draft.DraftError, case_runs.CaseRunError, FemExecutionError, HTTPException, sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError):
            unreadable.append(name)
    return rows, unreadable


def _is_difference(key: str) -> bool:
    return any(word in key.lower() for word in ("temperature difference", "temperature drop", "temperature increase"))


def _converted(value: float, unit: str, target: str, difference: bool = False) -> float | None:
    if unit == target:
        return value
    try:
        registry = unit_registry()
        source, wanted = parse_unit_token(unit), parse_unit_token(target)
        if difference:  # 10 °C of difference are 10 K, not 283
            return (registry.Quantity(value, source).to(wanted) - registry.Quantity(0.0, source).to(wanted)).magnitude
        return float(registry.Quantity(value, parse_unit_token(unit)).to(parse_unit_token(target)).magnitude)
    except (ProcessKernelError, PintError, ValueError, TypeError, AssertionError):
        return None


def judge(value: float, operator: str, limit: float, margin_percent: float) -> tuple[Verdict, float | None]:
    """The verdict and the room left, as a percentage of the limit (negative when it is broken)."""
    room = limit - value if operator == "<=" else value - limit
    percent = room / abs(limit) * 100 if limit else None
    if room < 0:
        return "violated", percent
    return ("at_limit" if room < abs(limit) * margin_percent / 100 * (1 - 1e-9) else "met"), percent


def _origin(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["origin_json"] or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _check(row: sqlite3.Row, numbers: dict[str, DesignNumber]) -> RequirementCheck:
    origin, key = _origin(row), str(row["criterion_output_name"])
    limit, unit = float(row["criterion_expected_value"]), str(row["criterion_expected_unit"] or "")
    margin = float(row["margin_percent"] or 0)
    found = numbers.get(key)
    base: dict[str, Any] = {
        "id": row["id"], "key": key, "source": key.split("/", 1)[0], "where": origin.get("where") or "", "limit": limit, "unit": unit,
        "label": origin.get("label") or row["statement"], "operator": row["criterion_operator"], "margin_percent": margin,
        "reason": row["rationale"] or "", "updated_at": row["updated_at"],
        "set_from": {name: origin[name] for name in ("value", "unit", "calculated_at") if name in origin} or None}
    if found is None:
        return RequirementCheck(**base, verdict="no_result")
    base |= {"where": found.where, "label": found.label, "stale": found.stale, "caution": found.caution,
             "calculated_at": found.calculated_at, "component_id": found.component_id}
    value = _converted(found.value, found.unit, unit, _is_difference(key))
    if value is None:
        return RequirementCheck(**base, verdict="unit_mismatch")
    verdict, room = judge(value, row["criterion_operator"], limit, margin)
    return RequirementCheck(**base, verdict=verdict, value=value, room_percent=room)


def _version(connection: sqlite3.Connection, project_id: str, version_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT id, data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
                             (version_id, project_id)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "design_version_not_found", "message": "Questa versione del progetto non esiste."})
    return row


def read(connection: sqlite3.Connection, project_id: str, version_id: str, *, settle: bool = True) -> DesignRequirements:
    version = _version(connection, project_id, version_id)
    numbers, unreadable = (collect_numbers(connection, project_id, version) if settle else
                           collect_numbers(connection, project_id, version, settle=False))
    by_key = {item.key: item for item in numbers}
    order = {"violated": 0, "at_limit": 1, "unit_mismatch": 2, "no_result": 3, "met": 4}
    rows = connection.execute("SELECT * FROM requirements WHERE workspace_id = ? AND criterion_rule_version = ? AND status != 'retired' "
                              "ORDER BY created_at, id", (project_id, RULE)).fetchall()
    checks = sorted((_check(row, by_key) for row in rows),
                    key=lambda item: order[item.verdict])
    return DesignRequirements(numbers=numbers, requirements=checks, unreadable=unreadable)


SIGN = {"<=": "al massimo", ">=": "almeno"}


def _statement(number: DesignNumber, payload: RequirementWrite) -> str:
    return f"{number.where}: {number.label.lower()} {SIGN[payload.operator]} {payload.limit:.10g} {payload.unit}".strip()


def _write_target(connection: sqlite3.Connection, project_id: str, version_id: str, payload: RequirementWrite) -> DesignNumber:
    numbers, _ = collect_numbers(connection, project_id, _version(connection, project_id, version_id))
    number = next((item for item in numbers if item.key == payload.key), None)
    if number is None:
        raise HTTPException(409, detail={"code": "number_not_calculated",
                                         "message": "Questo numero non è ancora stato calcolato: un requisito si imposta su un risultato."})
    return check_target(number, payload)


def check_target(number: DesignNumber, payload: RequirementWrite) -> DesignNumber:
    if not math.isfinite(payload.limit):
        raise HTTPException(422, detail={"code": "limit_invalid", "message": "Il limite deve essere un numero."})
    if _converted(number.value, number.unit, payload.unit, _is_difference(number.key)) is None:
        raise HTTPException(422, detail={"code": "unit_mismatch", "message": f"«{payload.unit}» non misura la stessa cosa di «{number.unit}»."})
    return number


def _requirement(connection: sqlite3.Connection, project_id: str, requirement_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM requirements WHERE id = ? AND workspace_id = ? AND criterion_rule_version = ?",
                             (requirement_id, project_id, RULE)).fetchone()
    if row is None:
        raise HTTPException(404, detail={"code": "requirement_not_found", "message": "Questo requisito non esiste."})
    return row


def _columns(number: DesignNumber, payload: RequirementWrite) -> dict[str, Any]:
    return {"margin_percent": payload.margin_percent, "origin_json": json.dumps(
        {"where": number.where, "label": number.label, "value": number.value, "unit": number.unit, "calculated_at": number.calculated_at},
        ensure_ascii=False)}


def find_number(numbers: list[DesignNumber], text: str) -> DesignNumber:
    """The one calculated number that the words (place and quantity, or its exact key) name; otherwise say what to write."""
    if not numbers:
        raise LookupError("Nothing has been calculated yet: a requirement is set on a calculated result.")
    wanted = text.strip().casefold()
    found = [item for item in numbers if item.key.casefold() == wanted] or [
        item for item in numbers if all(word in f"{item.where} {item.label} {item.key}".casefold() for word in wanted.split())]
    if len(found) == 1:
        return found[0]
    names = "; ".join(f"{item.where} · {item.label} [{item.key}]" for item in (found or numbers)[:8])
    raise LookupError(f"{'Several results match' if found else 'No calculated result matches'} \"{text.strip()[:80]}\": write `number` as "
                      f"the place and the quantity (for instance \"P-101 pressure drop\") or one exact key. {'Matches' if found else 'Calculated'}: {names}")


def active_version(connection: sqlite3.Connection, project_id: str) -> sqlite3.Row | None:
    return connection.execute("SELECT id, data_workspace_id FROM design_project_versions WHERE project_id = ? AND active = 1",
                              (project_id,)).fetchone()


def create_in_transaction(connection: sqlite3.Connection, project_id: str, number: DesignNumber, payload: RequirementWrite) -> sqlite3.Row:
    row = create_requirement_in_transaction(connection, project_id, RequirementCreate(
        statement=_statement(number, payload), rationale=payload.reason or None, status="active", basis_kind="acceptance_criterion",
        criterion_output_name=number.key, criterion_operator=payload.operator, criterion_expected_value=repr(payload.limit),
        criterion_expected_unit=payload.unit, criterion_rule_version=RULE))
    return save_result_requirement_in_transaction(connection, project_id, row["id"], _columns(number, payload), "RequirementSetOnResult")


def change_in_transaction(connection: sqlite3.Connection, project_id: str, row: sqlite3.Row, number: DesignNumber,
                          payload: RequirementWrite) -> sqlite3.Row:
    return save_result_requirement_in_transaction(connection, project_id, row["id"], {
        "statement": _statement(number, payload), "rationale": payload.reason or None, "criterion_output_name": number.key,
        "criterion_operator": payload.operator, "criterion_expected_value": repr(payload.limit),
        "criterion_expected_unit": payload.unit, **_columns(number, payload)}, "RequirementUpdated")


def same_key(connection: sqlite3.Connection, project_id: str, key: str) -> sqlite3.Row | None:
    """The live requirement already set on this number, if any."""
    return connection.execute("SELECT * FROM requirements WHERE workspace_id = ? AND criterion_rule_version = ? AND status != 'retired' "
                              "AND criterion_output_name = ? ORDER BY created_at, id LIMIT 1", (project_id, RULE, key)).fetchone()


@router.get("", response_model=DesignRequirements)
def read_requirements(project_id: str, version_id: str) -> DesignRequirements:
    with open_sqlite_connection(read_only=True) as connection:
        return read(connection, project_id, version_id)


@router.post("", response_model=DesignRequirements, status_code=201)
def add_requirement(project_id: str, version_id: str, payload: RequirementWrite) -> DesignRequirements:
    with open_sqlite_connection() as connection:
        create_in_transaction(connection, project_id, _write_target(connection, project_id, version_id, payload), payload)
        connection.commit()
        return read(connection, project_id, version_id)


@router.put("/{requirement_id}", response_model=DesignRequirements)
def change_requirement(project_id: str, version_id: str, requirement_id: str, payload: RequirementWrite) -> DesignRequirements:
    with open_sqlite_connection() as connection:
        row = _requirement(connection, project_id, requirement_id)
        change_in_transaction(connection, project_id, row, _write_target(connection, project_id, version_id, payload), payload)
        connection.commit()
        return read(connection, project_id, version_id)


@router.put("/{requirement_id}/active/{active}", response_model=DesignRequirements)
def set_requirement_active(project_id: str, version_id: str, requirement_id: str, active: bool) -> DesignRequirements:
    """Remove a requirement, or bring it back: nothing is deleted."""
    with open_sqlite_connection() as connection:
        row = _requirement(connection, project_id, requirement_id)
        save_result_requirement_in_transaction(connection, project_id, row["id"], {"status": "active" if active else "retired"},
                                               "RequirementRestored" if active else "RequirementRetired")
        connection.commit()
        return read(connection, project_id, version_id)


CHAT_ROWS = 12
CHAT_VERDICTS = {"met": "met", "at_limit": "met but inside its margin", "violated": "VIOLATED", "no_result": "no result to check yet",
                 "unit_mismatch": "result now in another unit, not checked"}


def describe(connection: sqlite3.Connection, project_id: str) -> str:
    """What the chat starts from: the project's requirements against the active version's newest results."""
    version = connection.execute("SELECT id, label FROM design_project_versions WHERE project_id = ? AND active = 1", (project_id,)).fetchone()
    if version is None:
        return ""
    data = read(connection, project_id, version["id"])
    outdated = sorted({f"{item.where} ({item.source})" for item in data.numbers if item.stale})
    lines = [f"Requirements the user set, checked on version {version['label']} (they are the user's: never invent or loosen one):"]
    if outdated:
        lines.insert(0, f"Results older than the design, to calculate again: {', '.join(outdated[:12])}.")
    for row in data.requirements[:CHAT_ROWS]:
        value = "" if row.value is None else f"; now {row.value:.4g} {row.unit}"
        room = "" if row.room_percent is None else f", room {row.room_percent:.0f}% of the limit"
        lines.append(f"- {row.where} · {row.label} {row.operator} {row.limit:.10g} {row.unit}, margin {row.margin_percent:g}%: "
                     f"{CHAT_VERDICTS[row.verdict]}{value}{room}{'; result older than the design' if row.stale else ''}"
                     f"{f'; {row.caution}' if row.caution else ''}{f'; why: {row.reason[:160]}' if row.reason else ''}")
    if len(data.requirements) > CHAT_ROWS:
        lines.append(f"- and {len(data.requirements) - CHAT_ROWS} more on the page")
    if not data.requirements:
        lines.append("- none yet; they are set on the page (button Requisiti) from a calculated result")
    return "\n".join(lines) + "\n"
