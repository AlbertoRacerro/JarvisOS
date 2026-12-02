"""Deterministic generic FMEA checklists and regulation links for Design components."""
from __future__ import annotations

import re
import sqlite3
from collections import deque
from typing import Any

from app.modules.flowsheet.freshness import preview_change_impact_from_connection
from app.modules.flowsheet.service import FlowsheetError, build_flowsheet_graph_from_connection
from app.modules.process_stack import draft
from app.modules.process_stack.draft import DraftError

CANONICAL_COMPONENT_TYPES = (
    "pipe",
    "pump",
    "vessel",
    "heat_exchanger",
    "valve",
    "joint",
    "sensor",
    "structure",
    "general",
)

_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "pipe": ("pipe", "pipes", "piping", "pipeline", "pipelines", "tube", "tubes", "tubing", "tubazione",
             "tubazioni", "tubo", "tubi", "condotta", "condotte"),
    "pump": ("pump", "pumps", "pompa", "pompe"),
    "vessel": ("vessel", "vessels", "tank", "tanks", "reactor", "reactors", "serbatoio", "serbatoi",
               "reattore", "reattori"),
    "heat_exchanger": ("heat exchanger", "heat exchangers", "heat-exchanger", "exchanger", "exchangers",
                       "scambiatore", "scambiatori"),
    "valve": ("valve", "valves", "valvola", "valvole"),
    "joint": ("joint", "joints", "fitting", "fittings", "flange", "flanges", "union", "unions", "raccordo",
              "raccordi", "giunto", "giunti", "mixer", "splitter"),
    "sensor": ("sensor", "sensors", "probe", "probes", "instrument", "instruments", "sensore", "sensori",
               "sonda", "sonde"),
    "structure": ("structure", "structures", "support", "supports", "frame", "frames", "struttura", "strutture",
                  "supporto", "supporti", "telaio", "telai"),
}
_UNIT_TYPES = {
    "photobioreactort1": "pipe",
    "pipesegment": "pipe",
    "pump": "pump",
    "heatexchanger": "heat_exchanger",
    "valve": "valve",
    "mixer": "joint",
    "splitter": "joint",
    "vessel": "vessel",
    "tank": "vessel",
    "reactor": "vessel",
}
_MATERIAL_KEYWORDS = (
    "stainless steel",
    "carbon steel",
    "alloy steel",
    "cast iron",
    "ductile iron",
    "aluminum",
    "aluminium",
    "copper",
    "titanium",
    "nickel alloy",
    "polyvinyl chloride",
    "pvc",
    "ptfe",
    "rubber",
    "ceramic",
    "glass",
)
_STOP_WORDS = frozenset({
    "about", "after", "also", "and", "are", "based", "before", "being", "between", "component",
    "components", "design", "from", "have", "into", "must", "new", "only", "shall", "should",
    "standard", "that", "their", "there", "these", "this", "those", "with", "without",
})


def _failure(
    failure_mode_id: str,
    component_type: str,
    mode: str,
    mechanism: str,
    effect: str,
    detection: str,
    mitigation_check: str,
    severity: str,
) -> dict[str, str]:
    return {
        "failure_mode_id": failure_mode_id,
        "component_type": component_type,
        "mode": mode,
        "mechanism": mechanism,
        "effect": effect,
        "detection": detection,
        "mitigation_check": mitigation_check,
        "severity": severity,
    }


