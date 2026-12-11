"""Limiting-factor quick-bounds scan of a process draft revision (spec 473).

A small registry of checks over one result shape. Each check applies to some unit types and returns, per unit, the
actual value, the allowed limit, the utilisation and where every input came from. The scan is computed on read from the
draft document alone (no stored state, no job, no run values) and ranks the computed checks so the binding constraint
comes first. A missing, refused or failed input is ``missing``, never ``ok``.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.modules.photobioreactor.axial_oxygen import AxialOxygenRefused, max_run_length
from app.modules.process_stack import draft, pbr_unit
from app.modules.process_stack.draft_models import SCAN_SETTINGS

PBR_TYPE = "PhotobioreactorT1"
SOURCES = ("draft", "model_card", "assumption")


@dataclass
class _Inputs:
    """Inputs of one check on one unit: values by name, the disclosed list, and the names not available."""

    unit: dict[str, Any]
    document: dict[str, Any]
    values: dict[str, float]
    disclosed: list[dict[str, Any]]
    missing: list[str]

    def _add(self, name: str, label: str, value: float | None, unit: str, source: str, ref: dict[str, Any] | None) -> None:
        self.disclosed.append({"name": name, "label": label, "value": value, "unit": unit, "source": source,
                               **({"ref": ref} if ref else {})})
        if value is None:
            self.missing.append(name)
        else:
            self.values[name] = value

    def param(self, key: str, label: str, unit: str) -> None:
        raw = ((self.unit.get("params") or {}).get(key) or {}).get("si")
        value = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None
        self._add(key, label, value if value is not None and math.isfinite(value) else None, unit, "draft", None)

    def setting(self, key: str) -> None:
        spec = SCAN_SETTINGS[key]
        scan = self.document.get("scan_settings") or {}
        scope, stored = "unit", (scan.get("units") or {}).get(self.unit["id"], {}).get(key)
        if stored is None:
            scope, stored = "draft", (scan.get("draft") or {}).get(key)
        value = None
        ref: dict[str, Any] | None = None
        if stored is not None:
            value = draft.scan_setting_si(key, stored)
            ref = {"scope": scope, "entered": dict(stored)}
        self._add(key, spec.label, value, spec.si_unit, "assumption", ref)


def _result(check: str, unit: dict[str, Any], quantity: str, unit_label: str, inputs: _Inputs,
            value: float | None = None, limit: float | None = None, derived: dict[str, Any] | None = None,
            reason: dict[str, Any] | None = None) -> dict[str, Any]:
    if reason is None and not (value is not None and limit is not None and math.isfinite(value)
                               and math.isfinite(limit) and value >= 0.0 and limit > 0.0):
        reason = {"code": "value_out_of_range", "message": f"{quantity}: value {value} or limit {limit} is not a "
                  "finite non-negative value over a positive limit.", "missing": []}
    utilisation = value / limit if reason is None else None  # type: ignore[operator]
    return {
        "check": check, "unit_id": unit["id"], "unit_tag": unit["tag"], "quantity": quantity, "value": value,
        "limit": limit, "unit": unit_label, "utilisation": utilisation,
        "margin": None if utilisation is None else 1.0 - utilisation,
        "verdict": "missing" if utilisation is None else "ok" if value <= limit else "exceeded",  # type: ignore[operator]
        "inputs": inputs.disclosed, "derived": derived or {}, "reason": reason,
    }


def _missing(check: str, unit: dict[str, Any], quantity: str, unit_label: str, inputs: _Inputs, code: str,
             message: str, derived: dict[str, Any] | None = None) -> dict[str, Any]:
    reason = {"code": code, "message": message, "missing": list(inputs.missing)}
    return _result(check, unit, quantity, unit_label, inputs, derived=derived, reason=reason)


def _inputs(document: dict[str, Any], unit: dict[str, Any]) -> _Inputs:
    return _Inputs(unit, document, {}, [], [])


def _oxygen_length(document: dict[str, Any], unit: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    quantity = "Tube length"
    x = _inputs(document, unit)
    x.param("tube_length", "Tube length", "m")
    x.param("liquid_velocity", "Liquid velocity", "m/s")
    x.param("oxygen_saturation", "Oxygen saturation concentration", "kg/m3")
    x.setting("inlet_oxygen_fraction")
    x.setting("oxygen_limit_fraction")
    x.setting("peak_volumetric_productivity")
    pin = unit.get("model") or {}
    card_error: pbr_unit.PbrFailure | None = None
    model: dict[str, Any] | None = None
    if pin:
        try:
            model = pbr_unit._resolve(workspace_id, dict(pin))
        except pbr_unit.PbrFailure as exc:
            card_error = exc
        except (KeyError, TypeError, ValueError) as exc:
            card_error = pbr_unit.PbrFailure("MODEL_PIN_INVALID", f"The pinned model card could not be read: {exc}")
    if model is None:
        x._add("model_card", "Pinned biology model card (oxygen yield Y_O2)", None, "kg/kg", "model_card", None)
    else:
        x._add("oxygen_yield", "Oxygen yield Y_O2", float(model["oxygen_yield"]), "kg/kg", "model_card",
               {"card_id": pin["card_id"], "card_revision": pin["card_revision"]})
    if x.missing:
        if card_error is not None:
            return _missing("oxygen_length", unit, quantity, "m", x, card_error.code, str(card_error))
        names = ", ".join(x.missing)
        return _missing("oxygen_length", unit, quantity, "m", x, "missing_input", f"Missing input: {names}.")
    v = x.values
    rate = v["peak_volumetric_productivity"] * v["oxygen_yield"]
    try:
        limit = max_run_length(
            c_in_mol_m3=v["inlet_oxygen_fraction"] * v["oxygen_saturation"],
            c_out_mol_m3=v["oxygen_limit_fraction"] * v["oxygen_saturation"],
            u_l_m_s=v["liquid_velocity"], r_o2_mol_m3_s=rate)
    except AxialOxygenRefused as exc:
        return _missing("oxygen_length", unit, quantity, "m", x, "AXIAL_OXYGEN_REFUSED", str(exc))
    return _result("oxygen_length", unit, quantity, "m", x, value=v["tube_length"], limit=limit)


def _loop_head(document: dict[str, Any], unit: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    quantity = "Tube pressure drop"
    x = _inputs(document, unit)
    x.param("temperature_mean", "Mean culture temperature", "K")
    x.param("liquid_velocity", "Liquid velocity", "m/s")
    x.param("tube_inner_diameter", "Tube inner diameter", "m")
    x.param("tube_length", "Tube length", "m")
    x.param("baffle_friction_multiplier", "Baffle friction multiplier", "1")
    x.setting("available_head")
    if x.missing:
        return _missing("loop_head", unit, quantity, "Pa", x, "missing_input", f"Missing input: {', '.join(x.missing)}.")
    v = x.values
    # Pump efficiency and tube count only scale the pumping power, which the scan does not use; the per-tube
    # pressure drop does not depend on them.
    params = {key: v[key] for key in ("temperature_mean", "liquid_velocity", "tube_inner_diameter", "tube_length",
                                      "baffle_friction_multiplier")}
    params.update(pump_efficiency=1.0, tube_count=1.0)
    try:
        hydro = pbr_unit.hydraulics(params, pin=unit.get("hydraulics_model") or None, workspace_id=workspace_id)
    except pbr_unit.PbrFailure as exc:
        return _missing("loop_head", unit, quantity, "Pa", x, exc.code, str(exc))
    except (KeyError, TypeError, ValueError) as exc:
        return _missing("loop_head", unit, quantity, "Pa", x, "HYDRAULICS_FAILED", f"Screening hydraulics failed: {exc}")
    derived: dict[str, Any] = {"regime": hydro.get("regime"), "reynolds_number": hydro.get("reynolds_number")}
    if hydro.get("cfd") is not None:
        derived["cfd"] = hydro["cfd"]
    drop = hydro.get("pressure_drop")
    if drop is None or not math.isfinite(drop) or drop <= 0.0:
        message = f"The screening hydraulics gave no pressure drop (regime: {hydro.get('regime')})."
        return _missing("loop_head", unit, quantity, "Pa", x, "PRESSURE_DROP_UNAVAILABLE", message, derived)
    derived["allowed_length"] = v["tube_length"] * v["available_head"] / drop
    derived["allowed_length_unit"] = "m"
    return _result("loop_head", unit, quantity, "Pa", x, value=drop, limit=v["available_head"], derived=derived)


@dataclass(frozen=True)
class Check:
    id: str
    unit_types: tuple[str, ...]
    run: Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any]]


# Registry order is the tie-break of the ranking. Later checks (carbon, heat, light, ...) plug in here.
CHECKS: tuple[Check, ...] = (
    Check("oxygen_length", (PBR_TYPE,), _oxygen_length),
    Check("loop_head", (PBR_TYPE,), _loop_head),
)


def scan_document(document: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    """Run every registered check on every applicable unit and rank the computed ones, highest utilisation first."""
    units = sorted((item for item in document.get("objects", {}).values() if item.get("kind") == "unit"),
                   key=lambda item: item["tag"])
    results = [check.run(document, unit, workspace_id)
               for check in CHECKS for unit in units if unit.get("type") in check.unit_types]
    computed = sorted((item for item in results if item["verdict"] != "missing"), key=lambda item: -item["utilisation"])
    missing = [item for item in results if item["verdict"] == "missing"]
    ordered = computed + missing
    for item in ordered:
        item["binding"] = False
    if computed:
        computed[0]["binding"] = True
    return {"checks": ordered,
            "binding": {"check": computed[0]["check"], "unit_id": computed[0]["unit_id"]} if computed else None,
            "settings": document.get("scan_settings") or {}}


def limiting_scan(workspace_id: str, draft_id: str) -> dict[str, Any]:
    """The scan of a draft's head revision; the route and the assistant read view both serve this."""
    directory = draft.draft_dir(workspace_id, draft_id)
    head = draft._head(directory)
    document = draft.load_revision(directory, head["revision"])["document"]
    return {"workspace_id": workspace_id, "draft_id": draft_id, "revision": head["revision"],
            **scan_document(document, workspace_id)}
