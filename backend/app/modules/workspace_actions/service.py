"""Governed Process and BLUECAD actions with durable outcomes."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.bio_models import service as bio_models
from app.modules.bluecad.ledger import get_candidate
from app.modules.bluecad.spec import SUPPORTED_PART_KINDS, canonicalize_geometry_spec
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import (
    QUANTITY_UNITS,
    STREAM_SPECS,
    AddStream,
    AddUnit,
    Delete,
    Disconnect,
    DraftOp,
    DraftQuantity,
    GroupPort,
    KineticReaction,
    Move,
    QuantitySource,
    Rename,
    SetOrientation,
    SetQuantityLimits,
    SetReactorReaction,
    SetStreamCulture,
    SetStreamSpec,
    SetThermo,
    SetUnitParams,
    UnitHydraulicsPin,
    UnitModelPin,
    spec_for,
)
from app.modules.process_stack.draft_models import Connect as DraftConnect
from app.modules.process_stack.draft_models import DuplicateGroup as DraftDuplicateGroup
from app.modules.process_stack.draft_models import GroupUnits as DraftGroupUnits
from app.modules.process_stack.draft_models import (
    SetUnitHydraulics as DraftSetUnitHydraulics,
)
from app.modules.process_stack.draft_models import (
    SetUnitModel as DraftSetUnitModel,
)
from app.modules.process_stack.draft_models import UngroupUnits as DraftUngroupUnits
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    BluecadAction,
    ChangeLine,
    DecisionRecordAction,
    DevelopmentRecordAction,
    FetchEnvironmentProfile,
    InsertUnitAfter,
    LocalFileAction,
    MemoryAction,
    ProcessAction,
    Quantity,
    QueueAction,
    SetCfdStudyTemplate,
    SetKpiPreferences,
    ShellExecAction,
    StudioDraftAction,
    SurfaceBrief,
    SurfaceRef,
)
from app.modules.workspace_actions.models import (
    AddUnit as NewUnit,
)


class ActionError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: object) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value).encode()).hexdigest()


def _find_draft(workspace_id: str, revision: str | None = None, draft_id: str | None = None) -> tuple[str, dict] | None:
    matches = []
    for item in draft.list_drafts(workspace_id):
        if draft_id and item["draft_id"] != draft_id:
            continue
        if revision is None or item["revision"] == revision:
            record = draft.load_revision(draft.draft_dir(workspace_id, item["draft_id"]), item["revision"])
            matches.append((item["draft_id"], record))
    return matches[0] if len(matches) == 1 else None


NEW_FLOWSHEET = "new"  # the base revision of a project that has no flowsheet yet


def _first_flowsheet(workspace_id: str) -> tuple[str, dict] | None:
    """The blank sheet a first flowsheet starts from; None when the project got one in the meantime."""
    return None if draft.list_drafts(workspace_id) else ("", {"document": draft.empty_document("Process draft")})


def _open_first_flowsheet(workspace_id: str, request: ActionRequest) -> ActionRequest:
    """Only once the edits are known to be good and agreed to: nothing else leaves an empty flowsheet behind."""
    created = draft.create_draft(workspace_id, "Process draft")
    return request.model_copy(update={"base_revision": str(created["revision"]), "draft_id": str(created["draft_id"])})


class ConfirmedProcessPrewriteError(ValueError):
    """The confirmed topology did not change a Process draft."""


class ConfirmedProcessMutationError(RuntimeError):
    """The Process head may have changed; require inspection before retry."""


def submit_confirmed_process(workspace_id: str, request: ActionRequest, origin: ActionOrigin,
                             reservation: str) -> dict[str, str]:
    """Apply a confirmed topology under the Process owner's workspace lock.

    The lock spans the first-flowsheet check, operation compilation, creation and
    patch. A competing conversation therefore sees the new head before writing.
    """
    from app.modules.ai.paper_sketch import PaperSketchError, confirmed_process_request

    try:
        confirmed = confirmed_process_request(workspace_id, origin.thread_id, origin.interaction_id, reservation)
    except PaperSketchError as exc:
        raise ConfirmedProcessPrewriteError(str(exc)) from exc
    if origin.model != "paper-sketch-confirmed" or request != confirmed:
        raise ConfirmedProcessPrewriteError("Process actions differ from the confirmed topology")
    from app.modules.process_stack.editor import _lock

    root = draft.drafts_root(workspace_id)
    with _lock(root, lock_file=root.parent / ".drafts.writer.lock"):
        first = request.base_revision == NEW_FLOWSHEET
        found = _first_flowsheet(workspace_id) if first else _find_draft(
            workspace_id, revision=request.base_revision, draft_id=request.draft_id)
        if found is None:
            raise ConfirmedProcessPrewriteError("Process base revision changed; refresh the Process brief")
        draft_id, record = found
        try:
            ops, changes = _process_ops(record["document"], request, workspace_id, draft_id)
            draft.apply_ops(record["document"], ops)
        except Exception as exc:
            raise ConfirmedProcessPrewriteError(str(exc)) from exc
        created_id: str | None = None
        if first:
            created_id = str(uuid4())
            draft_id = created_id
            try:
                created = draft._create_draft_locked(workspace_id, "Process draft", created_id)
            except Exception as exc:
                directory = draft.drafts_root(workspace_id) / created_id
                if not (directory / "head.json").exists() and not any(
                    (directory / "revisions").glob("*.json")
                ):
                    raise ConfirmedProcessPrewriteError(str(exc)) from exc
                # The initial revision may be durable even when its projection fails.
                raise ConfirmedProcessMutationError(str(exc)) from exc
            base_revision = str(created["revision"])
        else:
            base_revision = str(request.base_revision)
        try:
            updated = draft.patch(
                workspace_id, draft_id, base_revision, ops, actor=_actor(origin),
                provenance={"action_request_digest": _digest(request.model_dump(mode="json"))},
            )
        except Exception as exc:
            if created_id is not None:
                # A published draft may already contain another edit. Never remove it.
                raise ConfirmedProcessMutationError(str(exc)) from exc
            try:
                changed = any(item["draft_id"] == draft_id and item["revision"] != base_revision
                              for item in draft.list_drafts(workspace_id))
            except Exception as inspection_error:
                raise ConfirmedProcessMutationError(str(exc)) from inspection_error
            if changed:
                raise ConfirmedProcessMutationError(str(exc)) from exc
            raise ConfirmedProcessPrewriteError(str(exc)) from exc
        try:
            result = _outcome(
                workspace_id, request, origin, "applied", "immediate",
                _action_summary(request, changes), changes=changes, draft_id=draft_id,
            )
            result.result_revision = str(updated["revision"])
            result.base_revision = base_revision
            result.undo_available = True
            _store(result, request, origin)
        except Exception as exc:
            raise ConfirmedProcessMutationError(str(exc)) from exc
        return {"draft_id": draft_id, "revision": str(updated["revision"])}


def flowsheet_catalogue() -> str:
    """What can be drawn and with which words: the names a request must use."""
    units = []
    for name, spec in draft.UNIT_REGISTRY.items():
        ways = "; ".join(f"mode {mode}: {', '.join(item.key for item in spec.params if mode in item.modes) or 'no value'}"
                         for mode in spec.modes)
        ports = (f" [in: {', '.join(spec.inlets)}; out: {', '.join(spec.outlets)}]"
                 if len(spec.inlets) > 1 or len(spec.outlets) > 1 else "")
        units.append(f"{name}{ports}{f' ({ways})' if ways else ''}")
    return (f"Unit types: {' | '.join(units)}.\nProperty packages: {', '.join(draft.PROPERTY_PACKAGES)}.\n"
            f"Compounds: {', '.join(draft.COMPOUNDS)}.\n"
            "A plant needs a fluid, units, connections, one feed for every free inlet (temperature, pressure, mass_flow or "
            "molar_flow, composition as mass fractions) and a product at every free outlet. A Pipe computes "
            "its own pressure loss from diameter, length, fittings and height; it needs inner_diameter and length.")


_NEW_FLOWSHEET_EXAMPLE = (
    '[{"op":"set_fluid","compounds":["Water"],"property_package":"Steam Tables (IAPWS-IF97)"},'
    '{"op":"add_unit","type":"Pump","tag":"P-1","values":{"outlet_pressure":{"value":3,"unit":"bar"}}},'
    '{"op":"add_unit","type":"Valve","tag":"V-1","values":{"pressure_drop":{"value":0.2,"unit":"bar"}}},'
    '{"op":"connect","from":"P-1","to":"V-1"},'
    '{"op":"add_feed","to":"P-1","tag":"FEED","values":{"temperature":{"value":25,"unit":"degC"},'
    '"pressure":{"value":1,"unit":"bar"},"mass_flow":{"value":100,"unit":"kg/h"}},"composition":{"Water":1}},'
    '{"op":"add_product","from":"V-1","tag":"OUT"}]')


def _new_flowsheet_brief(workspace_id: str, ref: SurfaceRef) -> SurfaceBrief:
    summary = "Process: no flowsheet yet"
    text = ("This project has no flowsheet. The first jarvis_process_act with base_revision \"new\" creates it. A whole "
            f"plant fits in one call, in order: {_NEW_FLOWSHEET_EXAMPLE}")
    actions = ["set_fluid", "add_unit", "connect", "add_feed", "add_product", "set_value"]
    payload = {"surface": "process", "workspace_id": workspace_id, "base_revision": NEW_FLOWSHEET, "text": text}
    return SurfaceBrief(surface="process", route_id=ref.route_id, workspace_id=workspace_id, base_revision=NEW_FLOWSHEET,
                        summary=summary, text=text, actions=actions, digest=_digest(payload))


def _brief_none(workspace_id: str, ref: SurfaceRef | None, summary: str) -> SurfaceBrief:
    route = ref.route_id if ref else "unknown"
    payload: dict[str, object] = {
        "surface": "none", "route_id": route, "workspace_id": workspace_id,
        "base_revision": None, "draft_id": None, "candidate_id": None, "selected": [],
        "summary": summary, "text": summary, "actions": [], "limits": [],
    }
    return SurfaceBrief(
        surface="none",
        route_id=route,
        workspace_id=workspace_id,
        summary=summary,
        text=summary,
        digest=_digest(payload),
    )


def _secret_like(*texts: str | None) -> bool:
    trigger = deterministic_floor_trigger("\n".join(text for text in texts if text))
    return bool(trigger and trigger[0] == "S4")


def _studio_brief(workspace_id: str, ref: SurfaceRef) -> SurfaceBrief:
    from app.modules.studio import service as studio

    model = None
    if ref.studio_model_id:
        try:
            model = studio.get(workspace_id, ref.studio_model_id)
        except studio.StudioError:
            return _brief_none(workspace_id, ref, "Selected Studio draft is unavailable in this workspace.")
        if model["status"] != "draft" or model["category"] not in {"calculation", "geometry", "process_unit"}:
            return _brief_none(workspace_id, ref, "Select an open calculation, geometry or process-unit draft.")
        if _secret_like(model["name"], model["engineering_question"]):
            # The name also travels in brief.selected and the Hermes read tool response.
            return _brief_none(workspace_id, ref, "Selected Studio draft contains secret-like content.")
    revision = studio.proposal_revision(model) if model else "new"
    summary = (f"Studio {model['category']} draft: {_safe_surface_label(model['name'], 'model')}"
               if model else "Studio: new calculation, geometry or steady process unit")
    text = ("Studio proposals create or update a draft only. The operator must review and click Apply, "
            "then separately Test and Publish. Python source is inert until Test. "
            "Use exactly one studio_draft action with mode create or update, category calculation, geometry or "
            "process_unit, name, engineering_question, contract, source defining main(inputs), and assumptions. "
            "Calculation contract: inputs and outputs. Geometry: inputs, build123d lengths in mm. "
            "Steady process unit: inlets, outlets, parameters, symbol, culture_generation; no energy balance.\n")
    selected: list[dict[str, object]] = []
    if model:
        contract = {key: model[key] for key in ("inputs", "outputs", "inlets", "outlets", "parameters",
                                               "symbol", "culture_generation") if key in model}
        source = model["source"]
        contract_text = _canonical(contract)
        if _secret_like(contract_text, source):
            contract_text, snippet = "[omitted: secret-like content]", "[omitted: secret-like content]"
        else:
            snippet = source[:2500]
            if len(source) > 2500:
                snippet += "\n[truncated; ask operator to edit large source in Studio]"
        # Only the proposal revision is shown: a model shown raw content hashes echoes them as base_revision.
        text += (f"Selected draft id={model['id']} category={model['category']} base_revision={revision} "
                 f"(copy exactly into jarvis_studio_act).\nContract: {contract_text[:1800]}\n"
                 f"Source: {snippet}\n")
        selected = [{"kind": "studio_model", "id": model["id"], "category": model["category"],
                     "name": model["name"]}]
    text = text[:6000]
    payload: dict[str, Any] = {"surface": "studio", "route_id": ref.route_id, "workspace_id": workspace_id,
               "base_revision": revision, "draft_id": model["id"] if model else None,
               "candidate_id": None, "selected": selected, "summary": summary, "text": text,
               "actions": ["studio_draft"], "limits": ["draft only", "explicit Apply", "no Test or Publish"]}
    return SurfaceBrief.model_validate({**payload, "digest": _digest(payload)})


def _requirements_text(connection: sqlite3.Connection, project_id: str) -> str:
    from app.modules.workspaces.design_requirements import describe

    try:
        return describe(connection, project_id)
    except Exception:  # the chat must open even when a stored result is damaged
        logging.getLogger(__name__).exception("Requirements not read for the chat")
        return "The project's requirements could not be read: say so if they matter for the answer.\n"


def _whole_lines(text: str, room: int) -> str:
    """As many whole lines as fit: half a requirement would say something else."""
    if len(text) <= room:
        return text
    return text[:room].rsplit("\n", 1)[0] + "\n" if "\n" in text[:max(room, 0)] else ""


def _versions_brief(workspace_id: str, ref: SurfaceRef) -> SurfaceBrief:
    from app.modules.workspaces import kpi_preferences
    from app.modules.workspaces.version_pareto import pareto_for_project

    from .open_component import SECTIONS, VARIANT_PLANT, open_component

    with open_sqlite_connection(read_only=True) as connection:
        try:
            project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
        except kpi_preferences.DesignProjectNotFoundError:
            return _brief_none(workspace_id, ref, "No Design project versions are available in this workspace.")
        curr = kpi_preferences.current(project_id, connection=connection)
        pareto_info = pareto_for_project(connection, project_id, None, [])
        opened = open_component(connection, project_id, ref.component_id, ref.stage)
        requirements = _requirements_text(connection, project_id)
    if ref.stage == VARIANT_PLANT:
        opened = "Impianto di una variante", ("On screen now: the plant of another design version. The chat cannot read or change it "
                                              "yet, only the first version's plant: say so if asked about it.\n")

    available_kpis = pareto_info.get("available_kpis") or []
    version_count = int(pareto_info.get("version_count") or 0)
    base_revision = str(curr.revision) if curr is not None else "none"
    summary = (
        f"Versions: {version_count} version(s) · KPI preferences rev {curr.revision}"
        if curr is not None
        else f"Versions: {version_count} version(s) · no saved KPI preferences"
    )
    selected: list[dict[str, object]] = []
    if curr is not None:
        selected = [
            {
                "kind": "kpi_preferences",
                "revision": curr.revision,
                "objectives": [item.model_dump() for item in curr.objectives],
                "note": _safe_surface_label(curr.note, "") if curr.note else None,
            }
        ]
        prefs_text = "; ".join(
            f"{item.kpi} ({item.sense}, weight {item.weight:g})" for item in curr.objectives
        )
        note_text = f" Note: {_safe_surface_label(curr.note, '')}." if curr.note else ""
        current_line = f"Current KPI preferences (rev {curr.revision}): {prefs_text}.{note_text}\n"
    else:
        current_line = "Current KPI preferences: none.\n"

    kpis_line = (
        ", ".join(f"{item['name']} ({item['unit']}, {item['versions']} version(s))" for item in available_kpis)
        or "none"
    )
    example_kpi = str(available_kpis[0]["name"]) if available_kpis else "annualized_cost"
    if opened:
        summary = opened[0] + (f" · {SECTIONS.get(ref.stage, ref.stage)}" if ref.stage else "")
    text = (
        f"Design project {project_id}; versions={version_count}; base_revision={base_revision} "
        "(copy exactly into jarvis_versions_act).\n"
        f"{current_line}"
        f"Available KPIs: {kpis_line}.\n"
        "Action JSON example: "
        f'{{"op":"set_kpi_preferences","objectives":[{{"kpi":{json.dumps(example_kpi)},"sense":"minimize","weight":2}}],'
        '"note":"optional short note"}.\n'
        "Limits: 1-8 objectives; sense is minimize or maximize; weights >= 0 with at least one > 0; "
        "no duplicate KPI names; note <= 200 chars without secrets or paths."
    )
    # The instructions always stay whole; the open component keeps at least what the requirements leave.
    room = BRIEF_TEXT_LIMIT - len(text)
    requirements = _whole_lines(requirements, min(2500, room))
    text = ((_whole_lines(opened[1], room - len(requirements)) if opened else "") + requirements + text)[:BRIEF_TEXT_LIMIT]
    actions = ["set_kpi_preferences"]
    limits = [
        "1-8 objectives; sense minimize or maximize; weights >= 0 with at least one > 0",
        "No duplicate KPI names; note <= 200 chars without secrets or paths",
    ]
    payload: dict[str, Any] = {
        "surface": "versions",
        "route_id": ref.route_id,
        "workspace_id": workspace_id,
        "base_revision": base_revision,
        "draft_id": None,
        "candidate_id": None,
        "selected": selected,
        "summary": summary,
        "text": text,
        "actions": actions,
        "limits": limits,
    }
    return SurfaceBrief.model_validate({**payload, "digest": _digest(payload)})


def _plant_requirements(workspace_id: str) -> str:
    """The same lines on the plant page, shorter: its brief also carries the whole action vocabulary."""
    with open_sqlite_connection(read_only=True) as connection:
        row = connection.execute("SELECT project_id FROM design_project_versions WHERE data_workspace_id = ? AND active = 1",
                                 (workspace_id,)).fetchone()
        text = _requirements_text(connection, row["project_id"]) if row else ""
    return _whole_lines(text, 900)


def surface_brief(workspace_id: str, ref: SurfaceRef | None) -> SurfaceBrief:
    if ref is None or ref.route_id not in {"design-process", "design-bluecad", "design-studio", "design-versions"}:
        return _brief_none(workspace_id, ref, "No engineering workspace surface is active.")
    if ref.route_id == "design-versions":
        return _versions_brief(workspace_id, ref)
    if ref.route_id == "design-studio":
        return _studio_brief(workspace_id, ref)
    if ref.route_id == "design-process":
        from app.modules.bio_models.forms import kinetics_explanation
        found = _find_draft(workspace_id, draft_id=ref.draft_id) if ref.draft_id else None
        if ref.draft_id and not found:
            return _brief_none(
                workspace_id,
                ref,
                "The referenced Process draft is unknown or belongs to another workspace; no surface object was selected.",
            )
        if not ref.draft_id:
            latest = draft.list_drafts(workspace_id)
            found = _find_draft(workspace_id, draft_id=latest[0]["draft_id"]) if latest else None
        if not found:
            return _new_flowsheet_brief(workspace_id, ref)
        draft_id, record = found
        document = record["document"]
        objects = list(document["objects"].values())
        by_tag = {item["tag"]: item for item in objects}
        selected = []
        ignored = False
        for selection in ref.process_selection:
            item = document["objects"].get(selection.id or "") if selection.id else None
            item = item or by_tag.get(selection.tag or "")
            if item is None or item["kind"] != selection.kind:
                ignored = True
                continue
            selected.append(_process_object_brief(item))
        projection = draft.projection(workspace_id, draft_id)
        summary = f"Process: {_safe_surface_label(document.get('name'), 'Process draft')} · revision {str(record['revision']).split(':', 1)[0]}"
        if selected:
            selected_object = selected[0]
            summary += f" · selected: {selected_object['kind'].capitalize()} {selected_object['tag']}"
        if ignored:
            summary += "; unknown or foreign selection ignored"
        selected_names = ", ".join(f"{item['type']} `{item['tag']}`" for item in selected)
        selected_stream = next((item for item in selected if item["kind"] == "stream"), None)
        selected_unit = next((item for item in selected if item["kind"] == "unit"), None)
        first_stream = next((item for item in objects if item["kind"] == "stream"), None)
        first_unit = next((item for item in objects if item["kind"] == "unit"), None)
        stream_tag = (selected_stream or first_stream or {"tag": "<stream tag from read>"})["tag"]
        unit_tag = (selected_unit or first_unit or {"tag": "<unit tag from read>"})["tag"]
        unit_tags = [item["tag"] for item in objects if item["kind"] == "unit"]
        next_unit_tag = next((f"P{index}" for index in range(1, len(unit_tags) + 2)
                              if f"P{index}" not in unit_tags), "<new tag>")
        selected_info = []
        if selected_unit:
            canonical_unit = document["objects"][selected_unit["id"]]
            declaration = spec_for(canonical_unit)
            selected_info.append(f"Selected unit owner: {declaration.owner}; culture rule: {declaration.culture_rule}.")
            if canonical_unit["type"] == "SpecifiedSeparator":
                recovery = float(canonical_unit.get("params", {}).get("biomass_recovery", {}).get("si", 0))
                factor = float(canonical_unit.get("params", {}).get("concentration_factor", {}).get("si", 0))
                selected_info.append(f"SpecifiedSeparator biomass recovery {recovery:g}%; concentration factor {factor:g}; "
                                     f"derived concentrate carrier split {recovery / factor if factor else 0:g}%.")
            if canonical_unit["type"] == "ShearExposure":
                opts = canonical_unit.get("options") or {}
                srcs = canonical_unit.get("setting_sources") or {}
                selected_info.append(
                    f"ShearExposure options: source_kind={opts.get('source_kind')}, "
                    f"geometry_family={opts.get('geometry_family')}, "
                    f"has_inserts={opts.get('has_inserts')}, "
                    f"returns_to_culture={opts.get('returns_to_culture')}; "
                    f"sources={json.dumps(srcs, sort_keys=True)}."
                )
        if selected_stream and selected_stream.get("culture") is not None:
            fields = "; ".join(
                f"{name} {value['value']} {value['unit']}"
                for name, value in sorted(selected_stream["culture"].items())
            )
            selected_info.append(f"Selected feed culture values: {fields}.")
        if document.get("groups"):
            group_parts = [
                f"{grp['name']} ({len(grp['members'])} units, {'collapsed' if grp.get('collapsed') else 'expanded'})"
                for grp in document["groups"].values()
            ]
            selected_info.append(f"Groups: {'; '.join(group_parts)}.")
        selected_context = ("\n".join(selected_info) + "\n") if selected_info else ""
        pbr_units = [item for item in objects if item["kind"] == "unit"
                     and spec_for(item).culture_rule == "pbr"]
        run_summary = "No mixed solve recorded."
        last_attempt = projection["results"].get("last_attempt")
        if last_attempt and last_attempt.get("run_id"):
            try:
                last_run = draft.get_run(workspace_id, draft_id, last_attempt["run_id"])
            except draft.DraftError:
                last_run = None
            mixed_solve = (last_run or {}).get("mixed_solve")
            if mixed_solve:
                history = mixed_solve.get("history") or []
                last_row = history[-1] if history else {}
                residual_text = (
                    "no finite value (null/value pattern mismatch)" if last_row.get("non_finite")
                    else last_row.get("max_normalized_residual", "none"))
                run_summary = (f"Last mixed run: {mixed_solve.get('status')}; reason {mixed_solve.get('reason', 'unknown')}; "
                               f"{len(history)} iterations; worst field {last_row.get('worst_field', 'none')}; "
                               f"max normalized residual {residual_text}.")
        else:
            last_run = None
        pbr_rows = _pbr_brief_rows(workspace_id, pbr_units, last_run)
        reaction_rows = _reaction_brief_rows(document, last_run)
        limit_checks: list[dict[str, Any]] = []
        run_result: dict[str, Any] | None = None
        if (
            projection["results"]["state"] == "current"
            and last_run is not None
            and last_run.get("action") == "run"
            and last_run.get("status") == "completed"
        ):
            run_result = draft.run_results(workspace_id, draft_id, last_run["run_id"])
            if (run_result.get("outcome") or {}).get("results_available") == "converged":
                limit_checks = run_result.get("limit_checks") or []
        before = (run_result or {}).get("previous")
        compared = (f"Against the run before: changed {_first(before['changes'], before['changes_count'], 6)}. "
                    f"Moved {_first(before['moved'], before['moved_count'], 8)}.\n") if before else ""
        shear_rows = _shear_brief_rows(workspace_id, draft_id, document, run_result)
        if shear_rows:
            selected_info.extend(shear_rows)
            selected_context = ("\n".join(selected_info) + "\n") if selected_info else ""
        limit_summary = ""
        if limit_checks:
            from app.modules.process_stack.quantity_limits import summarize_limit_checks

            counts = summarize_limit_checks(limit_checks)
            exceeded_labels = [
                f"{item.get('object_tag')}:{item.get('quantity')}"
                for item in limit_checks
                if item.get("verdict") == "exceeded"
            ][:3]
            exceeded_detail = f" ({', '.join(exceeded_labels)})" if exceeded_labels else ""
            limit_summary = (
                f"Quantity limits: {counts['exceeded']} exceeded{exceeded_detail}, "
                f"{counts['within']} within, {counts['missing']} missing, "
                f"{counts['not_evaluated']} not_evaluated.\n"
            )
        # Variable parts first; the fixed vocabulary tail is never cut, so the brief shrinks its lists to fit.
        tail = (
            "Action JSON examples (submit one or more objects in actions): "
            f'{{"op":"set_value","target":"{stream_tag}","property":"pressure","value":{{"value":2,"unit":"bar"}}}}; '
            f'{{"op":"set_unit_model","unit":"{unit_tag}","card":"model card name or id"}}; '
            f'{{"op":"set_unit_options","unit":"{unit_tag}","options":{{"source_kind":"cfd_pipe_run","returns_to_culture":true}}}}; '
            f'{{"op":"set_unit_hydraulics","unit":"{unit_tag}","reduced_model":"studio version id or null for the literature correlation"}}; '
            f'{{"op":"set_cfd_study_template","unit":"{unit_tag}","regime":"turbulent_rans","inlet":{{"mean_velocity_m_s":0.3}},'
            '"turbulence_model":"kOmegaSST","wall_treatment":"low_re_resolved","mesh_level":1}; '
            '{"op":"set_reaction","unit":"PFR_1","reaction_id":"r1","reaction":'
            '{"name":"Example","stoichiometry":{"Ethylene oxide":-1,"Water":-1,"Ethylene glycol":1},'
            '"base_reactant":"Ethylene oxide","phase":"Liquid","basis":"MolarConc",'
            '"rate_law":{"form":"monod","substrate":"Ethylene oxide",'
            '"v_max":{"value":5,"unit":"kmol/[m3.h]"},"k_s":{"value":2,"unit":"kmol/m3"}},'
            '"provenance":{"kind":"synthetic"}}}; '
            f'{{"op":"add_unit","type":"Pump","tag":"{next_unit_tag}","near":"{unit_tag}",'
            '"values":{"outlet_pressure":{"value":3,"unit":"bar"}}}; '
            f'{{"op":"add_feed","to":"{unit_tag}","tag":"FEED","values":{{"mass_flow":{{"value":100,"unit":"kg/h"}}}},'
            '"composition":{"Water":1}}; '
            f'{{"op":"add_product","from":"{unit_tag}","tag":"OUT"}}; '
            '{"op":"set_fluid","compounds":["Water"],"property_package":"Steam Tables (IAPWS-IF97)"}; '
            f'{{"op":"insert_unit_after","type":"Heater","after":"{unit_tag}","tag":"H-1",'
            '"values":{"outlet_temperature":{"value":30,"unit":"degC"}}}; '
            f'{{"op":"connect","from":"{unit_tag}","from_port":"outlet","to":"{next_unit_tag}","to_port":"inlet"}}; '
            f'{{"op":"disconnect","stream":"{stream_tag}"}}; '
            f'{{"op":"mirror","target":"{unit_tag}","axis":"horizontal"}}; '
            f'{{"op":"move","target":"{unit_tag}","dx":20,"dy":0}}; '
            f'{{"op":"rename","target":"{unit_tag}","new_tag":"{next_unit_tag}"}}; '
            f'{{"op":"delete","target":"{unit_tag}"}}; '
            f'{{"op":"group_units","name":"Train","members":["{unit_tag}"],"entry_unit":"{unit_tag}","exit_unit":"{unit_tag}"}}; '
            '{"op":"ungroup_units","group":"Train"}; '
            '{"op":"duplicate_group","target":"Train","mode":"parallel","copies":2}. '
            f'Example: {{"op":"set_value","target":"{unit_tag}","property":"concentration_factor",'
            '"value":{"value":20,"unit":"dimensionless"}}. '
            "A Photobioreactor (T1) needs a pinned model card (set_unit_model); the agent never edits or "
            "verifies parameter sets. set_unit_hydraulics pins a current CFD reduced model attached to the unit's "
            "Design component, or returns the unit to the literature correlation with reduced_model null. "
            "set_cfd_study_template (waits for Apply, must be the only action) records the CFD study inputs of the unit's linked "
            "Design component; the tube domain comes from its geometry, never from you, and nothing is recorded until Apply. "
            "Culture is feed-only and cannot pass through Flash, DistillationColumn or PFR. "
            "Mixed Recycles may be Jarvis tears; native Recycles inside mixed loops are refused. "
            "SpecifiedSeparator requires culture. For a non-convergence question, explain the recorded reason, "
            "iteration count, worst field and residual without proposing a change unless requested. "
            f"Kinetics: one typed reaction per PFR/CSTR; use a citation for literature provenance. {kinetics_explanation()} "
            "run=true in jarvis_process_act solves the flowsheet."
        )
        text = _fit_process_brief(
            header=(f"Process workspace {workspace_id}; draft {draft_id}; head revision {record['revision']}\n"
                    f"Results: {projection['results']['state']}\n{_plant_requirements(workspace_id)}"),
            objects=objects, document=document, selected_line=f"Selected: {selected_names or 'none'}\n",
            pbr_rows=pbr_rows, reaction_rows=reaction_rows, run_summary=run_summary,
            selected_context=selected_context, limit_summary=compared + limit_summary, tail=tail)
        bounded_text = text
        actions = ["set_value", "set_unit_model", "set_unit_options", "set_unit_hydraulics", "set_cfd_study_template", "set_reaction", "set_fluid", "add_unit", "add_feed", "add_product", "insert_unit_after", "connect", "disconnect", "mirror", "move", "rename", "delete", "group_units", "ungroup_units", "duplicate_group", "set_quantity_limits"]
        limits = [f"One typed reaction per reactor; {kinetics_explanation()}"]
        payload = {
            "surface": "process",
            "route_id": ref.route_id,
            "workspace_id": workspace_id,
            "base_revision": record["revision"],
            "draft_id": draft_id,
            "candidate_id": None,
            "selected": selected,
            "summary": summary,
            "text": bounded_text,
            "actions": actions,
            "limits": limits,
            "limit_checks": limit_checks,
        }
        return SurfaceBrief(
            surface="process",
            route_id=ref.route_id,
            workspace_id=workspace_id,
            base_revision=record["revision"],
            draft_id=draft_id,
            selected=selected,
            summary=summary,
            text=bounded_text,
            actions=actions,
            limits=limits,
            limit_checks=limit_checks,
            digest=_digest(payload),
        )

    candidate = get_candidate(workspace_id, ref.candidate_id) if ref.candidate_id else None
    if ref.candidate_id and candidate is None:
        return _brief_none(
            workspace_id,
            ref,
            "The referenced BLUECAD candidate is unknown or belongs to another workspace; no surface object was selected.",
        )
    if not ref.candidate_id:
        with open_sqlite_connection() as connection:
            row = connection.execute(
                "SELECT id FROM bluecad_candidates WHERE workspace_id=? AND status='valid' ORDER BY created_at DESC LIMIT 1",
                (workspace_id,),
            ).fetchone()
        candidate = get_candidate(workspace_id, str(row["id"])) if row else None
    if candidate is None or candidate.status != "valid" or not candidate.spec_artifact_id:
        return _brief_none(workspace_id, ref, "No valid BLUECAD candidate is available in this workspace.")
    spec = _load_candidate_spec(candidate.spec_artifact_id, workspace_id)
    part_by_id = {item["part_id"]: item for item in spec["parts"]}
    selected = [_bluecad_part_brief(part_by_id[item]) for item in ref.bluecad_part_ids if item in part_by_id]
    ignored = len(selected) != len(ref.bluecad_part_ids)
    summary = f"BLUECAD: {_safe_surface_label(candidate.brief_text, 'candidate')} · {len(spec['parts'])} part(s)"
    if selected:
        part = selected[0]
        summary += f" · selected: {part['part_id']} ({part['kind']})"
    if ignored:
        summary += "; unknown or foreign part selection ignored"
    display_parts = [_bluecad_part_brief(item) for item in spec["parts"][:20]]
    example_part = (selected[0] if selected else _bluecad_part_brief(spec["parts"][0]))["part_id"]
    text = (
        f"BLUECAD workspace {workspace_id}; candidate {candidate.id}; parts: "
        f"{json.dumps({'count': len(spec['parts']), 'items': display_parts}, separators=(',', ':'))}; selected: "
        f"{json.dumps(selected, separators=(',', ':'))}\nAction JSON examples: "
        f'{{"op":"duplicate_part","part":{json.dumps(example_part)},"placement":"beside","gap_mm":25}}; '
        f'{{"op":"set_part_param","part":{json.dumps(example_part)},"param":"length","value":2,"unit":"m"}}; '
        f'{{"op":"move_part","part":{json.dumps(example_part)},"dx":10,"dy":0,"dz":0,"unit":"mm"}}; '
        f'{{"op":"delete_part","part":{json.dumps(example_part)}}}.\n'
        f"Limits: supported part kinds {sorted(SUPPORTED_PART_KINDS)}; per-part supported parameters are listed above; "
        "base candidate is never modified; "
        "each action creates a child candidate."
    )
    bounded_text = text[:6000]
    actions = ["duplicate_part", "set_part_param", "move_part", "delete_part"]
    limits = [f"Supported GeometrySpec kinds: {', '.join(sorted(SUPPORTED_PART_KINDS))}",
              "base candidate is immutable; actions derive children"]
    payload = {
        "surface": "bluecad",
        "route_id": ref.route_id,
        "workspace_id": workspace_id,
        "base_revision": candidate.id,
        "draft_id": None,
        "candidate_id": candidate.id,
        "selected": selected,
        "summary": summary,
        "text": bounded_text,
        "actions": actions,
        "limits": limits,
    }
    return SurfaceBrief(
        surface="bluecad",
        route_id=ref.route_id,
        workspace_id=workspace_id,
        base_revision=candidate.id,
        candidate_id=candidate.id,
        selected=selected,
        summary=summary,
        text=bounded_text,
        actions=actions,
        limits=limits,
        digest=_digest(payload),
    )


BRIEF_TEXT_LIMIT = 6000  # SurfaceBrief.text max_length


def _owner_rows(objects: list[dict], *, compact: bool) -> str:
    """Registry-derived calculation owner of every unit (spec 170); grouped counts when space is tight."""
    units = [item for item in objects if item["kind"] == "unit"]
    if not compact:
        return "; ".join(f"{item['tag']}={spec_for(item).owner}" for item in units)
    counts: dict[str, int] = {}
    for item in units:
        owner = spec_for(item).owner
        counts[owner] = counts.get(owner, 0) + 1
    return "; ".join(f"{owner}: {count} unit(s)" for owner, count in sorted(counts.items()))


def _number(reported: dict, key: str, unit_fallback: str) -> str:
    row = reported.get(key)
    if not isinstance(row, dict):
        return "unknown"
    value = row.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "unknown"
    return f"{value:.4g} {row.get('units') or unit_fallback}"


def _verification_summary(workspace_id: str, card: dict) -> str:
    try:
        values = bio_models.get_set(workspace_id, card["parameter_set_id"])["values"]
    except Exception:  # noqa: BLE001 - a missing library record must not break the brief
        return "parameter set unavailable"
    if not values:
        return "parameter set has no values"
    counts: dict[str, int] = {}
    for value in values.values():
        state = str(value.get("state") or "candidate")
        counts[state] = counts.get(state, 0) + 1
    return "parameter values: " + ", ".join(f"{count} {state}" for state, count in sorted(counts.items()))


def _short_revision(revision: object) -> str:
    return f"revision {str(revision).removeprefix('r-')[:8]}" if revision else "revision unknown"


def _card_label(card: dict) -> str:
    return f"{card.get('name') or 'Unnamed card'} ({_short_revision(card.get('revision'))})"


def _pinned_card_label(workspace_id: str, pin: dict) -> str:
    """The currently pinned card by name and revision label; never a raw id."""
    if not pin:
        return "none"
    try:
        card = next((item for item in bio_models.list_cards(workspace_id) if item["id"] == pin.get("card_id")), None)
    except Exception:  # noqa: BLE001 - a broken library must not break the Apply card
        card = None
    if card is None:
        return f"Model card no longer in the library ({_short_revision(pin.get('card_revision'))})"
    return f"{card.get('name') or 'Unnamed card'} ({_short_revision(pin.get('card_revision'))})"


def _hydraulics_label(pin: dict | None) -> str:
    if not pin:
        return "literature correlation"
    return (f"CFD reduced model {_safe_surface_label(pin.get('reduced_model_version_id'), 'unknown')} "
            f"(studio version {_safe_surface_label(pin.get('studio_version_id'), 'unknown')})")


def _first(texts: list[str], count: int, shown: int) -> str:
    """The first ones, and how many are left out."""
    more = count - min(shown, len(texts))
    return ("; ".join(texts[:shown]) or "nothing") + (f"; and {more} more" if more else "")


def _pbr_brief_rows(workspace_id: str, pbr_units: list[dict], last_run: dict | None) -> list[str]:
    """One bounded line per Photobioreactor: pinned card, verification summary and the last run's outcome."""
    if not pbr_units:
        return []
    try:
        cards = {card["id"]: card for card in bio_models.list_cards(workspace_id)}
    except Exception:  # noqa: BLE001
        cards = {}
    rows = []
    for item in pbr_units[:6]:
        pin = item.get("model") or {}
        card = cards.get(pin.get("card_id"))
        if not pin:
            model = "no model card pinned"
        elif card is None:
            model = "the pinned model card is unavailable"
        else:
            newer = "; a newer card revision exists" if card["revision"] != pin.get("card_revision") else ""
            model = (f"model card \"{_safe_surface_label(card.get('name'), 'unnamed')}\" revision "
                     f"{pin.get('card_revision')}{newer}; N source assumed {card.get('n_source', 'unknown')}; "
                     f"{_verification_summary(workspace_id, card)}")
        row = f"{item['tag']} (Photobioreactor): {model}; hydraulics {_hydraulics_label(item.get('hydraulics_model'))}."
        if last_run is None:
            row += " No run recorded."
        else:
            result = (last_run.get("units") or {}).get(item["tag"])
            status = last_run.get("status")
            if not isinstance(result, dict):
                solve = last_run.get("mixed_solve") or {}
                errors = solve.get("errors")
                ours = solve.get("failed_segment") == item["tag"] or item["tag"] in (solve.get("failed_units") or [])
                if ours and isinstance(errors, dict) and errors.get("code"):
                    meaning = _safe_surface_label(errors.get("message"), "", 240)
                    row += (f" Last run {status}: the PBR failed with {_safe_surface_label(errors['code'], 'unknown')}"
                            f"{' (' + meaning + ')' if meaning else ''}.")
                else:
                    reason = solve.get("reason", "unknown")
                    row += f" Last run {status}: no PBR result recorded (reason {reason})."
            else:
                reported = result.get("reported") or {}
                ratios = [abs(balance["residual"]) / balance["tolerance"]
                          for balance in (result.get("unit_balances") or {}).values()
                          if isinstance(balance, dict) and isinstance(balance.get("residual"), (int, float))
                          and isinstance(balance.get("tolerance"), (int, float)) and balance["tolerance"] > 0]
                residual = f"{max(ratios):.3g} of tolerance" if ratios else "unknown"
                closes = " (balances close)" if ratios and max(ratios) <= 1.0 else ""
                branch = result.get("branch", "unknown")
                numerics = result.get("numerics") or {}
                card_light = ((card or {}).get("factors") or {}).get("light")
                inhibitory_form = card_light in {
                    "light.haldane", "light.steele", "light.eilers_peeters_steady"
                }
                meaning = _pbr_branch_meaning(branch, bool(numerics.get("inhibitory_self_shading")),
                                            numerics, reported, inhibitory_form)
                row += (f" Last run {status}; branch {branch}; "
                        f"HRT {_number(reported, 'hrt_d', 'd')}; thin-culture growth rate Λ "
                        f"{_number(reported, 'lambda_h', '1/h')}; dilution rate D {_number(reported, 'dilution_h', '1/h')}; "
                        f"worst balance residual {residual}{closes}.{meaning}")
        rows.append(row)
    return rows