FMEA_CATALOG = (
    _failure("pipe-corrosion", "pipe", "Corrosion or wall thinning", "Chemical or electrochemical material loss",
             "Leakage or loss of pressure containment", "Visual inspection and thickness measurement",
             "Check material compatibility, corrosion allowance, and inspection interval", "high"),
    _failure("pipe-fouling", "pipe", "Pressure-drop fouling", "Scale, deposits, or blockage reduce flow area",
             "Reduced flow and increased pumping demand", "Trend pressure drop and inspect for deposits",
             "Check fluid cleanliness, filtration, and cleaning access", "medium"),
    _failure("pipe-joint-leak", "pipe", "Joint leak", "Seal degradation, poor assembly, or thermal movement",
             "Fluid release and possible loss of process function", "Leak test and visual inspection",
             "Check joint rating, assembly procedure, and support against movement", "high"),
    _failure("pump-cavitation", "pump", "Cavitation", "Local pressure falls below the liquid vapour pressure",
             "Vibration, impeller damage, and reduced delivered flow", "Listen for characteristic noise and trend vibration or head",
             "Check available suction head against the pump requirement", "high"),
    _failure("pump-seal-leak", "pump", "Seal leak", "Seal faces wear, lose lubrication, or become misaligned",
             "Process fluid leakage and possible equipment damage", "Inspect seal area and monitor leakage",
             "Check seal material compatibility, flushing, and alignment", "high"),
    _failure("pump-dry-run", "pump", "Dry-run", "Liquid supply is interrupted while the pump continues operating",
             "Overheating and rapid seal or bearing damage", "Check low-flow or low-level alarms and operating records",
             "Check dry-run protection and minimum-flow operating limits", "high"),
    _failure("vessel-overpressure", "vessel", "Overpressure", "Blocked outlet, excess input, or failed pressure control",
             "Loss of containment or vessel rupture", "Review pressure indication and relief-device status",
             "Check design pressure, relief sizing, and inspection status", "high"),
    _failure("vessel-corrosion", "vessel", "Corrosion or wall thinning", "Internal or external corrosion reduces wall thickness",
             "Leakage or loss of structural capacity", "Inspect surfaces and measure wall thickness",
             "Check material compatibility, corrosion allowance, and inspection interval", "high"),
    _failure("vessel-fatigue", "vessel", "Fatigue cracking", "Repeated pressure or thermal cycles initiate cracks",
             "Crack growth and eventual loss of containment", "Review cycle history and inspect likely stress concentrations",
             "Check cycle rating, weld details, and inspection plan", "medium"),
    _failure("heat-exchanger-fouling", "heat_exchanger", "Heat-transfer fouling", "Deposits add thermal resistance to a heat-transfer surface",
             "Reduced duty and increased pressure drop", "Trend approach temperature and pressure drop",
             "Check fluid treatment, cleaning method, and maintenance interval", "medium"),
    _failure("heat-exchanger-tube-leak", "heat_exchanger", "Tube leak", "Tube corrosion, erosion, or fatigue causes a breach",
             "Cross-contamination between process streams", "Monitor stream composition and pressure balance",
             "Check tube material compatibility, inspection, and leak isolation", "high"),
    _failure("heat-exchanger-thermal-fatigue", "heat_exchanger", "Thermal fatigue", "Repeated thermal gradients or cycling crack joints or tubes",
             "Leakage and reduced heat-transfer performance", "Inspect joints and review thermal-cycle history",
             "Check start-up rate, temperature gradients, and expansion allowance", "medium"),
    _failure("valve-stuck", "valve", "Valve stuck or seized", "Corrosion, deposits, or actuator failure restrict movement",
             "Flow cannot be isolated or controlled as intended", "Exercise valve and compare commanded and indicated position",
             "Check service compatibility, actuator sizing, and maintenance access", "high"),
    _failure("valve-seat-leak", "valve", "Seat leakage", "Seat wear, debris, or damage prevents tight shutoff",
             "Unintended flow across a closed valve", "Perform an appropriate shutoff leakage test",
             "Check seat material, shutoff class, and upstream filtration", "medium"),
    _failure("valve-packing-leak", "valve", "Packing leak", "Packing wear or incorrect adjustment allows leakage at the stem",
             "External fluid release", "Inspect stem area during operation",
             "Check packing compatibility, adjustment, and replacement interval", "high"),
    _failure("joint-fatigue", "joint", "Joint fatigue cracking", "Vibration or cyclic loading concentrates stress at a connection",
             "Leakage or separation of connected parts", "Inspect joints and review vibration or load history",
             "Check joint design, support, and cyclic-load allowance", "high"),
    _failure("joint-gasket-leak", "joint", "Gasket leak", "Gasket damage, relaxation, or incorrect compression",
             "Loss of containment at the joint", "Inspect joint and perform a leak test",
             "Check gasket compatibility, surface condition, and tightening procedure", "high"),
    _failure("joint-misalignment", "joint", "Joint misalignment", "Assembly offsets impose unintended loads on the connection",
             "Premature wear, leakage, or restricted flow", "Check alignment during installation and maintenance",
             "Check tolerances, assembly sequence, and independent support", "medium"),
    _failure("sensor-drift", "sensor", "Measurement drift", "Ageing or environmental effects shift the measurement response",
             "Control decisions use a biased process value", "Compare against a traceable reference during calibration",
             "Check calibration interval, operating range, and environmental rating", "medium"),
    _failure("sensor-open-circuit", "sensor", "Open circuit or signal loss", "Wiring, connector, or sensing element becomes discontinuous",
             "Measurement becomes unavailable or invalid", "Check signal diagnostics and continuity",
             "Check wiring protection, connector retention, and fault-state handling", "medium"),
    _failure("sensor-response-delay", "sensor", "Slow or blocked response", "Sensor fouling or a long response time delays measurement",
             "Control response lags the process change", "Compare response against a known process step",
             "Check installation location, response time, and cleaning access", "low"),
    _failure("structure-corrosion", "structure", "Structural corrosion", "Exposure reduces section thickness or connection capacity",
             "Loss of load-bearing capacity", "Inspect surfaces and measure section condition",
             "Check environmental protection, material selection, and inspection plan", "high"),
    _failure("structure-buckling", "structure", "Buckling or excessive deflection", "Load, slenderness, or restraint exceeds the structural capacity",
             "Misalignment, instability, or support failure", "Inspect deformation and verify applied loads",
             "Check design loads, restraint, and member capacity", "high"),
    _failure("structure-loose-connection", "structure", "Loose structural connection", "Fastener relaxation or inadequate installation reduces joint stiffness",
             "Vibration, movement, or loss of support", "Inspect connection condition and fastener torque evidence",
             "Check fastening method, locking provision, and inspection interval", "medium"),
    _failure("general-leak", "general", "Loss of containment", "A boundary defect, seal failure, or connection damage releases contents",
             "Unintended release and loss of function", "Inspect boundaries and monitor for leakage",
             "Check containment integrity, compatible materials, and inspection access", "high"),
    _failure("general-overload", "general", "Mechanical overload", "Applied load exceeds the component's design capacity",
             "Deformation, fracture, or loss of function", "Review loads and inspect for deformation",
             "Check load cases, design margin, and operating limits", "high"),
    _failure("general-corrosion", "general", "Material degradation", "Chemical, thermal, or environmental exposure degrades the component",
             "Reduced strength, function, or service life", "Inspect condition and compare with baseline measurements",
             "Check service compatibility, protection, and maintenance interval", "medium"),
)


def _matches(text: str, phrase: str) -> bool:
    escaped = re.escape(phrase).replace(r"\ ", r"\s+")
    return bool(re.search(rf"(?<!\w){escaped}(?!\w)", text, re.IGNORECASE))


def _matched_types(text: str) -> tuple[str, ...]:
    found = {kind for kind, keywords in _TYPE_KEYWORDS.items()
             if any(_matches(text, keyword) for keyword in keywords)}
    return tuple(kind for kind in CANONICAL_COMPONENT_TYPES if kind in found)


def classify_component_types(
    name: str,
    unit_type: str | None = None,
    explicit_type: str | None = None,
) -> tuple[str, ...]:
    """Classify by an explicit canonical type, known Process unit type, and name keywords."""
    if explicit_type is not None:
        normalized = explicit_type.strip().lower()
        if normalized not in CANONICAL_COMPONENT_TYPES:
            raise ValueError(f"Unknown component type: {explicit_type}")
        return (normalized,)

    found = set(_matched_types(name))
    if unit_type:
        unit_match = _UNIT_TYPES.get(unit_type.strip().lower())
        if unit_match:
            found.add(unit_match)
    if not found:
        return ("general",)
    return tuple(kind for kind in CANONICAL_COMPONENT_TYPES if kind in found and kind != "general")


def _version(
    connection: sqlite3.Connection, project_id: str, version_id: str
) -> sqlite3.Row:
    row = connection.execute(
        "SELECT id, project_id, data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
        (version_id, project_id),
    ).fetchone()
    if row is None:
        raise LookupError("Design version not found in this project.")
    return row


def _workspace_ids(project_id: str, data_workspace_id: str) -> tuple[str, ...]:
    return (data_workspace_id,) if project_id == data_workspace_id else (data_workspace_id, project_id)


def _unit_type(connection: sqlite3.Connection, workspace_id: str, component_id: str) -> str | None:
    source = connection.execute(
        "SELECT draft_id, unit_id FROM design_component_units WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    if source is None:
        return None
    try:
        process = draft.projection(workspace_id, source["draft_id"])
    except DraftError:
        return None
    objects = process.get("objects", [])
    if isinstance(objects, dict):
        objects = list(objects.values())
    if not isinstance(objects, list):
        return None
    unit = next((item for item in objects if isinstance(item, dict)
                 and item.get("id") == source["unit_id"] and item.get("kind") == "unit"), None)
    unit_type = unit.get("type") if unit else None
    return unit_type if isinstance(unit_type, str) else None


def _requirements(
    connection: sqlite3.Connection, workspace_ids: tuple[str, ...]
) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in workspace_ids)
    return connection.execute(
        f"SELECT id, workspace_id, statement, rationale, notes, status, basis_kind "
        f"FROM requirements WHERE workspace_id IN ({placeholders}) "
        "AND basis_kind = 'standard_regulation' AND status != 'retired' ORDER BY id",
        workspace_ids,
    ).fetchall()