def _shear_brief_rows(
    workspace_id: str,
    draft_id: str,
    document: dict[str, Any],
    run_result: dict[str, Any] | None,
) -> list[str]:
    shear_units = [
        item for item in document.get("objects", {}).values()
        if item.get("kind") == "unit" and item.get("type") == "ShearExposure"
    ]
    if not shear_units:
        return []
    rows: list[str] = []
    steady_map = (run_result or {}).get("shear_exposure") or {}
    for tag, res in sorted(steady_map.items())[:4]:
        tau = res.get("shear_stress_pa")
        surv = res.get("surviving_fraction")
        rows.append(
            f"Steady shear {tag}: {res.get('status')} ({res.get('source_kind')})"
            + (f", tau={tau:.4g} Pa" if isinstance(tau, (int, float)) else "")
            + (f", survival={surv:.4g}" if isinstance(surv, (int, float)) else "")
            + (", harvest-only" if res.get("returns_to_culture") is False else "")
            + (f" [{res.get('refusal_code')}]" if res.get("refusal_code") else "")
            + "."
        )
    try:
        from app.modules.process_stack import dynamic_jobs

        for job in dynamic_jobs.list_jobs(workspace_id, draft_id, limit=5):
            if job.get("status") != "succeeded":
                continue
            dyn = dynamic_jobs.read_shear_exposure(workspace_id, draft_id, job["job_id"])
            if dyn.get("status") == "ok":
                comb = (dyn.get("summary") or {}).get("combined_culture_surviving_fraction")
                unit_bits = [
                    f"{t}:{u.get('status')}"
                    + (f"({u['shear_stress_pa']:.4g} Pa)" if isinstance(u.get("shear_stress_pa"), (int, float)) else "")
                    for t, u in sorted((dyn.get("units") or {}).items())[:4]
                ]
                rows.append(
                    f"Dynamic shear ({job['job_id'][:8]}): combined_culture_surviving_fraction={comb}, "
                    + "; ".join(unit_bits) + "."
                )
            break
    except Exception:  # noqa: BLE001 - brief stays readable if dynamic jobs are unreadable
        pass
    return rows