def _text_for_requirement(row: sqlite3.Row) -> str:
    return " ".join(str(row[key] or "") for key in ("statement", "rationale", "notes"))


def _flow_linked_candidates(
    connection: sqlite3.Connection,
    workspace_ids: tuple[str, ...],
    requirement_id: str,
    candidate_id: str | None,
) -> bool:
    if not candidate_id:
        return False
    candidate_ref = f"bluecad_candidate:{candidate_id}"
    requirement_ref = f"requirement:{requirement_id}"
    for workspace_id in workspace_ids:
        try:
            graph = build_flowsheet_graph_from_connection(connection, workspace_id)
        except FlowsheetError as error:
            if error.code == "flowsheet_workspace_not_found":
                continue
            raise
        adjacency: dict[str, set[str]] = {}
        for edge in graph.edges:
            adjacency.setdefault(edge.upstream_ref, set()).add(edge.downstream_ref)
            adjacency.setdefault(edge.downstream_ref, set()).add(edge.upstream_ref)
        pending = deque([requirement_ref])
        seen = {requirement_ref}
        while pending:
            current = pending.popleft()
            if current == candidate_ref:
                return True
            for neighbor in sorted(adjacency.get(current, ())):
                if neighbor not in seen:
                    seen.add(neighbor)
                    pending.append(neighbor)
    return False


def component_fmea_and_regulations(
    conn: sqlite3.Connection,
    project_id: str,
    version_id: str,
    component_id: str,
    *,
    component_type: str | None = None,
    material: str | None = None,
) -> dict[str, Any]:
    version = _version(conn, project_id, version_id)
    component = conn.execute(
        "SELECT id, name FROM design_components WHERE id = ? AND project_id = ? AND version_id = ?",
        (component_id, project_id, version_id),
    ).fetchone()
    if component is None:
        raise LookupError("Component not found in this Design version.")

    workspace_ids = _workspace_ids(project_id, str(version["data_workspace_id"]))
    types = classify_component_types(
        str(component["name"]),
        _unit_type(conn, str(version["data_workspace_id"]), component_id),
        component_type,
    )
    checklist = [dict(item) for item in FMEA_CATALOG if item["component_type"] in types]
    component_name = str(component["name"])
    material_term = material.strip() if material and material.strip() else None

    regulations = []
    for row in _requirements(conn, workspace_ids):
        text = _text_for_requirement(row)
        reasons = []
        if _flow_linked_candidates(conn, workspace_ids, str(row["id"]), _geometry_candidate_id(conn, component_id)):
            reasons.append("flowsheet_edge")
        if _matches(text, component_name):
            reasons.append("component_name")
        if any(_matches(text, keyword)
               for kind in types if kind != "general" for keyword in _TYPE_KEYWORDS[kind]):
            reasons.append("component_type")
        if material_term and _matches(text, material_term):
            reasons.append("material_match")
        if reasons:
            regulations.append({
                "requirement_id": str(row["id"]),
                "statement": str(row["statement"]),
                "rationale": row["rationale"],
                "notes": row["notes"],
                "status": str(row["status"]),
                "match_reasons": reasons,
            })

    return {
        "component_id": component_id,
        "component_name": component_name,
        "detected_types": list(types),
        "fmea_checklist": checklist,
        "governing_regulations": regulations,
    }


def _geometry_candidate_id(connection: sqlite3.Connection, component_id: str) -> str | None:
    row = connection.execute(
        "SELECT candidate_id FROM design_component_geometry WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    return str(row["candidate_id"]) if row else None


def _decision_text(row: sqlite3.Row) -> str:
    return " ".join(str(row[key] or "") for key in ("title", "decision_text", "rationale", "notes"))


def _rule_tokens(text: str) -> tuple[str, ...]:
    return tuple(sorted({
        token.lower()
        for token in re.findall(r"[^\W_]{4,}", text, flags=re.UNICODE)
        if token.lower() not in _STOP_WORDS
    }))


def _explicit_materials(materials: list[str] | None) -> list[str]:
    normalized = []
    for material in materials or []:
        value = material.strip()
        if value and value not in normalized:
            normalized.append(value)
    return normalized


def regulation_impact(
    conn: sqlite3.Connection,
    project_id: str,
    version_id: str,
    *,
    requirement_id: str | None = None,
    rule_text: str | None = None,
    component_types: list[str] | None = None,
    materials: list[str] | None = None,
) -> dict[str, Any]:
    version = _version(conn, project_id, version_id)
    supplied_text = rule_text.strip() if rule_text and rule_text.strip() else ""
    requested_types = component_types or []
    requested_materials = _explicit_materials(materials)
    if not requirement_id and not supplied_text and not requested_types and not requested_materials:
        raise ValueError("Provide a requirement_id, rule_text, component_types, or materials.")

    workspace_ids = _workspace_ids(project_id, str(version["data_workspace_id"]))
    requirement = None
    if requirement_id:
        placeholders = ",".join("?" for _ in workspace_ids)
        requirement = conn.execute(
            f"SELECT id, workspace_id, statement, rationale, notes, status "
            f"FROM requirements WHERE id = ? AND workspace_id IN ({placeholders})",
            (requirement_id, *workspace_ids),
        ).fetchone()
        if requirement is None:
            raise LookupError("Requirement not found in this Design version workspace.")

    requirement_text = _text_for_requirement(requirement) if requirement is not None else ""
    rule = " ".join(part for part in (requirement_text, supplied_text) if part).strip()
    types = set(_matched_types(rule))
    for value in requested_types:
        normalized = value.strip().lower()
        if normalized not in CANONICAL_COMPONENT_TYPES:
            raise ValueError(f"Unknown component type: {value}")
        types.add(normalized)
    ordered_types = [kind for kind in CANONICAL_COMPONENT_TYPES if kind in types]

    inferred_materials = [phrase for phrase in _MATERIAL_KEYWORDS if _matches(rule, phrase)]
    matched_materials = sorted(set(requested_materials + inferred_materials), key=str.casefold)
    tokens = _rule_tokens(rule)

    components = conn.execute(
        "SELECT id, name FROM design_components WHERE project_id = ? AND version_id = ? ORDER BY name, id",
        (project_id, version_id),
    ).fetchall()
    affected_components = []
    for component in components:
        name = str(component["name"])
        detected = classify_component_types(
            name, _unit_type(conn, str(version["data_workspace_id"]), str(component["id"]))
        )
        reasons = []
        if set(detected).intersection(types):
            reasons.append("component_type")
        if _matches(rule, name) or any(_matches(rule, token) for token in _rule_tokens(name)):
            reasons.append("component_name")
        if any(_matches(name, material) for material in matched_materials):
            reasons.append("material_match")
        if tokens and any(_matches(name, token) for token in tokens):
            reasons.append("rule_text")
        if requirement_id and _flow_linked_candidates(
            conn, workspace_ids, requirement_id, _geometry_candidate_id(conn, str(component["id"]))
        ):
            reasons.append("flowsheet_edge")
        reasons = list(dict.fromkeys(reasons))
        if reasons:
            affected_components.append({
                "component_id": str(component["id"]),
                "component_name": name,
                "detected_types": list(detected),
                "match_reasons": reasons,
            })

    linked_decisions: set[str] = set()
    if requirement_id:
        for workspace_id in workspace_ids:
            try:
                impact = preview_change_impact_from_connection(
                    conn, workspace_id, f"requirement:{requirement_id}"
                )
            except FlowsheetError as error:
                if error.code not in {"flowsheet_node_not_found", "flowsheet_workspace_not_found"}:
                    raise
                continue
            linked_decisions.update(ref.split(":", 1)[1] for ref in impact.affected_decisions)

    placeholders = ",".join("?" for _ in workspace_ids)
    decisions = conn.execute(
        f"SELECT id, title, decision_text, rationale, notes, status FROM decisions "
        f"WHERE workspace_id IN ({placeholders}) AND status != 'retired' "
        "AND basis_lifecycle_state = 'active' ORDER BY title, id",
        workspace_ids,
    ).fetchall()
    affected_decisions = []
    for decision in decisions:
        text = _decision_text(decision)
        reasons = []
        if str(decision["id"]) in linked_decisions:
            reasons.append("flowsheet_edge")
        if any(_matches(text, keyword)
               for kind in types if kind != "general" for keyword in _TYPE_KEYWORDS[kind]):
            reasons.append("component_type")
        if matched_materials and any(_matches(text, material) for material in matched_materials):
            reasons.append("material_match")
        if tokens and any(_matches(text, token) for token in tokens):
            reasons.append("rule_text")
        if reasons:
            affected_decisions.append({
                "decision_id": str(decision["id"]),
                "title": str(decision["title"]),
                "status": str(decision["status"]),
                "match_reasons": list(dict.fromkeys(reasons)),
            })

    return {
        "rule_summary": " ".join(rule.split())[:300],
        "requirement_id": requirement_id,
        "matched_component_types": ordered_types,
        "matched_materials": matched_materials,
        "affected_components": affected_components,
        "affected_decisions": affected_decisions,
    }