_BRANCH_MEANING = {
    "washout": " Washout: Λ < D, so growth cannot outrun dilution and the biomass leaves the tube; a longer HRT "
               "(lower flow or more volume) or more light would raise Λ relative to D.",
    "productive": " Productive: Λ > D, so the culture holds a positive periodic steady biomass.",
}


def _pbr_branch_meaning(
    branch: str, inhibitory: bool, numerics: dict[str, Any], reported: dict[str, Any], inhibitory_form: bool
) -> str:
    if not inhibitory:
        if inhibitory_form and branch == "washout":
            if "inhibitory_self_shading" in numerics:
                return " Washout: the reported inhibitory-light case has no biomass self-shading feedback."
            return " Washout: this legacy result has no recorded self-shading exclusion bound."
        if inhibitory_form and branch == "productive":
            return " Productive: the reported inhibitory-light case holds a positive periodic steady biomass."
        return _BRANCH_MEANING.get(branch, "")
    if branch == "washout":
        upper = numerics.get("lambda_upper_h")
        dilution = reported.get("dilution_h")
        upper_value = upper.get("value") if isinstance(upper, dict) else None
        dilution_value = dilution.get("value") if isinstance(dilution, dict) else None
        if (isinstance(upper_value, (int, float)) and isinstance(dilution_value, (int, float))
                and upper_value < dilution_value):
            return (" Washout: peak attainable self-shaded growth is below D; a longer HRT or adjusted "
                    "light/nitrogen may restore growth.")
        return " Washout: no productive periodic branch was reported; a self-shaded growth exclusion bound is unavailable."
    if branch == "productive":
        extras = []
        if numerics.get("coexistence_with_washout"):
            extras.append("coexists with washout (inoculum-dependent, even if thin-culture Λ < D)")
        alts = numerics.get("alternative_branches") or []
        if alts:
            extras.append(f"{len(alts)} lower stable branch(es) also resolved")
        limit = (numerics.get("domain_limit") or {}).get("kind")
        if limit:
            extras.append(f"domain limit {limit}")
        note = f" ({'; '.join(extras)})" if extras else " (under inhibitory self-shading, reachable branch can depend on inoculum)"
        return f" Productive: the culture holds a positive periodic steady biomass{note}."
    return ""


def _reaction_brief_rows(document: dict, last_run: dict | None) -> list[str]:
    rows: list[str] = []
    reactions = document.get("reactions") or {}
    solved = (last_run or {}).get("units") or {}
    for unit in document["objects"].values():
        if unit["kind"] != "unit" or unit["type"] not in {"PFR", "CSTR"}:
            continue
        for reaction_id in unit.get("reactions") or []:
            reaction = reactions.get(reaction_id) or {}
            law = reaction.get("rate_law") or {}
            verification = (solved.get(unit["tag"]) or {}).get("kinetics") or {}
            state = "verified" if verification.get("verified") else "not verified"
            rows.append(f"{unit['tag']} reaction {reaction_id}: {law.get('form', 'power law')}, "
                        f"base {reaction.get('base_reactant', 'unknown')}; last run {state}.")
    return rows[:12]


def _fit_process_brief(*, header: str, objects: list[dict], document: dict, selected_line: str,
                       pbr_rows: list[str], reaction_rows: list[str], run_summary: str,
                       selected_context: str, tail: str, limit_summary: str = "") -> str:
    """Assemble the Process brief within the model-facing cap; the vocabulary tail is never truncated."""
    def build(limit: int, compact: bool, rows: list[str], reactions: list[str], limits_line: str) -> str:
        return (f"{header}Objects ({len(objects)}): {_compact_objects(objects, document, limit)}\n{selected_line}"
                f"Unit owners: {_owner_rows(objects, compact=compact)}\n"
                f"{chr(10).join(rows) + chr(10) if rows else ''}"
                f"{chr(10).join(reactions) + chr(10) if reactions else ''}"
                f"{limits_line}"
                f"{run_summary}\n{selected_context}{tail}")

    text = ""
    for limit, compact, count, reaction_count, include_limits in (
        (35, False, 6, 12, True),
        (35, True, 6, 12, True),
        (20, True, 6, 8, True),
        (10, True, 4, 5, True),
        (5, True, 2, 2, True),
        (0, True, 1, 0, False),
    ):
        text = build(limit, compact, pbr_rows[:count], reaction_rows[:reaction_count], limit_summary if include_limits else "")
        if len(text) <= BRIEF_TEXT_LIMIT:
            return text
    return text[:BRIEF_TEXT_LIMIT]


def _process_object_brief(item: dict) -> dict:
    if item["kind"] == "stream":
        properties = {}
        if item["type"] == "EnergyStream":
            current = item.get("spec", {}).get("duty")
            properties["duty"] = _property_brief(current, "power")
        else:
            for key, (kind, _storage_key, _label) in STREAM_SPECS.items():
                properties[key] = _property_brief(item.get("spec", {}).get(key), kind)
            properties["composition"] = {
                "kind": "composition",
                "unit": item.get("spec", {}).get("composition_basis", "mass"),
                "value": item.get("spec", {}).get("composition"),
            }
            properties["culture"] = item.get("spec", {}).get("culture")
        return {
            "kind": item["kind"],
            "type": item["type"],
            "id": item["id"],
            "tag": item["tag"],
            "properties": properties,
            "culture": item.get("spec", {}).get("culture"),
            "limits": dict(item.get("limits") or {}),
        }
    unit_spec = spec_for(item)
    properties = {
        param.key: _property_brief(item.get("params", {}).get(param.key), param.kind)
        for param in unit_spec.params_for(item.get("mode"))
    }
    declaration = spec_for(item)
    brief: dict[str, Any] = {
        "kind": item["kind"],
        "type": item["type"],
        "id": item["id"],
        "tag": item["tag"],
        "owner": declaration.owner,
        "culture_rule": declaration.culture_rule,
        "mode": item.get("mode"),
        "properties": properties,
        "limits": dict(item.get("limits") or {}),
    }
    if item.get("options") or declaration.options:
        brief["options"] = dict(item.get("options") or {})
    if item.get("model") is not None or item["type"] in {"PhotobioreactorT1", "ShearExposure"}:
        brief["model"] = item.get("model")
    if item.get("setting_sources") or item["type"] == "ShearExposure":
        brief["setting_sources"] = dict(item.get("setting_sources") or {})
    return brief


def _property_brief(current: dict | None, kind: str) -> dict:
    display_unit = current.get("unit") if current else QUANTITY_UNITS[kind][1][0]
    return {
        "kind": kind,
        "si_unit": QUANTITY_UNITS[kind][0],
        "unit": display_unit,
        "value": current.get("value") if current else None,
        "si_value": current.get("si") if current else None,
    }


def _bluecad_part_brief(part: dict) -> dict:
    return {
        "part_id": part["part_id"],
        "kind": part["kind"],
        "params": {
            key: {
                "value": value,
                "unit": "deg" if key == "angle" else "unitless" if key in {"n_out", "n_mounts", "branch_count"} else "mm",
            }
            for key, value in part["params"].items()
        },
        "frame": part.get("frame", {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]}),
    }


def _safe_surface_label(value: object, fallback: str, limit: int = 80) -> str:
    """Keep owner labels readable without echoing paths or credential-like text."""
    if not isinstance(value, str):
        return fallback
    label = re.sub(r"(?:[A-Za-z]:\\|/)[^\s,;]+", "[path]", value)
    label = re.sub(r"(?i)\b(api[_ -]?key|token|password|secret)\s*[:=]\s*\S+", r"\1=[redacted]", label)
    label = " ".join(label.split())[:limit].strip(" .,:;-")
    return label or fallback


def _compact_objects(objects: list[dict], document: dict, limit: int = 35) -> str:
    by_id = document["objects"]
    rows = []
    for item in objects[:limit]:
        row = f"{item['tag']}:{item['type']}"
        if item["kind"] == "stream":
            source = by_id.get((item.get("source") or {}).get("unit"), {}).get("tag", "external")
            target = by_id.get((item.get("target") or {}).get("unit"), {}).get("tag", "external")
            row += f" ({source} → {target})"
        rows.append(row)
    if len(objects) > limit:
        rows.append(f"… {len(objects) - limit} more")
    return ", ".join(rows) or "none"


def _load_candidate_spec(artifact_id: str, workspace_id: str) -> dict:
    with open_sqlite_connection() as connection:
        row = connection.execute(
            "SELECT stored_path FROM artifacts WHERE id=? AND workspace_id=? AND status='registered'",
            (artifact_id, workspace_id),
        ).fetchone()
    if not row:
        raise ActionError("candidate_artifact_missing", "Candidate geometry artifact is unavailable.", 404)
    from pathlib import Path

    path = Path(row["stored_path"])
    spec = json.loads(path.read_text(encoding="utf-8"))
    return canonicalize_geometry_spec(spec)


def _store(
    outcome: ActionOutcome,
    request: ActionRequest,
    origin: ActionOrigin,
    connection: sqlite3.Connection | None = None,
    *,
    undo_snapshot: dict[str, Any] | None = None,
) -> ActionOutcome:
    now = outcome.updated_at
    sql = """INSERT INTO workspace_actions
            (id,workspace_id,surface,state,tier,origin_json,thread_id,interaction_id,relay_run_id,request_json,request_digest,outcome_json,undo_snapshot_json,created_at,updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    params = (
        outcome.action_id,
        outcome.workspace_id,
        outcome.surface,
        outcome.state,
        outcome.tier,
        origin.model_dump_json(),
        origin.thread_id,
        origin.interaction_id,
        origin.relay_run_id,
        _canonical(request.model_dump(mode="json")),
        outcome.request_digest,
        outcome.model_dump_json(),
        _canonical(undo_snapshot) if undo_snapshot is not None else None,
        outcome.created_at,
        now,
    )
    if connection is not None:
        connection.execute(sql, params)
        return outcome
    with open_sqlite_connection() as own_connection:
        own_connection.execute(sql, params)
        own_connection.commit()
    return outcome


def _outcome(
    workspace_id: str,
    request: ActionRequest,
    origin: ActionOrigin,
    state: Literal["applied", "proposed", "refused", "stale", "dismissed", "undone"],
    tier: Literal["immediate", "confirm", "none"],
    summary: str,
    *,
    changes: list[ChangeLine] | None = None,
    reason: str | None = None,
    reason_code: str | None = None,
    draft_id: str | None = None,
) -> ActionOutcome:
    now = _now()
    return ActionOutcome(
        action_id=str(uuid4()),
        workspace_id=workspace_id,
        surface=request.surface,
        state=state,
        tier=tier,
        summary=summary,
        changes=changes or [],
        base_revision=request.base_revision,
        draft_id=draft_id,
        reason_code=reason_code,
        reason=reason,
        origin=origin,
        request_digest=_digest(request.model_dump(mode="json")),
        request=request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
    )


def _action_summary(request: ActionRequest, changes: list[ChangeLine]) -> str:
    """Turn validated requests and their resolved changes into concise card text."""
    summaries = []
    resolved_unit_tags: set[str] = set()
    for action in request.actions:
        if action.op == "set_value":
            line = next((item for item in changes if item.label == f"{action.target} {action.property}"), None)
            value = re.sub(r"(?<=\d)\.0(?=\s|$)", "", line.after) if line and line.after else None
            summaries.append(f"Set {action.target} {action.property} to {value}" if value else
                             f"Set {action.target} {action.property}")
        elif action.op == "set_unit_model":
            line = next((item for item in changes if item.label == f"{action.unit} biological model card"), None)
            summaries.append(f"Pin model card {line.after} on {action.unit}" if line and line.after
                             else f"Pin a model card on {action.unit}")
        elif action.op == "set_unit_options":
            summaries.append(f"Set options on {action.unit}")
        elif action.op == "set_unit_hydraulics":
            summaries.append(f"Pin CFD reduced model {action.reduced_model} on {action.unit}" if action.reduced_model
                             else f"Return {action.unit} to the literature correlation")
        elif action.op == "set_cfd_study_template":
            summaries.append(f"Set CFD {action.regime} study template on {action.unit}")
        elif action.op == "set_reaction":
            summaries.append(f"Set reaction {action.reaction_id} on {action.unit}")
        elif action.op == "set_quantity_limits":
            summaries.append(f"Set quantity limits on {action.target}")
        elif action.op == "add_unit":
            tag = action.tag
            if tag is None:
                line = next((item for item in changes
                             if item.label.endswith(f"— new {action.type}")
                             and item.label.split(" — ", 1)[0] not in resolved_unit_tags), None)
                tag = line.label.split(" — ", 1)[0] if line else action.type
            resolved_unit_tags.add(tag)
            summaries.append(f"Add {action.type} {tag}" + (f" near {action.near}" if action.near else ""))
        elif action.op == "set_fluid":
            summaries.append("Set the fluid: " + ", ".join([*(action.compounds or []), *filter(None, [action.property_package])]))
        elif action.op == "add_feed":
            summaries.append(f"Add a feed to {action.to}")
        elif action.op == "add_product":
            summaries.append(f"Add an outlet from {action.source}")
        elif action.op == "insert_unit_after":
            tag = action.tag
            if tag is None:
                line = next((item for item in changes
                             if (item.label.endswith(f"— new {action.type}")
                                 or item.label.endswith(f" — inserted after {action.after}"))
                             and item.label.split(" — ", 1)[0] not in resolved_unit_tags), None)
                tag = line.label.split(" — ", 1)[0] if line else action.type
            resolved_unit_tags.add(tag)
            summaries.append(f"Add {action.type} {tag} after {action.after}")
        elif action.op == "mirror":
            summaries.append(f"Mirror {action.target} {action.axis}ly" if action.axis == "horizontal"
                             else f"Mirror {action.target} vertically")
        elif action.op == "move":
            summaries.append(f"Move {action.target} by ({action.dx:g}, {action.dy:g})")
        elif action.op == "connect":
            summaries.append(f"Connect {action.source} to {action.to}")
        elif action.op == "disconnect":
            summaries.append(f"Disconnect {action.stream}")
        elif action.op == "rename":
            summaries.append(f"Rename {action.target} to {action.new_tag}")
        elif action.op == "delete":
            summaries.append(f"Delete {action.target}")
        elif action.op == "set_kpi_preferences":
            summaries.append("Update KPI preferences")
    return "; ".join(summaries)[:400] or "Workspace action"


def _studio_proposal(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.studio import service as studio
    from app.modules.studio.geometry import geometry_scaffold
    from app.modules.studio.unit_models import unit_scaffold

    action = request.actions[0]
    assert isinstance(action, StudioDraftAction)
    try:
        contract = studio.validate_proposed_source(action.category, action.name,
                                                    action.engineering_question, action.contract, action.source)
        before = None
        if action.mode == "update":
            before = studio.get(workspace_id, request.draft_id or "")
            if (before["status"] != "draft" or before["category"] != action.category
                    or studio.proposal_revision(before) != request.base_revision):
                raise studio.StudioError("studio_proposal_stale", "Selected draft changed.")
        elif request.base_revision != "new" or request.draft_id is not None:
            raise studio.StudioError("studio_proposal_stale", "Create context changed.")
    except (studio.StudioError, ValidationError, ValueError) as exc:
        code = getattr(exc, "code", "studio_proposal_invalid")
        return _outcome(workspace_id, request, origin, "stale" if code.endswith("stale") else "refused",
                        "none", "Studio proposal could not be prepared.", reason=str(exc)[:300],
                        reason_code=code)
    if before is None:
        old_source = (unit_scaffold(contract) if action.category == "process_unit" else
                      geometry_scaffold(contract) if action.category == "geometry" else studio.scaffold(contract))
        old_contract = "No draft"
    else:
        old_source = before["source"]
        old_contract = _canonical({key: before[key] for key in contract})
        if _secret_like(before["name"], old_contract, old_source, before["assumptions"]):
            return _outcome(workspace_id, request, origin, "refused", "none", "Studio proposal refused.",
                            reason="Selected draft contains secret-like content.", reason_code="secret_detected")
    changes = [ChangeLine(label="Model", before=before["name"] if before else None, after=action.name),
               ChangeLine(label="Contract", before=old_contract, after=_canonical(contract)),
               ChangeLine(label="Source", before=old_source, after=action.source),
               ChangeLine(label="Assumptions", before=before["assumptions"] if before else None,
                          after=action.assumptions)]
    return _outcome(workspace_id, request, origin, "proposed", "confirm",
                    f"{('Revise' if before else 'Create')} {action.category} draft {action.name}; review contract, source and assumptions.",
                    changes=changes, draft_id=request.draft_id)


def _versions_changes(
    previous: list[dict[str, Any]] | None,
    current_objs: list[dict[str, Any]],
) -> list[ChangeLine]:
    def fmt(obj: dict[str, Any]) -> str:
        sense = "minimise" if obj["sense"] == "minimize" else "maximise"
        return f"{sense}, weight {float(obj['weight']):g}"

    prev_map = {item["kpi"]: item for item in (previous or [])}
    curr_map = {item["kpi"]: item for item in current_objs}
    changes: list[ChangeLine] = []
    for obj in current_objs:
        prev = prev_map.get(obj["kpi"])
        if prev is None or prev["sense"] != obj["sense"] or float(prev["weight"]) != float(obj["weight"]):
            changes.append(ChangeLine(label=obj["kpi"], before=fmt(prev) if prev else None, after=fmt(obj)))
    for prev in previous or []:
        if prev["kpi"] not in curr_map:
            changes.append(ChangeLine(label=prev["kpi"], before=fmt(prev), after="removed"))
    if not changes:
        changes = [ChangeLine(label=obj["kpi"], before=fmt(obj), after=fmt(obj)) for obj in current_objs]
    return changes


def _redact_versions_request(request: ActionRequest, action: SetKpiPreferences) -> ActionRequest:
    return request.model_copy(
        update={
            "base_revision": "[redacted]",
            "draft_id": None,
            "rationale": None,
            "actions": [
                action.model_copy(
                    update={
                        "note": "[redacted]" if action.note else None,
                        "objectives": [],
                    }
                )
            ],
        }
    )


def _versions_has_sensitive_content(request: ActionRequest, action: SetKpiPreferences) -> bool:
    from app.modules.workspaces import kpi_preferences

    return bool(
        _secret_like(
            _canonical(action.model_dump(mode="json")),
            request.rationale,
            request.base_revision,
            request.draft_id,
        )
        or kpi_preferences._contains_path(request.rationale)
        or kpi_preferences._contains_path(request.base_revision)
        or kpi_preferences._contains_path(request.draft_id)
        or kpi_preferences._contains_path(action.note)
        or any(kpi_preferences._contains_path(obj.kpi) for obj in action.objectives)
    )


def _submit_versions(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspaces import kpi_preferences

    action = request.actions[0]
    assert isinstance(action, SetKpiPreferences)
    if _secret_like(
        _canonical(action.model_dump(mode="json")),
        request.rationale,
        request.base_revision,
        request.draft_id,
    ):
        redacted = _redact_versions_request(request, action)
        return _store(
            _outcome(
                workspace_id,
                redacted,
                origin,
                "refused",
                "none",
                "KPI preference change refused.",
                reason="Secret-like content cannot be stored in KPI preferences.",
                reason_code="secret_detected",
            ),
            redacted,
            origin,
        )
    if (
        kpi_preferences._contains_path(request.rationale)
        or kpi_preferences._contains_path(request.base_revision)
        or kpi_preferences._contains_path(request.draft_id)
    ):
        redacted = _redact_versions_request(request, action)
        return _store(
            _outcome(
                workspace_id,
                redacted,
                origin,
                "refused",
                "none",
                "KPI preference change refused.",
                reason="Rationale cannot contain local file paths.",
                reason_code="path_forbidden",
            ),
            redacted,
            origin,
        )
    try:
        normalized_objs = kpi_preferences.validate_objectives(action.objectives)
        validated_note = kpi_preferences.validate_note(action.note)
    except kpi_preferences.InvalidKpiPreferencesError as exc:
        stored_request = (
            _redact_versions_request(request, action)
            if exc.code in {"secret_detected", "path_forbidden", "invalid_kpi"}
            or _versions_has_sensitive_content(request, action)
            else request
        )
        return _store(
            _outcome(
                workspace_id,
                stored_request,
                origin,
                "refused",
                "none",
                "KPI preference change refused.",
                reason=exc.reason,
                reason_code=exc.code,
            ),
            stored_request,
            origin,
        )

    if origin.kind == "relay":
        try:
            with open_sqlite_connection(read_only=True) as connection:
                project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
                current_pref = kpi_preferences.current(project_id, connection=connection)
        except kpi_preferences.DesignProjectNotFoundError as exc:
            return _store(
                _outcome(
                    workspace_id,
                    request,
                    origin,
                    "refused",
                    "none",
                    "KPI preference change refused.",
                    reason=str(exc),
                    reason_code="not_design_project",
                ),
                request,
                origin,
            )
        actual_base = str(current_pref.revision) if current_pref is not None else "none"
        if request.base_revision != actual_base:
            return _store(
                _outcome(
                    workspace_id,
                    request,
                    origin,
                    "stale",
                    "none",
                    "KPI preferences changed; refresh the brief.",
                    reason=f"Current KPI preferences revision is {actual_base}, not {request.base_revision}.",
                    reason_code="stale",
                ),
                request,
                origin,
            )
        prev_objs = [item.model_dump() for item in current_pref.objectives] if current_pref is not None else None
        changes = _versions_changes(prev_objs, normalized_objs)
        change_line = kpi_preferences.describe_change(prev_objs, normalized_objs)
        return _store(
            _outcome(
                workspace_id,
                request,
                origin,
                "proposed",
                "confirm",
                f"Proposta pesi KPI: {change_line}",
                changes=changes,
            ),
            request,
            origin,
        )

    fallback_outcome: ActionOutcome | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
            current_pref = kpi_preferences.current(project_id, connection=connection)
            actual_base = str(current_pref.revision) if current_pref is not None else "none"
            if request.base_revision != actual_base:
                raise kpi_preferences.KpiPreferenceStaleError(actual_base, request.base_revision)
            prev_objs = [item.model_dump() for item in current_pref.objectives] if current_pref is not None else None
            changes = _versions_changes(prev_objs, normalized_objs)
            outcome = _outcome(workspace_id, request, origin, "applied", "immediate", "", changes=changes)
            saved = kpi_preferences.save(
                project_id,
                normalized_objs,
                origin="chat",
                note=validated_note,
                action_id=outcome.action_id,
                expected_base_revision=actual_base,
                connection=connection,
            )
            changed_rev = (current_pref is None) or (saved.revision != current_pref.revision)
            outcome.result_revision = str(saved.revision)
            outcome.undo_available = changed_rev
            outcome.summary = (
                f"Pesi KPI aggiornati (rev {saved.revision}): {saved.change_summary}"
                if changed_rev
                else f"Pesi KPI invariati (rev {saved.revision})"
            )
            snapshot = (
                {"kind": "kpi_preferences", "base_revision": actual_base, "result_revision": str(saved.revision)}
                if changed_rev
                else None
            )
            _store(outcome, request, origin, connection=connection, undo_snapshot=snapshot)
            connection.commit()
            return outcome
        except kpi_preferences.KpiPreferenceStaleError as exc:
            connection.rollback()
            fallback_outcome = _outcome(
                workspace_id,
                request,
                origin,
                "stale",
                "none",
                "KPI preferences changed; refresh the brief.",
                reason=str(exc),
                reason_code="stale",
            )
        except kpi_preferences.DesignProjectNotFoundError as exc:
            connection.rollback()
            fallback_outcome = _outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "KPI preference change refused.",
                reason=str(exc),
                reason_code="not_design_project",
            )
        except kpi_preferences.InvalidKpiPreferencesError as exc:
            connection.rollback()
            fallback_outcome = _outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "KPI preference change refused.",
                reason=exc.reason,
                reason_code=exc.code,
            )
        except Exception:
            connection.rollback()
            raise
    assert fallback_outcome is not None
    return _store(fallback_outcome, request, origin)


def _apply_versions(workspace_id: str, outcome: ActionOutcome, request: ActionRequest) -> ActionOutcome:
    from app.modules.workspaces import kpi_preferences

    action = request.actions[0]
    assert isinstance(action, SetKpiPreferences)
    fallback_reason: tuple[Literal["stale", "refused"], str, str] | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            normalized_objs = kpi_preferences.validate_objectives(action.objectives)
            validated_note = kpi_preferences.validate_note(action.note)
            project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
            current_pref = kpi_preferences.current(project_id, connection=connection)
            actual_base = str(current_pref.revision) if current_pref is not None else "none"
            if request.base_revision != actual_base:
                raise kpi_preferences.KpiPreferenceStaleError(actual_base, request.base_revision)
            saved = kpi_preferences.save(
                project_id,
                normalized_objs,
                origin="chat",
                note=validated_note,
                action_id=outcome.action_id,
                expected_base_revision=actual_base,
                connection=connection,
            )
            changed_rev = (current_pref is None) or (saved.revision != current_pref.revision)
            outcome.state = "applied"
            outcome.result_revision = str(saved.revision)
            outcome.undo_available = changed_rev
            outcome.summary = (
                f"Pesi KPI aggiornati (rev {saved.revision}): {saved.change_summary}"
                if changed_rev
                else f"Pesi KPI invariati (rev {saved.revision})"
            )
            snapshot = (
                {"kind": "kpi_preferences", "base_revision": actual_base, "result_revision": str(saved.revision)}
                if changed_rev
                else None
            )
            _save_outcome(outcome, connection=connection, undo_snapshot=snapshot)
            connection.commit()
            return outcome
        except ActionError:
            raise
        except kpi_preferences.KpiPreferenceStaleError as exc:
            connection.rollback()
            fallback_reason = ("stale", "stale", str(exc))
        except (kpi_preferences.InvalidKpiPreferencesError, kpi_preferences.DesignProjectNotFoundError) as exc:
            connection.rollback()
            fallback_reason = ("refused", getattr(exc, "code", "apply_failed"), str(exc)[:500])
        except Exception:
            connection.rollback()
            raise

    assert fallback_reason is not None
    outcome.state, outcome.reason_code, outcome.reason = fallback_reason
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            _save_outcome(outcome, connection=connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return outcome


def _redact_environment_request(request: ActionRequest, action: FetchEnvironmentProfile) -> ActionRequest:
    return request.model_copy(
        update={
            "base_revision": "[redacted]",
            "draft_id": None,
            "rationale": None,
            "actions": [
                action.model_copy(
                    update={
                        "source": "[redacted]" if _secret_like(action.source) else action.source,
                        "start_date": "[redacted]" if _secret_like(action.start_date) else action.start_date,
                        "end_date": "[redacted]" if _secret_like(action.end_date) else action.end_date,
                        "name": "[redacted]" if action.name else None,
                    }
                )
            ],
        }
    )


def _safe_refusal_request(request: ActionRequest) -> ActionRequest:
    if request.surface == "versions" and request.actions and isinstance(request.actions[0], SetKpiPreferences):
        if _versions_has_sensitive_content(request, request.actions[0]):
            return _redact_versions_request(request, request.actions[0])
    if request.surface == "environment" and request.actions and isinstance(request.actions[0], FetchEnvironmentProfile):
        if _secret_like(_canonical(request.actions[0].model_dump(mode="json")), request.rationale):
            return _redact_environment_request(request, request.actions[0])
    if request.surface in {"development", "decisions"}:
        from app.modules.workspace_actions.records_actions import records_has_secret, redact_records_request

        if records_has_secret(request):
            return redact_records_request(request)
    if request.surface == "queue":
        from app.modules.workspace_actions.queue_actions import queue_has_secret, redact_queue_request

        if queue_has_secret(request):
            return redact_queue_request(request)
    if request.surface == "memory":
        from app.modules.workspace_actions.memory_actions import memory_has_secret, redact_memory_request

        if memory_has_secret(request):
            return redact_memory_request(request)
    if request.surface == "local_files":
        from app.modules.workspace_actions.local_file_actions import (
            local_files_has_secret,
            redact_local_files_request,
        )

        if local_files_has_secret(request):
            return redact_local_files_request(request)
    if request.surface == "local_shell":
        from app.modules.workspace_actions.local_shell_actions import (
            local_shell_has_secret,
            redact_local_shell_request,
        )

        if local_shell_has_secret(request):
            return redact_local_shell_request(request)
    return request


def _submit_environment(
    workspace_id: str,
    request: ActionRequest,
    origin: ActionOrigin,
    *,
    fetcher: Any = None,
) -> ActionOutcome:
    from app.modules.environment import profiles as env_profiles
    from app.modules.environment import weather_fetch

    action = request.actions[0]
    assert isinstance(action, FetchEnvironmentProfile)
    if _secret_like(_canonical(action.model_dump(mode="json")), request.rationale):
        stored = _safe_refusal_request(request)
        return _store(
            _outcome(
                workspace_id,
                stored,
                origin,
                "refused",
                "none",
                "Environment weather fetch refused.",
                reason="Secret-like content cannot be stored in an environment profile.",
                reason_code="secret_detected",
            ),
            stored,
            origin,
        )
    if origin.kind == "relay":
        try:
            env_profiles.require_workspace(workspace_id)
            weather_fetch._validate_source(action.source)
            weather_fetch._parse_date_range(action.start_date, action.end_date)
            if action.latitude is None or action.longitude is None:
                if env_profiles.get_site(workspace_id) is None:
                    raise weather_fetch.WeatherFetchError(
                        "Coordinates are required: supply latitude and longitude or save a workspace site first."
                    )
        except env_profiles.EnvironmentProfileError as exc:
            return _store(
                _outcome(
                    workspace_id,
                    request,
                    origin,
                    "refused",
                    "none",
                    "Environment weather fetch refused.",
                    reason=str(exc),
                    reason_code="invalid_action",
                ),
                request,
                origin,
            )
        changes = [
            ChangeLine(
                label=f"Fetch {action.source} ({action.start_date}..{action.end_date})",
                before=None,
                after=action.name or action.source,
            )
        ]
        return _store(
            _outcome(
                workspace_id,
                request,
                origin,
                "proposed",
                "confirm",
                f"Propose fetching {action.source} environment profile ({action.start_date} to {action.end_date}).",
                changes=changes,
            ),
            request,
            origin,
        )
    try:
        profile = weather_fetch.fetch_weather_profile(
            workspace_id,
            source=action.source,
            start_date=action.start_date,
            end_date=action.end_date,
            latitude=action.latitude,
            longitude=action.longitude,
            name=action.name,
            fetcher=fetcher,
        )
    except env_profiles.EnvironmentProfileError as exc:
        return _store(
            _outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Environment weather fetch refused.",
                reason=str(exc),
                reason_code="invalid_action",
            ),
            request,
            origin,
        )
    outcome = _outcome(
        workspace_id,
        request,
        origin,
        "applied",
        "immediate",
        f"Fetched {action.source} profile {profile['name']}.",
        changes=[
            ChangeLine(
                label=f"Environment profile ({profile['name']})",
                before=None,
                after=profile["digest"],
            )
        ],
    )
    outcome.result_revision = profile["digest"]
    outcome.undo_available = True
    return _store(outcome, request, origin)


def submit(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    """Every change a model proposes enters here; the user's screen controls do not."""
    if request.surface in {"process", "bluecad"}:
        from app.modules.ai.paper_sketch import PHOTO_DRAFT_REFUSAL, blocks_direct_action

        new_draft = request.base_revision == NEW_FLOWSHEET and (
            request.surface == "process"
            or any(action.op in {"render_sketch", "create_draft"} for action in request.actions))
        if blocks_direct_action(workspace_id, origin.thread_id, origin.interaction_id, new_draft=new_draft):
            raise ActionError("paper_sketch_confirmation_required", PHOTO_DRAFT_REFUSAL, 409)
    request = request.model_copy(update={"actions": _unique_actions(request)})
    digest = _digest(request.model_dump(mode="json"))
    if origin.kind == "relay" and not origin.relay_run_id:
        stored = _safe_refusal_request(request)
        return _store(
            _outcome(
                workspace_id,
                stored,
                origin,
                "refused",
                "none",
                "Relay action provenance is incomplete.",
                reason="A relay_run_id is required for Relay-origin actions.",
                reason_code="origin_invalid",
            ),
            stored,
            origin,
        )
    if origin.kind == "local" and not origin.interaction_id:
        stored = _safe_refusal_request(request)
        return _store(
            _outcome(
                workspace_id,
                stored,
                origin,
                "refused",
                "none",
                "Local action provenance is incomplete.",
                reason="An interaction_id is required for local actions.",
                reason_code="origin_invalid",
            ),
            stored,
            origin,
        )
    if origin.kind == "local":
        previous = find_local_duplicate(workspace_id, str(origin.interaction_id), request)
        if previous is not None:
            # One local turn may repeat an identical tool call; it must not
            # create a second card or a second BLUECAD child.
            return previous
    if request.surface == "versions":
        return _submit_versions(workspace_id, request, origin)
    if request.surface == "environment":
        return _submit_environment(workspace_id, request, origin)
    if request.surface == "development":
        from app.modules.workspace_actions.records_actions import submit_development

        return submit_development(workspace_id, request, origin)
    if request.surface == "decisions":
        from app.modules.workspace_actions.records_actions import submit_decisions

        return submit_decisions(workspace_id, request, origin)
    if request.surface == "queue":
        from app.modules.workspace_actions.queue_actions import submit_queue

        return submit_queue(workspace_id, request, origin)
    if request.surface == "memory":
        from app.modules.workspace_actions.memory_actions import submit_memory

        return submit_memory(workspace_id, request, origin)
    if request.surface == "local_files":
        from app.modules.workspace_actions.local_file_actions import submit_local_files

        return submit_local_files(workspace_id, request, origin)
    if request.surface == "local_shell":
        from app.modules.workspace_actions.local_shell_actions import submit_local_shell

        return submit_local_shell(workspace_id, request, origin)
    if request.surface == "studio":
        action = request.actions[0]
        if _secret_like(_canonical(action.model_dump(mode="json")), request.rationale):
            # Never persist secret-like proposal content, not even inside a refused card.
            redacted = request.model_copy(update={"rationale": None, "actions": [action.model_copy(update={
                "name": "[redacted]", "engineering_question": "[redacted]", "contract": {},
                "source": "# [redacted: secret-like content]\n", "assumptions": ""})]})
            return _store(_outcome(workspace_id, redacted, origin, "refused", "none", "Studio proposal refused.",
                                   reason="Secret-like content cannot be stored in a proposal.",
                                   reason_code="secret_detected"), redacted, origin)
        return _store(_studio_proposal(workspace_id, request, origin), request, origin)
    if request.surface == "bluecad":
        if request.actions[0].op == "freecad_set_params":
            from app.modules.bluecad import freecad_params
            from app.modules.bluecad.freecad_bridge import FreecadBridgeError

            fc_action = request.actions[0]
            try:
                freecad_params.require_workspace(workspace_id)
                cleaned_edits = freecad_params.validate_apply_inputs(
                    fc_action.document,
                    fc_action.sheet,
                    [item.model_dump() for item in fc_action.edits],
                    snapshot_digest=fc_action.snapshot_digest,
                )
            except FreecadBridgeError as exc:
                return _store(
                    _outcome(
                        workspace_id,
                        request,
                        origin,
                        "refused",
                        "none",
                        "FreeCAD parameter edit was refused.",
                        reason=str(exc),
                        reason_code=exc.code,
                    ),
                    request,
                    origin,
                )
            changes = [
                ChangeLine(
                    label=f"{fc_action.document}.{fc_action.sheet}.{item['alias']}",
                    before=item["expected_expression"],
                    after=item["expression"],
                )
                for item in cleaned_edits
            ]
            return _store(
                _outcome(
                    workspace_id,
                    request,
                    origin,
                    "proposed",
                    "confirm",
                    f"Apply {len(cleaned_edits)} FreeCAD parameter edit(s) on {fc_action.document}.{fc_action.sheet}.",
                    changes=changes,
                ),
                request,
                origin,
            )
        is_new_draft = request.base_revision == "new" and request.actions[0].op in {"render_sketch", "create_draft"}
        if not is_new_draft:
            base_candidate = get_candidate(workspace_id, request.base_revision)
            if base_candidate is None or base_candidate.status != "valid":
                return _store(
                    _outcome(
                        workspace_id,
                        request,
                        origin,
                        "stale",
                        "none",
                        "Base BLUECAD candidate is no longer valid.",
                        reason="The referenced base candidate is unavailable or archived.",
                        reason_code="stale",
                    ),
                    request,
                    origin,
                )
        try:
            from app.modules.workspace_actions.bluecad_actions import apply_bluecad_request

            outcome = apply_bluecad_request(workspace_id, request, origin, digest)
        except (ValueError, KeyError) as exc:
            outcome = _outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Action was refused.",
                reason=str(exc),
                reason_code="invalid_action",
            )
        return _store(outcome, request, origin)

    first = request.base_revision == NEW_FLOWSHEET
    found = _first_flowsheet(workspace_id) if first else _find_draft(
        workspace_id, revision=request.base_revision, draft_id=request.draft_id)
    if not found:
        return _store(
            _outcome(
                workspace_id,
                request,
                origin,
                "stale",
                "none",
                "Process draft changed or could not be uniquely resolved; refresh the brief.",
                reason="No unique current Process draft matches this base revision. Include draft_id from the surface brief and retry.",
                reason_code="stale",
            ),
            request,
            origin,
        )
    draft_id, record = found
    if request.actions[0].op == "set_cfd_study_template":
        return _store(_study_template_proposal(workspace_id, request, origin, draft_id, record["document"]),
                      request, origin)
    try:
        pins: list[tuple[str, UnitHydraulicsPin, dict]] = []
        ops, changes = _process_ops(record["document"], request, workspace_id, draft_id, pins)
        after = draft.apply_ops(record["document"], ops)
        before_culture_blockers = {
            (item["code"], item["object"], item["field"])
            for item in draft.validate_document(record["document"])
            if item["severity"] == "blocker" and item["code"].startswith("CULTURE_")
        }
        after_culture_blockers = {
            (item["code"], item["object"], item["field"])
            for item in draft.validate_document(after)
            if item["severity"] == "blocker" and item["code"].startswith("CULTURE_")
        }
        if after_culture_blockers - before_culture_blockers:
            new_codes = sorted(code for code, _tag, _field in after_culture_blockers - before_culture_blockers)
            raise ValueError("Culture refusal: " + ", ".join(new_codes)
                             + ". Biology cannot pass through DWSIM VLE or reactors; no change was made.")
        if any(op.op == "delete" for op in ops):
            before_blockers = {
                (item["code"], item["object"], item["field"])
                for item in draft.validate_document(record["document"])
                if item["severity"] == "blocker"
            }
            after_blockers = {
                (item["code"], item["object"], item["field"])
                for item in draft.validate_document(after)
                if item["severity"] == "blocker"
            }
            if after_blockers - before_blockers:
                raise ValueError(
                    "Delete would leave required Process data invalid: "
                    + ", ".join(sorted(code for code, _obj, _field in after_blockers - before_blockers))
                )
    except Exception as exc:
        return _store(
            _outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Action was refused.",
                reason=str(exc),
                reason_code="invalid_action",
                draft_id=draft_id,
            ),
            request,
            origin,
        )
    # Every flowsheet edit is a draft revision with undo: only a cloud model's edits wait for a click.
    tier: Literal["immediate", "confirm"] = "confirm" if origin.kind == "relay" else "immediate"
    if first and tier == "immediate":
        request = _open_first_flowsheet(workspace_id, request)
        draft_id = str(request.draft_id)
    result = _outcome(
        workspace_id,
        request,
        origin,
        "proposed" if tier == "confirm" else "applied",
        tier,
        _action_summary(request, changes),
        changes=changes,
        draft_id=draft_id,
    )
    if tier == "immediate":
        try:
            updated = draft.patch(
                workspace_id,
                draft_id,
                request.base_revision,
                ops,
                actor=_actor(origin),
                provenance={"action_request_digest": digest},
            )
            result.result_revision = updated["revision"]
            result.undo_available = True
            _record_pins(pins, draft_id, updated["revision"], origin)
        except draft.DraftError as exc:
            result.state, result.reason_code, result.reason = "stale", exc.code, str(exc)
    return _store(result, request, origin)


_FINGERPRINT_RE = re.compile(r"^revision (\d+); contract (sha256:[0-9a-f]{16})$")


def _study_template_state(workspace_id: str, draft_id: str, document: dict, action: Any) -> tuple[str, Any, dict]:
    """Resolve unit tag -> (unit id, validated contract, provenance) through the Design owner; ValueError on refusal."""
    from app.modules.workspaces.design_components import StudyTemplateRefused, resolve_process_study_template

    target = _target(document, action.unit, "unit")
    inputs = action.model_dump(mode="json", exclude={"op", "unit", "regime"})
    try:
        contract, provenance = resolve_process_study_template(workspace_id, draft_id, target["id"], action.regime, inputs)
    except StudyTemplateRefused as error:
        raise ValueError(str(error)) from error
    return target["id"], contract, provenance


def _fingerprint(provenance: dict) -> str:
    return f"revision {provenance['component_revision']}; contract {provenance['contract_digest'][:23]}"


def _study_template_proposal(workspace_id: str, request: ActionRequest, origin: ActionOrigin, draft_id: str,
                             document: dict) -> ActionOutcome:
    """Always a confirm-tier proposal; nothing is written until Apply re-resolves and writes the same typed record."""
    action = request.actions[0]
    assert isinstance(action, SetCfdStudyTemplate)
    try:
        _, contract, provenance = _study_template_state(workspace_id, draft_id, document, action)
    except Exception as exc:
        return _outcome(workspace_id, request, origin, "refused", "none", "Action was refused.",
                        reason=str(exc), reason_code="invalid_action", draft_id=draft_id)
    tag = _target(document, action.unit, "unit")["tag"]
    previous = provenance["previous_template_digest"]
    turbulence = contract.turbulence_model or "no turbulence model"
    changes = [
        ChangeLine(label=f"{tag} CFD study template ({action.regime})",
                   before=previous[:19] if previous else "none",
                   after=(f"{provenance['template_digest'][:19]}: Re {contract.reynolds:.0f}, "
                          f"{contract.mean_velocity_m_s:.3g} m/s, mesh level {contract.mesh_level}, {turbulence}")),
        # Proposal-time fingerprint; Apply re-resolves and refuses as stale if either part moved.
        ChangeLine(label=f"{tag} Design component", before=None, after=_fingerprint(provenance)),
    ]
    return _outcome(workspace_id, request, origin, "proposed", "confirm", _action_summary(request, changes),
                    changes=changes, draft_id=draft_id)


def _apply_study_template(workspace_id: str, outcome: ActionOutcome, request: ActionRequest,
                          origin: ActionOrigin) -> ActionOutcome:
    """Re-resolve, compare with the proposal, snapshot prior contract, then apply in one transaction."""
    from fastapi import HTTPException

    from app.modules.workspaces.design_components import record_study_template

    action = request.actions[0]
    assert isinstance(action, SetCfdStudyTemplate)
    fallback_reason: tuple[Literal["stale", "refused"], str, str] | None = None

    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            found = _find_draft(workspace_id, draft_id=outcome.draft_id)
            if not found:
                connection.rollback()
                fallback_reason = ("stale", "stale", "The Process draft could not be resolved; ask again.")
            else:
                try:
                    _, contract, provenance = _study_template_state(workspace_id, found[0], found[1]["document"], action)
                except ValueError as exc:
                    connection.rollback()
                    fallback_reason = ("stale", "stale", f"The component or its tube geometry changed since this proposal: {exc}")
                else:
                    fingerprint = next(
                        (_FINGERPRINT_RE.match(line.after or "") for line in outcome.changes
                         if line.label.endswith(" Design component")),
                        None,
                    )
                    if fingerprint is None:
                        connection.rollback()
                        fallback_reason = ("stale", "stale", "The proposal carries no component fingerprint; ask again.")
                    elif (int(fingerprint.group(1)) != provenance["component_revision"]
                          or fingerprint.group(2) != provenance["contract_digest"][:23]):
                        connection.rollback()
                        fallback_reason = (
                            "stale",
                            "stale",
                            "The Design component or its tube geometry changed after this proposal; ask again.",
                        )
                    else:
                        prior_row = connection.execute(
                            "SELECT contract_json, updated_at, updated_by FROM design_component_study_templates "
                            "WHERE component_id = ? AND regime = ?",
                            (provenance["design_component_id"], action.regime),
                        ).fetchone()
                        try:
                            record_study_template(
                                provenance["design_project_id"],
                                provenance["design_version_id"],
                                provenance["design_component_id"],
                                contract,
                                expected_revision=provenance["component_revision"],
                                expected_active_version_id=provenance["active_version_id"],
                                actor=_actor(origin),
                                connection=connection,
                            )
                        except HTTPException as exc:
                            connection.rollback()
                            fallback_reason = (
                                "stale" if exc.status_code == 409 else "refused",
                                "stale" if exc.status_code == 409 else "apply_failed",
                                str(exc.detail)[:500],
                            )
                        else:
                            recorded_revision = provenance["component_revision"] + 1
                            undo_snapshot = {
                                "kind": "study_template",
                                "project_id": provenance["design_project_id"],
                                "version_id": provenance["design_version_id"],
                                "component_id": provenance["design_component_id"],
                                "active_version_id": provenance["active_version_id"],
                                "regime": action.regime,
                                "prior_contract": (
                                    json.loads(prior_row["contract_json"]) if prior_row is not None else None
                                ),
                                "prior_updated_by": prior_row["updated_by"] if prior_row is not None else None,
                                "prior_updated_at": prior_row["updated_at"] if prior_row is not None else None,
                                "expected_revision": recorded_revision,
                            }
                            outcome.state = "applied"
                            outcome.result_revision = str(recorded_revision)
                            outcome.undo_available = True
                            _save_outcome(outcome, connection=connection, undo_snapshot=undo_snapshot)
                            connection.commit()
                            return outcome
        except ActionError:
            raise
        except Exception:
            connection.rollback()
            raise

    assert fallback_reason is not None
    outcome.state, outcome.reason_code, outcome.reason = fallback_reason
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            _save_outcome(outcome, connection=connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return outcome


def _apply_studio(workspace_id: str, outcome: ActionOutcome, request: ActionRequest,
                  origin: ActionOrigin) -> ActionOutcome:
    from app.modules.studio import service as studio

    action = request.actions[0]
    assert isinstance(action, StudioDraftAction)
    fallback_reason: tuple[Literal["stale", "refused"], str, str] | None = None

    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            prior_snapshot: dict[str, Any] | None = None
            if request.draft_id is not None:
                prior_row = connection.execute(
                    """SELECT d.contract_json, d.source, d.source_sha256, d.contract_sha256,
                              d.assumption_notes, d.test_report_json, d.updated_at,
                              m.title, m.engineering_question, m.updated_at AS spec_updated_at
                       FROM studio_drafts d
                       JOIN model_specs m ON m.id = d.model_spec_id
                       WHERE d.workspace_id = ? AND d.model_spec_id = ?""",
                    (workspace_id, request.draft_id),
                ).fetchone()
                if prior_row is not None:
                    prior_snapshot = {
                        "kind": "studio_update",
                        "model_spec_id": request.draft_id,
                        "contract_json": prior_row["contract_json"],
                        "source": prior_row["source"],
                        "source_sha256": prior_row["source_sha256"],
                        "contract_sha256": prior_row["contract_sha256"],
                        "assumption_notes": prior_row["assumption_notes"],
                        "test_report_json": prior_row["test_report_json"],
                        "updated_at": prior_row["updated_at"],
                        "title": prior_row["title"],
                        "engineering_question": prior_row["engineering_question"],
                        "spec_updated_at": prior_row["spec_updated_at"],
                    }
            result = studio.apply_proposal(
                workspace_id,
                model_spec_id=request.draft_id,
                base_revision=request.base_revision,
                category=action.category,
                name=action.name,
                engineering_question=action.engineering_question,
                contract=action.contract,
                source=action.source,
                assumptions=action.assumptions,
                actor=_actor(origin),
                request_digest=outcome.request_digest,
                connection=connection,
            )
            result_rev = studio.proposal_revision(result)
            if prior_snapshot is None:
                undo_snapshot: dict[str, Any] = {
                    "kind": "studio_create",
                    "model_spec_id": result["id"],
                    "proposal_revision": result_rev,
                }
            else:
                post_spec = connection.execute(
                    "SELECT updated_at FROM model_specs WHERE id = ? AND workspace_id = ?",
                    (result["id"], workspace_id),
                ).fetchone()
                undo_snapshot = {
                    **prior_snapshot,
                    "proposal_revision": result_rev,
                    "post_spec_updated_at": post_spec["updated_at"] if post_spec is not None else None,
                }
            outcome.state, outcome.draft_id = "applied", result["id"]
            outcome.result_revision = result_rev
            outcome.undo_available = True
            _save_outcome(outcome, connection=connection, undo_snapshot=undo_snapshot)
            connection.commit()
            return outcome
        except ActionError:
            raise
        except studio.StudioError as exc:
            connection.rollback()
            fallback_reason = ("stale" if exc.code == "studio_proposal_stale" else "refused", exc.code, exc.message)
        except (ValidationError, ValueError):
            connection.rollback()
            fallback_reason = (
                "refused",
                "studio_proposal_invalid",
                "Studio proposal did not pass owner validation.",
            )
        except Exception:
            connection.rollback()
            raise

    assert fallback_reason is not None
    outcome.state, outcome.reason_code, outcome.reason = fallback_reason
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
            _save_outcome(outcome, connection=connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return outcome


def find_local_duplicate(workspace_id: str, interaction_id: str, request: ActionRequest) -> ActionOutcome | None:
    """Return the outcome of an identical request already submitted by the same local interaction."""
    request = request.model_copy(update={"actions": _unique_actions(request)})
    digest = _digest(request.model_dump(mode="json"))
    with open_sqlite_connection() as connection:
        row = connection.execute(
            "SELECT outcome_json FROM workspace_actions WHERE workspace_id=? AND interaction_id=? AND request_digest=? "
            "AND json_extract(origin_json, '$.kind')='local' ORDER BY created_at LIMIT 1",
            (workspace_id, interaction_id, digest),
        ).fetchone()
    return ActionOutcome.model_validate_json(row["outcome_json"]) if row else None


def _unique_actions(
    request: ActionRequest,
) -> list[
    ProcessAction
    | BluecadAction
    | StudioDraftAction
    | SetKpiPreferences
    | FetchEnvironmentProfile
    | DevelopmentRecordAction
    | DecisionRecordAction
    | QueueAction
    | MemoryAction
    | LocalFileAction
    | ShellExecAction
]:
    """Drop repeated idempotent assignments, preserving repeated additive actions."""
    actions: list[
        ProcessAction
        | BluecadAction
        | StudioDraftAction
        | SetKpiPreferences
        | FetchEnvironmentProfile
        | DevelopmentRecordAction
        | DecisionRecordAction
        | QueueAction
        | MemoryAction
        | LocalFileAction
        | ShellExecAction
    ] = []
    seen: set[str] = set()
    for action in request.actions:
        if action.op not in {"set_value", "set_unit_model", "set_unit_options", "set_unit_hydraulics", "set_cfd_study_template", "set_part_param", "set_quantity_limits"}:
            actions.append(action)
            continue
        encoded = _canonical(action.model_dump(mode="json", by_alias=False))
        if encoded not in seen:
            seen.add(encoded)
            actions.append(action)
    return actions


def _target(document: dict, tag: str, kind: str | None = None) -> dict:
    item = document["objects"].get(tag) or next(
        (obj for obj in document["objects"].values() if obj["tag"] == tag), None
    )
    if item is None or kind and item["kind"] != kind:
        raise ValueError(f"Unknown {kind or 'Process object'} {tag!r}.")
    return item


def _port_index(unit_type: str, port_name: str | None, end: str) -> int:
    spec = draft.UNIT_REGISTRY[unit_type]
    ports = spec.outlets if end == "outlet" else spec.inlets
    if port_name is None:
        return 0
    if port_name not in ports:
        raise ValueError(f"{unit_type} {end} port must be one of: {', '.join(ports)}.")
    return ports.index(port_name)


def _free_place(objects: dict) -> tuple[int, int]:
    """After everything drawn; a plant longer than the drawing goes on in the row below."""
    x, y = int(max((item["x"] for item in objects.values()), default=0)) + 280, 0
    while x > 4700 and y < 4800:
        y += 400
        x = int(max((item["x"] for item in objects.values() if abs(item["y"] - y) < 200), default=-280)) + 280
    return x, y


def _next_id(objects: dict, prefix: str, ops: list | None = None) -> str:
    index = len(objects) + 1
    used = set(objects)
    for op in ops or []:
        if getattr(op, "id", None):
            used.add(op.id)
    while f"{prefix}{index}" in used:
        index += 1
    return f"{prefix}{index}"


def _next_tag(objects: dict, prefix: str, ops: list | None = None) -> str:
    used = {item["tag"] for item in objects.values()}
    used.update(tag for op in ops or [] if (tag := getattr(op, "tag", None)))
    index = 1
    while f"{prefix}{index}" in used:
        index += 1
    return f"{prefix}{index}"


def _registry_unit_type(name: str) -> str:
    """A registry type, or its operator label ("Photobioreactor (T1)", "Photobioreactor", "flash vessel")."""
    if name in draft.UNIT_REGISTRY:
        return name
    wanted = " ".join(name.lower().split())
    matches = {key for key, spec in draft.UNIT_REGISTRY.items()
               if wanted in {key.lower(), spec.label.lower(), re.sub(r"\s*\([^)]*\)$", "", spec.label).lower()}}
    if len(matches) == 1:
        return matches.pop()
    raise ValueError(f"Unsupported unit type {name!r}; supported types: {', '.join(sorted(draft.UNIT_REGISTRY))}.")


def _resolve_model_card(workspace_id: str, reference: str) -> dict:
    """A card id, else an exact unique name, resolved to its current revision and digest (spec 170)."""
    cards = bio_models.list_cards(workspace_id)
    by_id = [card for card in cards if card["id"] == reference]
    if by_id:
        return by_id[0]
    named = [card for card in cards if card["name"] == reference]
    if not named:
        # "use model card <name>" often reaches the action with the phrase's own words or quotes
        # around the name; the stripped name must still match exactly.
        stripped = re.sub(r"^(?:the\s+)?(?:model\s+)?card\s+", "", reference.strip().strip("\"'“”‘’"), flags=re.IGNORECASE)
        named = [card for card in cards if card["name"] == stripped.strip("\"'“”‘’")]
    if not named:
        raise ValueError(f"No model card has the id or exact name {reference!r}; ask the operator to create or name one "
                         "in the Biology model library.")
    if len(named) > 1:
        raise ValueError(f"Model card name {reference!r} matches more than one card; use one of these ids: "
                         f"{', '.join(card['id'] for card in named)}.")
    return named[0]


def _process_ops(document: dict, request: ActionRequest, workspace_id: str | None = None,
                 draft_id: str | None = None, pins: list[tuple[str, UnitHydraulicsPin, dict]] | None = None,
                 ) -> tuple[list[DraftOp], list[ChangeLine]]:
    """The edits of a request in order: each one sees what those before it made, so a whole plant fits in one call."""
    ops: list[DraftOp] = []
    changes: list[ChangeLine] = []
    steps: list[list[Any]] = []
    for action in request.actions:  # neighbouring values stay together: a culture is only valid whole
        if steps and action.op == "set_value" and steps[-1][-1].op == "set_value":
            steps[-1].append(action)
        else:
            steps.append([action])
    for step in steps:
        done, lines = _step_ops(document, request.model_copy(update={"actions": step}), workspace_id, draft_id, pins)
        ops.extend(done)
        changes.extend(lines)
        if step is not steps[-1]:
            document = draft.apply_ops(document, done)
    return ops, changes


def _outer_stream(document: dict, unit: dict, port_name: str | None, *, end: str,
                  tag: str | None) -> tuple[str, str, list[DraftOp]]:
    """A stream that begins or ends the plant, drawn on the free side of its unit."""
    objects = document["objects"]
    way = "inlet" if end == "target" else "outlet"
    spec = draft.UNIT_REGISTRY[unit["type"]]
    names = spec.inlets if way == "inlet" else spec.outlets
    # Energy has its own ports, counted apart.
    used = {item[end].get("port"): item["tag"] for item in objects.values() if item["kind"] == "stream"
            and item["type"] != "EnergyStream" and (item.get(end) or {}).get("unit") == unit["id"]}
    free = [index for index in range(len(names)) if index not in used]
    port = _port_index(unit["type"], port_name, way) if port_name or not free else free[0]
    if port in used:
        raise ValueError(f"That {way} of {unit['tag']} is already taken by {used[port]}; free {way}s: "
                         f"{', '.join(names[index] for index in free) or 'none'}.")
    stream_id, name = _next_id(objects, "s"), tag or _next_tag(objects, "FEED_" if end == "target" else "OUT_")
    side = -1 if end == "target" else 1
    return stream_id, name, [
        AddStream(op="add_stream", id=stream_id, tag=name, x=unit["x"] + side * 150, y=unit["y"] + 60 * port),
        DraftConnect(op="connect", stream=stream_id, end="target" if end == "target" else "source",
                     unit=unit["id"], port=port)]


_BY_JARVIS = QuantitySource(kind="jarvis", check_state="unchecked")  # the box says who filled it in


def _typed(quantity: Quantity, kind: str) -> DraftQuantity:
    """An efficiency given as 0.75 is 75 percent: the same number, in the unit the box takes."""
    if kind == "percent" and quantity.unit in {"-", "1", "fraction"} and 0 <= quantity.value <= 1:
        return DraftQuantity(value=float(f"{quantity.value * 100:.10g}"), unit="percent", source=_BY_JARVIS)
    return DraftQuantity(value=quantity.value, unit="percent" if quantity.unit == "%" else quantity.unit, source=_BY_JARVIS)


def _settings_of_new_unit(action: NewUnit | InsertUnitAfter, unit_id: str, tag: str, ops: list[DraftOp],
                          changes: list[ChangeLine]) -> None:
    """The way of working and the values given together with a new unit."""
    spec = draft.UNIT_REGISTRY[action.type]
    unknown = sorted(set(action.values) - {item.key for item in spec.params})
    if unknown:
        raise ValueError(f"{action.type} has no {', '.join(unknown)}; its values: "
                         f"{', '.join(item.key for item in spec.params) or 'none'}.")
    if action.mode and action.mode not in spec.modes:
        raise ValueError(f"{action.type} modes: {', '.join(spec.modes) or 'none'}.")
    # A value that belongs to one way of working says which one is meant.
    mode = action.mode or next((name for name in spec.modes if action.values and all(
        name in item.modes for item in spec.params if item.key in action.values)), None)
    if mode or action.values:
        ops.append(SetUnitParams(op="set_unit_params", unit=unit_id, mode=mode, values={
            key: _typed(item, next(p.kind for p in spec.params if p.key == key)) for key, item in action.values.items()}))
    if action.mode:
        changes.append(ChangeLine(label=f"{tag} mode", after=action.mode))
    changes.extend(ChangeLine(label=f"{tag} {key}", after=_display(item.model_dump())) for key, item in action.values.items())


def _step_ops(document: dict, request: ActionRequest, workspace_id: str | None = None,
              draft_id: str | None = None, pins: list[tuple[str, UnitHydraulicsPin, dict]] | None = None,
              ) -> tuple[list[DraftOp], list[ChangeLine]]:
    ops: list[DraftOp] = []
    changes: list[ChangeLine] = []
    objects = document["objects"]
    culture_updates: dict[str, dict[str, DraftQuantity]] = {}
    for action in request.actions:
        if action.op in {"duplicate_part", "set_part_param", "move_part", "delete_part"}:
            raise ValueError("BLUECAD actions cannot execute on the Process surface.")
        if action.op == "set_unit_model":
            target = _target(document, action.unit, "unit")
            if target["type"] not in {"PhotobioreactorT1", "ShearExposure"}:
                raise ValueError(
                    f"{target['tag']} is a {target['type']}; only Photobioreactor (T1) and ShearExposure pin a model card."
                )
            if workspace_id is None:
                raise ValueError("Model cards require a workspace context.")
            card = _resolve_model_card(workspace_id, action.card)
            pin = {"card_id": card["id"], "card_revision": card["revision"], "card_digest": card["digest"]}
            ops.append(DraftSetUnitModel(op="set_unit_model", unit=target["id"], model=UnitModelPin(**pin)))
            current = target.get("model") or {}
            changes.append(ChangeLine(
                label=f"{target['tag']} biological model card",
                before=_pinned_card_label(workspace_id, current),
                after=_card_label(card)))
        elif action.op == "set_unit_options":
            target = _target(document, action.unit, "unit")
            declaration = spec_for(target)
            if not declaration.options:
                raise ValueError(f"{target['tag']} ({target['type']}) has no configurable options.")
            ops.append(SetUnitParams(op="set_unit_params", unit=target["id"], options=dict(action.options)))
            current_opts = target.get("options") or {}
            for key, val in sorted(action.options.items()):
                changes.append(ChangeLine(
                    label=f"{target['tag']} option {key}",
                    before=str(current_opts.get(key)) if key in current_opts else None,
                    after=str(val) if val is not None else "none",
                ))
        elif action.op == "set_unit_hydraulics":
            target = _target(document, action.unit, "unit")
            if target["type"] != "PhotobioreactorT1":
                raise ValueError(f"{target['tag']} is a {target['type']}; only a Photobioreactor (T1) pins a hydraulics model.")
            hyd_current = target.get("hydraulics_model")
            hyd_before = _hydraulics_label(hyd_current) if hyd_current else "literature correlation"
            if action.reduced_model is None:
                ops.append(DraftSetUnitHydraulics(op="set_unit_hydraulics", unit=target["id"], hydraulics=None))
                hyd_after = "literature correlation"
            else:
                if workspace_id is None or draft_id is None:
                    raise ValueError("Hydraulics models require a workspace and draft context.")
                from app.modules.workspaces.design_components import (
                    HydraulicsPinRefused,
                    resolve_process_hydraulics_pin,
                )

                try:
                    hyd_pin, hyd_provenance = resolve_process_hydraulics_pin(
                        workspace_id, draft_id, target["id"], action.reduced_model, action.out_of_range)
                except HydraulicsPinRefused as error:
                    raise ValueError(str(error)) from error
                ops.append(DraftSetUnitHydraulics(op="set_unit_hydraulics", unit=target["id"], hydraulics=hyd_pin))
                if pins is not None:
                    pins.append((target["id"], hyd_pin, hyd_provenance))
                hyd_after = f"CFD reduced model {hyd_pin.reduced_model_version_id}"
            changes.append(ChangeLine(label=f"{target['tag']} hydraulics model", before=hyd_before, after=hyd_after))
        elif action.op == "set_reaction":
            target = _target(document, action.unit, "unit")
            if target["type"] not in {"PFR", "CSTR"}:
                raise ValueError(f"{target['tag']} is not a kinetic reactor (PFR or CSTR).")
            try:
                reaction = KineticReaction.model_validate(action.reaction)
            except ValidationError as error:
                # Operator-facing refusal: name the fields, never pydantic's developer text.
                # A model-level rule has no field location; its own message is the actionable part.
                fields = sorted({".".join(str(part) for part in item["loc"]).replace("_", " ")
                                 or str(item["msg"]).removeprefix("Value error, ") for item in error.errors()})
                raise ValueError(f"The reaction for {target['tag']} is incomplete or invalid: "
                                 f"check {', '.join(fields[:6])}.") from None
            current = (document.get("reactions") or {}).get(action.reaction_id)
            ops.append(SetReactorReaction(op="set_reactor_reaction", unit=target["id"],
                                          reaction_id=action.reaction_id, reaction=reaction))
            changes.append(ChangeLine(label=f"{target['tag']} reaction {action.reaction_id}",
                                      before=(current or {}).get("name"), after=reaction.name))
        elif action.op == "set_value":
            target = _target(document, action.target)
            before: Any
            after: Any
            if target["kind"] == "stream":
                culture_fields = {"biomass", "nitrogen", "phosphorus", "oxygen", "dic", "ph", "salinity"}
                supported = {"temperature", "pressure", "mass_flow", "molar_flow", "vapor_fraction", "composition"} | culture_fields
                if action.property not in supported:
                    raise ValueError(
                        "Streams support temperature, pressure, mass_flow, molar_flow, vapor_fraction, composition and feed culture fields."
                    )
                value = action.value
                if action.property in culture_fields:
                    if target["type"] == "EnergyStream" or target.get("source") is not None:
                        raise ValueError("Culture can only be set on a material feed. Computed streams are read-only.")
                    stream_id = target["id"]
                    if stream_id not in culture_updates:
                        original = target.get("spec", {}).get("culture")
                        culture_updates[stream_id] = {
                            key: DraftQuantity(
                                value=quantity["value"],
                                unit=quantity["unit"],
                                source=quantity.get("source"),
                            )
                            for key, quantity in (original or {}).items()
                        }
                    if value is None:
                        culture_updates[stream_id].pop(action.property, None)
                    elif isinstance(value, Quantity):
                        culture_updates[stream_id][action.property] = _typed(value, "")
                    else:
                        raise ValueError("Culture fields require a numeric value and unit, or null to mark unknown.")
                    before = target.get("spec", {}).get("culture", {}).get(action.property)
                    after = value.model_dump() if isinstance(value, Quantity) else None
                elif action.property == "composition":
                    if not isinstance(value, dict):
                        raise ValueError("Stream composition must be a compound fraction map.")
                    ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], composition=value))
                elif isinstance(value, Quantity):
                    quantity = _typed(value, "")
                    if action.property == "temperature":
                        ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], temperature=quantity))
                    elif action.property == "pressure":
                        ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], pressure=quantity))
                    elif action.property == "mass_flow":
                        ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], mass_flow=quantity))
                    elif action.property == "molar_flow":
                        ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], molar_flow=quantity))
                    elif action.property == "vapor_fraction":
                        ops.append(SetStreamSpec(op="set_stream_spec", stream=target["id"], vapor_fraction=quantity))
                else:
                    raise ValueError("Stream values must include a numeric value and unit.")
                before = target.get("spec", {}).get(action.property)
                after = value.model_dump() if isinstance(value, Quantity) else value
            elif target["kind"] == "unit" and action.property == "mode":
                modes = list(spec_for(target).modes)
                if action.value not in modes:
                    raise ValueError(f"{target['type']} modes: {', '.join(modes) or 'none'}.")
                ops.append(SetUnitParams(op="set_unit_params", unit=target["id"], mode=str(action.value)))
                before, after = target.get("mode"), str(action.value)
            elif target["kind"] == "unit":
                supported = {p.key for p in spec_for(target).params}
                if action.property not in supported:
                    raise ValueError(
                        f"{target['type']} supports parameters: {', '.join(sorted(supported)) or 'none'}; kinetics is unsupported."
                    )
                if not isinstance(action.value, Quantity):
                    raise ValueError("Unit parameter values must include a numeric value and unit.")
                quantity = _typed(action.value, next(p.kind for p in spec_for(target).params if p.key == action.property))
                ops.append(SetUnitParams(op="set_unit_params", unit=target["id"], values={action.property: quantity}))
                before = target.get("params", {}).get(action.property)
                after = quantity.model_dump()
            else:
                raise ValueError("This Process object cannot be edited.")
            changes.append(
                ChangeLine(
                    label=f"{target['tag']} {action.property}",
                    before=_display(before),
                    after=_display(after) or str(after),
                )
            )
        elif action.op == "set_quantity_limits":
            target = _target(document, action.target)
            if target["kind"] not in {"unit", "stream"}:
                raise ValueError("Quantity limits can only be set on units or streams.")
            ops.append(SetQuantityLimits(op="set_quantity_limits", object_id=target["id"], limits=action.limits))
            existing_limits = target.get("limits") or {}
            for qty, lim in sorted(action.limits.items()):
                before_lim = existing_limits.get(qty)
                before_text = f"{before_lim.get('min')}..{before_lim.get('max')} {before_lim.get('unit')}" if before_lim else "none"
                after_text = "removed" if lim is None else f"{lim.min}..{lim.max} {lim.unit}"
                changes.append(ChangeLine(label=f"{target['tag']} limit {qty}", before=before_text, after=after_text))
        elif action.op == "add_unit":
            action = action.model_copy(update={"type": _registry_unit_type(action.type)})
            near = _target(document, action.near, "unit") if action.near else None
            tag = action.tag or _next_tag(objects, f"{action.type}_", ops)
            unit_id = _next_id(objects, "u", ops)
            place = (near["x"] + 120, near["y"]) if near else _free_place(objects)
            ops.append(
                AddUnit(
                    op="add_unit",
                    id=unit_id,
                    type=action.type,
                    tag=tag,
                    x=min(5000, place[0]),
                    y=place[1],
                )
            )
            changes.append(ChangeLine(label=f"{tag} — new {action.type}", after="added"))
            _settings_of_new_unit(action, unit_id, tag, ops, changes)
        elif action.op == "set_fluid":
            ops.append(SetThermo(op="set_thermo", compounds=action.compounds, property_package=action.property_package))
            if action.compounds:
                changes.append(ChangeLine(label="Fluid", before=", ".join(document["compounds"]) or None,
                                          after=", ".join(action.compounds)))
            if action.property_package:
                changes.append(ChangeLine(label="Property package", before=document["property_package"],
                                          after=action.property_package))
        elif action.op == "add_feed":
            unit = _target(document, action.to, "unit")
            stream_id, tag, made = _outer_stream(document, unit, action.to_port, end="target", tag=action.tag)
            ops.extend(made)
            changes.append(ChangeLine(label=f"{tag} — feed", after=f"→ {unit['tag']}"))
            if action.values or action.composition:
                ops.append(SetStreamSpec.model_validate({"op": "set_stream_spec", "stream": stream_id, **(
                    {"composition": action.composition} if action.composition else {}), **{
                        key: _typed(item, "").model_dump() for key, item in action.values.items()}}))
                changes.extend(ChangeLine(label=f"{tag} {key}", after=_display(item.model_dump()))
                               for key, item in action.values.items())
                if action.composition:
                    changes.append(ChangeLine(label=f"{tag} composition", after=str(action.composition)))
        elif action.op == "add_product":
            unit = _target(document, action.source, "unit")
            _stream_id, tag, made = _outer_stream(document, unit, action.source_port, end="source", tag=action.tag)
            ops.extend(made)
            changes.append(ChangeLine(label=f"{tag} — product", after=f"{unit['tag']} →"))
        elif action.op == "insert_unit_after":
            action = action.model_copy(update={"type": _registry_unit_type(action.type)})
            upstream = _target(document, action.after, "unit")
            outlets = [
                stream
                for stream in objects.values()
                if stream["kind"] == "stream"
                and stream["type"] != "EnergyStream"
                and (stream.get("source") or {}).get("unit") == upstream["id"]
            ]
            if len(outlets) != 1:
                raise ValueError(
                    f"Cannot insert after {upstream['tag']}: expected one material outlet stream, found {len(outlets)}."
                )
            outlet = outlets[0]
            target_end = outlet.get("target")
            new_tag = action.tag or _next_tag(objects, f"{action.type}_", ops)
            new_unit_id = _next_id(objects, "u", ops)
            stream_tag = _next_tag(objects, "S_auto", ops)
            stream_id = _next_id(objects, "s", ops)
            near = {"x": upstream["x"], "y": upstream["y"]}
            # What comes after makes room, so the new unit never lands on it.
            ops.extend(Move(op="move", id=item["id"], x=min(5000, int(item["x"]) + 160), y=int(item["y"]))
                       for item in objects.values() if item["x"] > near["x"])
            ops.extend(
                [
                    AddUnit(
                        op="add_unit", id=new_unit_id, type=action.type, tag=new_tag, x=min(5000, near["x"] + 160), y=near["y"]
                    ),
                    AddStream(op="add_stream", id=stream_id, tag=stream_tag, x=min(5000, near["x"] + 80), y=near["y"]),
                    Disconnect(op="disconnect", stream=outlet["id"], end="source"),
                    DraftConnect(
                        op="connect",
                        stream=stream_id,
                        end="source",
                        unit=upstream["id"],
                        port=(outlet.get("source") or {}).get("port", 0),
                    ),
                    DraftConnect(op="connect", stream=stream_id, end="target", unit=new_unit_id, port=0),
                    DraftConnect(op="connect", stream=outlet["id"], end="source", unit=new_unit_id, port=0),
                ]
            )
            if target_end:
                ops.append(
                    DraftConnect(
                        op="connect",
                        stream=outlet["id"],
                        end="target",
                        unit=target_end["unit"],
                        port=target_end["port"],
                    )
                )
            changes.append(
                ChangeLine(
                    label=f"{new_tag} — inserted after {upstream['tag']}",
                    after=f"{stream_tag} → {new_tag} → {outlet['tag']}",
                )
            )
            _settings_of_new_unit(action, new_unit_id, new_tag, ops, changes)
        elif action.op == "connect":
            source = _target(document, action.source, "unit")
            target = _target(document, action.to, "unit")
            source_port = _port_index(source["type"], action.source_port, "outlet")
            target_port = _port_index(target["type"], action.to_port, "inlet")
            tag = _next_tag(objects, "S_auto", ops)
            stream_id = _next_id(objects, "s", ops)
            ops.extend(
                [
                    AddStream(
                        op="add_stream",
                        id=stream_id,
                        tag=tag,
                        x=(source["x"] + target["x"]) // 2,
                        y=(source["y"] + target["y"]) // 2,
                    ),
                    DraftConnect(op="connect", stream=stream_id, end="source", unit=source["id"], port=source_port),
                    DraftConnect(op="connect", stream=stream_id, end="target", unit=target["id"], port=target_port),
                ]
            )
            changes.append(ChangeLine(label=f"{tag} — connection", after=f"{source['tag']} → {target['tag']}"))
        elif action.op == "disconnect":
            stream = _target(document, action.stream, "stream")
            for end in ("source", "target"):
                if stream.get(end):
                    ops.append(Disconnect(op="disconnect", stream=stream["id"], end=end))
            changes.append(ChangeLine(label=f"{stream['tag']} connection", after="disconnected"))
        elif action.op == "mirror":
            target = _target(document, action.target, "unit")
            ops.append(
                SetOrientation(
                    op="set_orientation",
                    id=target["id"],
                    flip_y=action.axis == "horizontal",
                    flip_x=action.axis == "vertical",
                )
            )
            changes.append(ChangeLine(label=f"{target['tag']} orientation", after=f"mirrored {action.axis}"))
        elif action.op == "move":
            target = _target(document, action.target)
            ops.append(
                Move(
                    op="move",
                    id=target["id"],
                    x=max(-5000, min(5000, int(target["x"] + action.dx))),
                    y=max(-5000, min(5000, int(target["y"] + action.dy))),
                )
            )
            changes.append(
                ChangeLine(
                    label=f"{target['tag']} position",
                    after=f"({int(target['x'] + action.dx)}, {int(target['y'] + action.dy)})",
                )
            )
        elif action.op == "rename":
            target = _target(document, action.target)
            ops.append(Rename(op="rename", id=target["id"], tag=action.new_tag))
            changes.append(ChangeLine(label=f"{target['tag']} tag", before=target["tag"], after=action.new_tag))
        elif action.op == "delete":
            target = _target(document, action.target)
            ops.append(Delete(op="delete", id=target["id"]))
            changes.append(
                ChangeLine(label=f"{target['tag']} — delete {target['type']}", before="present", after="deleted")
            )
        elif action.op == "group_units":
            member_ids = [_target(document, tag, "unit")["id"] for tag in action.members]
            entry_id = _target(document, action.entry_unit, "unit")["id"]
            exit_id = _target(document, action.exit_unit, "unit")["id"]
            ops.append(
                DraftGroupUnits(
                    op="group_units",
                    name=action.name,
                    members=member_ids,
                    entry=GroupPort(unit=entry_id, port=action.entry_port, kind=action.entry_kind),
                    exit=GroupPort(unit=exit_id, port=action.exit_port, kind=action.exit_kind),
                    collapsed=action.collapsed,
                )
            )
            changes.append(ChangeLine(label=f"Group {action.name}", after=f"{len(member_ids)} units"))
        elif action.op == "ungroup_units":
            groups = document.get("groups") or {}
            match = next(
                ((gid, grp) for gid, grp in groups.items() if gid == action.group or grp["name"] == action.group),
                None,
            )
            if match is None:
                raise ValueError(f"Group {action.group!r} was not found.")
            gid, grp = match
            ops.append(DraftUngroupUnits(op="ungroup_units", group_id=gid))
            changes.append(ChangeLine(label=f"Group {grp['name']}", before="grouped", after="ungrouped"))
        elif action.op == "duplicate_group":
            groups = document.get("groups") or {}
            match = next(
                ((gid, grp) for gid, grp in groups.items() if gid == action.target or grp["name"] == action.target),
                None,
            )
            if match is not None:
                gid, _grp = match
                ops.append(
                    DraftDuplicateGroup(
                        op="duplicate_group",
                        source_group_id=gid,
                        mode=action.mode,
                        copies=action.copies,
                    )
                )
            else:
                target = _target(document, action.target, "unit")
                ops.append(
                    DraftDuplicateGroup(
                        op="duplicate_group",
                        source_unit_id=target["id"],
                        mode=action.mode,
                        copies=action.copies,
                    )
                )
            changes.append(ChangeLine(label=f"Duplicate {action.target}", after=f"{action.copies}x {action.mode}"))
    for stream_id, culture in culture_updates.items():
        if "biomass" not in culture or "salinity" not in culture:
            raise ValueError("Creating or keeping a culture section requires biomass and salinity in the same action request.")
        ops.append(SetStreamCulture(op="set_stream_culture", stream=stream_id, culture=culture))
    if not ops:
        raise ValueError("No supported Process operations were supplied.")
    return ops, changes


def _display(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict) and "value" in value and "unit" in value:
        return f"{value['value']} {value['unit']}"
    return str(value)


def _actor(origin: ActionOrigin) -> str:
    if origin.kind == "relay":
        return f"agent:relay:{origin.relay_run_id}"
    return f"agent:local:{origin.thread_id}/{origin.interaction_id}"


def _record_pins(pins: list[tuple[str, UnitHydraulicsPin, dict]], draft_id: str, revision: str,
                 origin: ActionOrigin) -> None:
    """Design component history; no sqlite write transaction was held across the draft patch."""
    from app.modules.workspaces.design_components import record_process_hydraulics_pin

    for unit_id, pin, provenance in pins:
        try:
            record_process_hydraulics_pin(provenance, draft_id=draft_id, unit_id=unit_id, pin=pin,
                                          draft_revision=revision, actor=_actor(origin))
        except Exception:  # noqa: BLE001 - the draft change is already durable; history is best-effort
            logging.getLogger(__name__).exception("Design hydraulics pin history event failed")


def apply(workspace_id: str, action_id: str) -> ActionOutcome:
    row = _row(workspace_id, action_id)
    outcome = ActionOutcome.model_validate_json(row["outcome_json"])
    if outcome.state != "proposed":
        raise ActionError("action_not_proposed", "Only proposed actions can be applied.", 409)
    request = ActionRequest.model_validate_json(row["request_json"])
    if outcome.surface == "versions":
        return _apply_versions(workspace_id, outcome, request)
    origin = ActionOrigin.model_validate_json(row["origin_json"])
    if outcome.surface == "studio":
        return _apply_studio(workspace_id, outcome, request, origin)
    if outcome.surface == "queue":
        from app.modules.workspace_actions.queue_actions import apply_queue

        return apply_queue(workspace_id, outcome, request)
    if outcome.surface == "local_files":
        from app.modules.workspace_actions.local_file_actions import apply_local_files

        return apply_local_files(workspace_id, outcome, request)
    if outcome.surface == "local_shell":
        from app.modules.workspace_actions.local_shell_actions import apply_local_shell

        return apply_local_shell(workspace_id, outcome, request)
    if outcome.surface == "process" and request.actions[0].op == "set_cfd_study_template":
        return _apply_study_template(workspace_id, outcome, request, origin)
    # Claim the proposal before any owner mutation. The outcome JSON remains proposed
    # during execution; the durable state column prevents another request from racing.
    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='applying' WHERE id=? AND workspace_id=? AND state='proposed'",
            (action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("action_not_proposed", "Action is not proposed or is already being applied.", 409)
    if outcome.surface == "environment":
        from app.modules.environment import profiles as env_profiles
        from app.modules.environment import weather_fetch

        action = request.actions[0]
        assert isinstance(action, FetchEnvironmentProfile)
        try:
            profile = weather_fetch.fetch_weather_profile(
                workspace_id,
                source=action.source,
                start_date=action.start_date,
                end_date=action.end_date,
                latitude=action.latitude,
                longitude=action.longitude,
                name=action.name,
            )
            outcome.state = "applied"
            outcome.result_revision = profile["digest"]
            outcome.undo_available = True
            outcome.summary = f"Fetched {action.source} profile {profile['name']}."
            outcome.changes = [
                ChangeLine(
                    label=f"Environment profile ({profile['name']})",
                    before=None,
                    after=profile["digest"],
                )
            ]
        except env_profiles.EnvironmentProfileError as exc:
            outcome.state, outcome.reason_code, outcome.reason = "refused", "invalid_action", str(exc)[:500]
        except Exception as exc:
            outcome.state, outcome.reason_code, outcome.reason = "refused", "apply_failed", str(exc)[:500]
        _save_outcome(outcome)
        return outcome
    if outcome.surface == "bluecad":
        if request.actions[0].op == "freecad_set_params":
            from app.modules.bluecad import freecad_params
            from app.modules.bluecad.freecad_bridge import FreecadBridgeError

            fc_action = request.actions[0]
            try:
                res = freecad_params.apply_spreadsheet_params(
                    workspace_id,
                    fc_action.document,
                    fc_action.sheet,
                    [item.model_dump() for item in fc_action.edits],
                    source="chat",
                    snapshot_digest=fc_action.snapshot_digest,
                )
            except FreecadBridgeError as exc:
                if exc.code == "FREECAD_STALE_PREVIEW":
                    outcome.state, outcome.reason_code, outcome.reason = "stale", exc.code, str(exc)
                else:
                    outcome.state, outcome.reason_code, outcome.reason = "refused", exc.code, str(exc)
            else:
                if res["outcome"].get("success") is True:
                    outcome.state = "applied"
                    outcome.result_revision = fc_action.snapshot_digest or f"{fc_action.document}.{fc_action.sheet}"
                    outcome.undo_available = False
                else:
                    outcome.state = "refused"
                    outcome.reason_code = res["outcome"].get("error_code") or "FREECAD_RECOMPUTE_FAILED"
                    outcome.reason = res.get("message") or "FreeCAD recompute failed."
            _save_outcome(outcome)
            return outcome
        try:
            is_new_draft = request.base_revision == "new" and request.actions[0].op in {"render_sketch", "create_draft"}
            if not is_new_draft:
                candidate = get_candidate(workspace_id, request.base_revision)
                if candidate is None or candidate.status != "valid":
                    outcome.state, outcome.reason_code, outcome.reason = (
                        "stale",
                        "stale",
                        "Base candidate is no longer valid.",
                    )
                    _save_outcome(outcome)
                    return outcome
            from app.modules.workspace_actions.bluecad_actions import execute_bluecad

            outcome.child_candidate_id = execute_bluecad(workspace_id, request, origin, outcome.request_digest)
            outcome.state, outcome.undo_available = "applied", True
        except Exception as exc:
            outcome.state, outcome.reason_code, outcome.reason = "refused", "build_failed", str(exc)
        _save_outcome(outcome)
        return outcome
    first = request.base_revision == NEW_FLOWSHEET
    found = _first_flowsheet(workspace_id) if first else _find_draft(
        workspace_id, revision=request.base_revision, draft_id=request.draft_id)
    if not found:
        outcome.state, outcome.reason_code, outcome.reason = "stale", "stale", "Process draft head has moved."
    else:
        draft_id, record = found
        try:
            pins: list[tuple[str, UnitHydraulicsPin, dict]] = []
            ops, derived = _process_ops(record["document"], request, workspace_id, draft_id, pins)
            proposed = {line.label: line.after for line in outcome.changes
                        if line.label.endswith(" biological model card")}
            moved = [line.label for line in derived
                     if line.label in proposed and line.after != proposed[line.label]]
            if moved:
                # A card revision moved between proposal and Apply: never pin a different one silently.
                outcome.state, outcome.reason_code = "stale", "stale"
                outcome.reason = "The model card changed after this proposal; ask again to pin its current revision."
                _save_outcome(outcome)
                return outcome
            if first:
                request = _open_first_flowsheet(workspace_id, request)
                draft_id, outcome.base_revision = str(request.draft_id), request.base_revision
            updated = draft.patch(
                workspace_id,
                draft_id,
                request.base_revision,
                ops,
                actor=_actor(origin),
                provenance={"action_request_digest": outcome.request_digest},
            )
            outcome.state, outcome.result_revision, outcome.draft_id = "applied", updated["revision"], draft_id
            outcome.undo_available = True
            _record_pins(pins, draft_id, updated["revision"], origin)
        except draft.DraftError as exc:
            outcome.state, outcome.reason_code, outcome.reason = "stale", exc.code, str(exc)
        except Exception as exc:
            outcome.state, outcome.reason_code, outcome.reason = "refused", "apply_failed", str(exc)[:500]
    _save_outcome(outcome)
    return outcome


def dismiss(workspace_id: str, action_id: str) -> ActionOutcome:
    row = _row(workspace_id, action_id)
    outcome = ActionOutcome.model_validate_json(row["outcome_json"])
    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='dismissing' WHERE id=? AND workspace_id=? AND state='proposed'",
            (action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed or outcome.state != "proposed":
        raise ActionError("action_not_proposed", "Only proposed actions can be dismissed.", 409)
    outcome.state = "dismissed"
    outcome.updated_at = _now()
    _save_outcome(outcome)
    return outcome


def _undo_versions(workspace_id: str, outcome: ActionOutcome) -> ActionOutcome:
    from app.modules.workspaces import kpi_preferences

    if not outcome.result_revision:
        raise ActionError("undo_unavailable", "Action revision details are unavailable.", 409)
    try:
        target_rev = None if outcome.base_revision == "none" else int(outcome.base_revision)
        expected_rev = int(outcome.result_revision)
    except ValueError as exc:
        raise ActionError("undo_unavailable", "Action revision details are unavailable.", 409) from exc

    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("undo_unavailable", "This action is already being undone.", 409)
            project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
            head = kpi_preferences.current(project_id, connection=connection)
            if head is None or head.revision != expected_rev:
                raise kpi_preferences.KpiPreferenceStaleError(
                    str(head.revision) if head is not None else "none",
                    str(expected_rev),
                )
            if target_rev is None:
                restored = kpi_preferences.clear(
                    project_id,
                    expected_rev,
                    origin="chat",
                    action_id=outcome.action_id,
                    connection=connection,
                )
            else:
                restored = kpi_preferences.restore(
                    project_id,
                    target_rev,
                    origin="chat",
                    action_id=outcome.action_id,
                    expected_result_revision=expected_rev,
                    connection=connection,
                )
            outcome.state = "undone"
            outcome.undo_available = False
            outcome.result_revision = str(restored.revision)
            _save_outcome(outcome, connection=connection)
            connection.commit()
            return outcome
        except ActionError:
            raise
        except kpi_preferences.KpiPreferenceStaleError as exc:
            connection.rollback()
            _finalize_stale_undo(outcome, str(exc))
            raise ActionError("stale", str(exc), 409) from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc


def _undo_study_template(workspace_id: str, outcome: ActionOutcome, row: sqlite3.Row) -> ActionOutcome:
    from fastapi import HTTPException

    from app.modules.workspaces.design_components import restore_study_template

    raw_snapshot = row["undo_snapshot_json"]
    if not raw_snapshot:
        raise ActionError("undo_unavailable", "Study template undo snapshot is unavailable.", 409)
    snapshot = json.loads(raw_snapshot)
    if snapshot.get("kind") != "study_template":
        raise ActionError("undo_unavailable", "Study template undo snapshot is invalid.", 409)
    origin = ActionOrigin.model_validate_json(row["origin_json"])
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("undo_unavailable", "This action is already being undone.", 409)
            try:
                restore_study_template(
                    snapshot["project_id"],
                    snapshot["version_id"],
                    snapshot["component_id"],
                    snapshot["regime"],
                    snapshot["prior_contract"],
                    snapshot["expected_revision"],
                    expected_active_version_id=snapshot.get("active_version_id"),
                    actor=_actor(origin),
                    contract_updated_by=snapshot.get("prior_updated_by"),
                    contract_updated_at=snapshot.get("prior_updated_at"),
                    connection=connection,
                )
            except HTTPException as exc:
                connection.rollback()
                code = "stale" if exc.status_code == 409 else "undo_failed"
                if code == "stale":
                    _finalize_stale_undo(outcome, str(exc.detail))
                raise ActionError(code, str(exc.detail), 409) from exc
            outcome.state = "undone"
            outcome.undo_available = False
            outcome.result_revision = str(snapshot["expected_revision"] + 1)
            _save_outcome(outcome, connection=connection)
            connection.commit()
            return outcome
        except ActionError:
            raise
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc


def _undo_studio(workspace_id: str, outcome: ActionOutcome, row: sqlite3.Row) -> ActionOutcome:
    from app.modules.modeling.project_knowledge_owner import ProjectKnowledgeOwnerError
    from app.modules.studio import service as studio

    raw_snapshot = row["undo_snapshot_json"]
    if not raw_snapshot:
        raise ActionError("undo_unavailable", "Studio undo snapshot is unavailable.", 409)
    snapshot = json.loads(raw_snapshot)
    kind = snapshot.get("kind")
    if kind not in {"studio_create", "studio_update"}:
        raise ActionError("undo_unavailable", "Studio undo snapshot is invalid.", 409)
    origin = ActionOrigin.model_validate_json(row["origin_json"])
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise ActionError("undo_unavailable", "This action is already being undone.", 409)
            if kind == "studio_create":
                restored = studio.archive_created_draft(
                    workspace_id,
                    snapshot["model_spec_id"],
                    snapshot,
                    actor=_actor(origin),
                    connection=connection,
                )
            else:
                restored = studio.restore_draft_snapshot(
                    workspace_id,
                    snapshot["model_spec_id"],
                    snapshot,
                    actor=_actor(origin),
                    connection=connection,
                )
            outcome.state = "undone"
            outcome.undo_available = False
            outcome.result_revision = studio.proposal_revision(restored)
            _save_outcome(outcome, connection=connection)
            connection.commit()
            return outcome
        except ActionError:
            raise
        except studio.StudioError as exc:
            connection.rollback()
            code = "stale" if exc.code == "studio_proposal_stale" else "undo_conflict"
            if code == "stale":
                _finalize_stale_undo(outcome, exc.message)
            raise ActionError(code, exc.message, 409) from exc
        except ProjectKnowledgeOwnerError as exc:
            connection.rollback()
            code = "stale" if exc.code == "owner_stale" else "undo_conflict"
            if code == "stale":
                _finalize_stale_undo(outcome, exc.message)
            raise ActionError(code, exc.message, 409) from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc


def undo(workspace_id: str, action_id: str) -> ActionOutcome:
    row = _row(workspace_id, action_id)
    outcome = ActionOutcome.model_validate_json(row["outcome_json"])
    if outcome.state != "applied" or not outcome.undo_available:
        raise ActionError("undo_unavailable", "This action has no available undo.", 409)
    if outcome.surface == "versions":
        return _undo_versions(workspace_id, outcome)
    if outcome.surface == "studio":
        return _undo_studio(workspace_id, outcome, row)
    if outcome.surface == "development":
        from app.modules.workspace_actions.records_actions import undo_development

        return undo_development(workspace_id, outcome, row)
    if outcome.surface == "decisions":
        from app.modules.workspace_actions.records_actions import undo_decisions

        return undo_decisions(workspace_id, outcome, row)
    if outcome.surface == "queue":
        from app.modules.workspace_actions.queue_actions import undo_queue

        return undo_queue(workspace_id, outcome, row)
    if outcome.surface == "memory":
        from app.modules.workspace_actions.memory_actions import undo_memory

        return undo_memory(workspace_id, outcome, row)
    if outcome.surface == "local_files":
        from app.modules.workspace_actions.local_file_actions import undo_local_files

        return undo_local_files(workspace_id, outcome, row)
    request = ActionRequest.model_validate_json(row["request_json"])
    if outcome.surface == "process" and request.actions[0].op == "set_cfd_study_template":
        return _undo_study_template(workspace_id, outcome, row)
    with open_sqlite_connection() as connection:
        claimed = connection.execute(
            "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
            (action_id, workspace_id),
        ).rowcount == 1
        connection.commit()
    if not claimed:
        raise ActionError("undo_unavailable", "This action is already being undone.", 409)
    if outcome.surface == "environment":
        from app.modules.environment import profiles as env_profiles

        try:
            env_profiles.delete_profile(workspace_id, outcome.result_revision or "")
        except Exception as exc:
            _save_outcome(outcome)
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc
    elif outcome.surface == "bluecad":
        from app.modules.bluecad.ledger import archive_candidate

        try:
            archive_candidate(workspace_id, outcome.child_candidate_id or "")
        except ValueError as exc:
            _save_outcome(outcome)
            raise ActionError("undo_conflict", str(exc), 409) from exc
        except Exception as exc:
            _save_outcome(outcome)
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc
    else:
        if not outcome.result_revision or not outcome.draft_id:
            _save_outcome(outcome)
            raise ActionError("undo_unavailable", "Action revision details are unavailable.", 409)
        try:
            head = draft.projection(workspace_id, outcome.draft_id)["revision"]
            # A revision is its number and its content: after undoing a later change the content is back to this one's.
            if head.partition(":")[2] != outcome.result_revision.partition(":")[2]:
                _save_outcome(outcome)
                raise ActionError("stale", "The flowsheet changed after this action. Undo the later changes first, or "
                                           "restore an earlier revision from the page.", 409)
            draft.restore(workspace_id, outcome.draft_id, head, outcome.base_revision)
        except ActionError:
            raise
        except Exception as exc:
            _save_outcome(outcome)
            raise ActionError("undo_failed", str(exc)[:500], 409) from exc
    outcome.state, outcome.undo_available = "undone", False
    outcome.updated_at = _now()
    _save_outcome(outcome)
    return outcome


def _row(workspace_id: str, action_id: str):
    with open_sqlite_connection() as connection:
        row = connection.execute(
            "SELECT * FROM workspace_actions WHERE workspace_id=? AND id=?", (workspace_id, action_id)
        ).fetchone()
    if row is None:
        raise ActionError("action_not_found", "Workspace action was not found.", 404)
    return row


def get(workspace_id: str, action_id: str) -> ActionOutcome:
    return ActionOutcome.model_validate_json(_row(workspace_id, action_id)["outcome_json"])


def _finalize_stale_undo(outcome: ActionOutcome, reason: str) -> None:
    """Persist stale undo finality: action stays applied with undo_available=False."""
    outcome.state = "applied"
    outcome.undo_available = False
    outcome.reason_code = "stale"
    outcome.reason = reason[:500]
    _save_outcome(outcome)


def _save_outcome(
    outcome: ActionOutcome,
    connection: sqlite3.Connection | None = None,
    *,
    undo_snapshot: dict[str, Any] | None = None,
) -> None:
    outcome.updated_at = _now()
    if undo_snapshot is not None:
        sql = (
            "UPDATE workspace_actions SET state=?,outcome_json=?,undo_snapshot_json=?,updated_at=? "
            "WHERE id=? AND workspace_id=?"
        )
        params: tuple[Any, ...] = (
            outcome.state,
            outcome.model_dump_json(),
            _canonical(undo_snapshot),
            outcome.updated_at,
            outcome.action_id,
            outcome.workspace_id,
        )
    else:
        sql = "UPDATE workspace_actions SET state=?,outcome_json=?,updated_at=? WHERE id=? AND workspace_id=?"
        params = (
            outcome.state,
            outcome.model_dump_json(),
            outcome.updated_at,
            outcome.action_id,
            outcome.workspace_id,
        )
    if connection is not None:
        connection.execute(sql, params)
        return
    with open_sqlite_connection() as own_connection:
        own_connection.execute(sql, params)
        own_connection.commit()


def list_for(
    workspace_id: str, *, thread_id: str, interaction_id: str | None = None, relay_run_id: str | None = None
) -> list[ActionOutcome]:
    clauses, args = ["workspace_id=?", "thread_id=?"], [workspace_id, thread_id]
    if interaction_id:
        clauses.append("interaction_id=?")
        args.append(interaction_id)
    if relay_run_id:
        clauses.append("relay_run_id=?")
        args.append(relay_run_id)
    with open_sqlite_connection() as connection:
        rows = connection.execute(
            "SELECT outcome_json FROM workspace_actions WHERE " + " AND ".join(clauses) + " ORDER BY created_at", args
        ).fetchall()
    return [ActionOutcome.model_validate_json(row["outcome_json"]) for row in rows]
