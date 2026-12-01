"""Deterministic mass, species, elemental, and energy balance closure checks (spec 409).

Pure read-only evaluation over persisted Process draft runs and Process dynamic manifests:
no solver/DWSIM calls, no AI calls, and no DB writes.
"""

from __future__ import annotations

import math
from typing import Any

DEFAULT_REL_TOL = 1e-3  # 0.1%
DEFAULT_ABS_TOL = 1e-9

# Standard IUPAC atomic weights (g/mol)
_ATOMIC_MASS: dict[str, float] = {
    "C": 12.011,
    "H": 1.008,
    "N": 14.007,
    "O": 15.999,
    "Na": 22.98976928,
}

# Molecular formulas for recognized process compounds (case-insensitive lookup via _COMPOUND_ALIAS)
_COMPOUND_FORMULAS: dict[str, dict[str, int]] = {
    "water": {"H": 2, "O": 1},
    "h2o": {"H": 2, "O": 1},
    "oxygen": {"O": 2},
    "o2": {"O": 2},
    "carbon dioxide": {"C": 1, "O": 2},
    "co2": {"C": 1, "O": 2},
    "nitrogen": {"N": 2},
    "n2": {"N": 2},
    "ammonia": {"N": 1, "H": 3},
    "nh3": {"N": 1, "H": 3},
    "methane": {"C": 1, "H": 4},
    "ch4": {"C": 1, "H": 4},
    "hydrogen": {"H": 2},
    "h2": {"H": 2},
    "ethanol": {"C": 2, "H": 6, "O": 1},
    "c2h5oh": {"C": 2, "H": 6, "O": 1},
    "c2h6o": {"C": 2, "H": 6, "O": 1},
    "methanol": {"C": 1, "H": 4, "O": 1},
    "ch3oh": {"C": 1, "H": 4, "O": 1},
    "ch4o": {"C": 1, "H": 4, "O": 1},
    "carbon monoxide": {"C": 1, "O": 1},
    "co": {"C": 1, "O": 1},
    "glucose": {"C": 6, "H": 12, "O": 6},
    "c6h12o6": {"C": 6, "H": 12, "O": 6},
    "nitric acid": {"H": 1, "N": 1, "O": 3},
    "hno3": {"H": 1, "N": 1, "O": 3},
    "urea": {"C": 1, "H": 4, "N": 2, "O": 1},
    "ch4n2o": {"C": 1, "H": 4, "N": 2, "O": 1},
    "sodium bicarbonate": {"Na": 1, "H": 1, "C": 1, "O": 3},
    "nahco3": {"Na": 1, "H": 1, "C": 1, "O": 3},
    "sodium carbonate": {"Na": 2, "C": 1, "O": 3},
    "na2co3": {"Na": 2, "C": 1, "O": 3},
}

_ELEMENT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("carbon", "Carbon (C)", "C"),
    ("nitrogen_element", "Nitrogen (N)", "N"),
    ("oxygen_element", "Oxygen (O)", "O"),
    ("hydrogen_element", "Hydrogen (H)", "H"),
)


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _norm(name: str) -> str:
    return " ".join(name.strip().casefold().split())


def _element_fractions(compound_name: str) -> dict[str, float] | None:
    formula = _COMPOUND_FORMULAS.get(_norm(compound_name))
    if formula is None:
        return None
    molar_mass = sum(_ATOMIC_MASS[el] * count for el, count in formula.items())
    if molar_mass <= 0:
        return None
    return {el: (_ATOMIC_MASS[el] * count) / molar_mass for el, count in formula.items()}


def _make_check(
    *,
    key: str,
    label: str,
    category: str,
    status: str,
    unit: str,
    passed: bool | None = None,
    in_value: float | None = None,
    out_value: float | None = None,
    generated_value: float | None = None,
    residual: float | None = None,
    relative_error: float | None = None,
    tolerance: float | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": label,
        "category": category,
        "status": status,
        "passed": passed,
        "in_value": in_value,
        "out_value": out_value,
        "generated_value": generated_value,
        "residual": residual,
        "relative_error": relative_error,
        "tolerance": tolerance,
        "unit": unit,
        "reason": reason,
    }


def _eval_values(
    *,
    key: str,
    label: str,
    category: str,
    unit: str,
    in_value: float,
    out_value: float,
    generated_value: float = 0.0,
    rel_tol: float = DEFAULT_REL_TOL,
    abs_tol: float = DEFAULT_ABS_TOL,
    reason: str | None = None,
) -> dict[str, Any]:
    residual = in_value + generated_value - out_value
    scale = max(abs(in_value), abs(out_value), abs(generated_value), 1e-12)
    relative_error = 0.0 if (in_value == 0.0 and out_value == 0.0 and generated_value == 0.0) else abs(residual) / scale
    tolerance = max(abs_tol, rel_tol * scale)
    passed = abs(residual) <= abs_tol or relative_error <= rel_tol
    return _make_check(
        key=key,
        label=label,
        category=category,
        status="evaluated",
        unit=unit,
        passed=passed,
        in_value=in_value,
        out_value=out_value,
        generated_value=generated_value,
        residual=residual,
        relative_error=relative_error,
        tolerance=tolerance,
        reason=reason,
    )


def _reuse_mixed_balance(
    *,
    key: str,
    label: str,
    category: str,
    row: dict[str, Any],
    default_unit: str = "kg/s",
) -> dict[str, Any]:
    in_val = _num(row.get("in"))
    out_val = _num(row.get("out"))
    gen_val = _num(row.get("generated"))
    residual = _num(row.get("residual"))
    tolerance = _num(row.get("tolerance"))
    passed = row.get("passed") if isinstance(row.get("passed"), bool) else None
    unit = str(row.get("unit") or default_unit)
    if passed is None or residual is None:
        return _make_check(
            key=key,
            label=label,
            category=category,
            status="unavailable",
            unit=unit,
            reason=str(row.get("reason") or row.get("error") or "balance row incomplete"),
        )
    scale = max(abs(in_val or 0.0), abs(out_val or 0.0), abs(gen_val or 0.0), 1e-12)
    rel_err = 0.0 if (in_val == 0.0 and out_val == 0.0 and (gen_val or 0.0) == 0.0) else abs(residual) / scale
    return _make_check(
        key=key,
        label=label,
        category=category,
        status="evaluated",
        unit=unit,
        passed=passed,
        in_value=in_val,
        out_value=out_val,
        generated_value=gen_val if gen_val is not None else 0.0,
        residual=residual,
        relative_error=rel_err,
        tolerance=tolerance,
        reason=None,
    )


def _power_to_kw(value: float, unit: str) -> float | None:
    u = unit.strip().casefold()
    if u in {"kw", "kj/s"}:
        return value
    if u in {"w", "j/s", ""}:
        return value / 1000.0 if u in {"w", "j/s"} else value
    if u in {"mw", "mj/s"}:
        return value * 1000.0
    return None


def _specific_enthalpy_to_kj_kg(value: float, unit: str) -> float | None:
    u = unit.strip().casefold()
    if u in {"kj/kg", ""}:
        return value
    if u == "j/kg":
        return value / 1000.0
    if u == "mj/kg":
        return value * 1000.0
    return None


def _stream_enthalpy_kw(stream_result: dict[str, Any]) -> float | None:
    for key in ("enthalpy_flow_kW", "enthalpy_kW"):
        val = _num(stream_result.get(key))
        if val is not None:
            return val
    val_w = _num(stream_result.get("enthalpy_flow_W"))
    if val_w is not None:
        return val_w / 1000.0
    mass_flow = _num(stream_result.get("mass_flow_kg_s"))
    spec_h = _num(stream_result.get("specific_enthalpy_kJ_kg"))
    if spec_h is not None and mass_flow is not None:
        return mass_flow * spec_h

    # Search reported dict and snapshot properties list
    reported = stream_result.get("reported")
    if isinstance(reported, dict):
        for r_key, item in reported.items():
            if not isinstance(item, dict):
                continue
            r_name = _norm(str(item.get("name") or r_key))
            val = _num(item.get("value"))
            if val is None:
                continue
            unit = str(item.get("unit") or item.get("units") or "")
            if "enthalpy flow" in r_name or r_key in {"enthalpy_flow", "enthalpy_flow_kW"}:
                converted = _power_to_kw(val, unit or "kW")
                if converted is not None:
                    return converted
            if ("specific enthalpy" in r_name or r_name == "enthalpy") and mass_flow is not None:
                converted_h = _specific_enthalpy_to_kj_kg(val, unit or "kJ/kg")
                if converted_h is not None:
                    return mass_flow * converted_h

    props = stream_result.get("properties")
    if isinstance(props, list):
        for item in props:
            if not isinstance(item, dict):
                continue
            p_name = _norm(str(item.get("name") or item.get("id") or ""))
            val = _num(item.get("value"))
            if val is None:
                continue
            unit = str(item.get("unit") or "")
            if "enthalpy flow" in p_name:
                converted = _power_to_kw(val, unit or "kW")
                if converted is not None:
                    return converted
        if mass_flow is not None:
            for item in props:
                if not isinstance(item, dict):
                    continue
                p_name = _norm(str(item.get("name") or item.get("id") or ""))
                val = _num(item.get("value"))
                if val is None:
                    continue
                unit = str(item.get("unit") or "")
                if "enthalpy" in p_name and "flow" not in p_name:
                    converted_h = _specific_enthalpy_to_kj_kg(val, unit or "kJ/kg")
                    if converted_h is not None:
                        return mass_flow * converted_h
    return None


def _energy_stream_duty_kw(energy_result: dict[str, Any]) -> float | None:
    for key in ("energy_flow_kW", "duty_kW", "EnergyFlow"):
        val = _num(energy_result.get(key))
        if val is not None:
            return val
    reported = energy_result.get("reported")
    if isinstance(reported, dict):
        for r_key, item in reported.items():
            if isinstance(item, dict):
                val = _num(item.get("value"))
                if val is not None:
                    converted = _power_to_kw(val, str(item.get("unit") or item.get("units") or "kW"))
                    if converted is not None:
                        return converted
            else:
                val = _num(item)
                if val is not None and _norm(r_key) in {"energyflow", "energy_flow", "duty", "heat_duty"}:
                    return val
    props = energy_result.get("properties")
    if isinstance(props, list):
        for item in props:
            if not isinstance(item, dict):
                continue
            p_name = _norm(str(item.get("name") or item.get("id") or ""))
            val = _num(item.get("value"))
            if val is not None and any(tok in p_name for tok in ("energy flow", "heat duty", "power", "duty")):
                converted = _power_to_kw(val, str(item.get("unit") or "kW"))
                if converted is not None:
                    return converted
    return None


def _species_boundary_flow(
    feeds: list[dict[str, Any]],
    products: list[dict[str, Any]],
    run_streams: dict[str, Any],
    doc_compounds: list[str],
    aliases: tuple[str, ...],
) -> tuple[float, float] | str:
    """Return (in_kg_s, out_kg_s) if modeled and available on all boundary streams, else reason string."""
    alias_set = set(aliases)
    matched_compounds = {c for c in doc_compounds if _norm(c) in alias_set}
    for s in (*feeds, *products):
        fracs = (run_streams.get(s["tag"]) or {}).get("mass_fractions") or {}
        if isinstance(fracs, dict):
            for c in fracs:
                if _norm(str(c)) in alias_set:
                    matched_compounds.add(str(c))
    if not matched_compounds:
        return "not_modeled"

    def _sum_group(group: list[dict[str, Any]]) -> float | None:
        total = 0.0
        for s in group:
            res = run_streams.get(s["tag"])
            if not isinstance(res, dict):
                return None
            m_flow = _num(res.get("mass_flow_kg_s"))
            if m_flow is None:
                return None
            fracs = res.get("mass_fractions")
            if not isinstance(fracs, dict) or (not fracs and m_flow != 0.0):
                return None
            frac_sum = 0.0
            for comp_name, val in fracs.items():
                if _norm(str(comp_name)) in alias_set:
                    f = _num(val)
                    if f is None:
                        return None
                    frac_sum += f
            total += m_flow * frac_sum
        return total

    in_val = _sum_group(feeds)
    out_val = _sum_group(products)
    if in_val is None or out_val is None:
        return "unavailable: boundary stream mass flow or composition is missing"
    return in_val, out_val


def _finalize_report(
    *,
    run_id: str | None,
    draft_revision: str | None,
    run_kind: str,
    checks: list[dict[str, Any]],
) -> dict[str, Any]:
    evaluated = [c for c in checks if c["status"] == "evaluated"]
    failed = [c for c in evaluated if c["passed"] is False]
    not_modeled = [c for c in checks if c["status"] == "not_modeled"]
    failed_keys = [c["key"] for c in failed]
    rel_errors = [c["relative_error"] for c in evaluated if c["relative_error"] is not None]
    max_rel_error = max(rel_errors) if rel_errors else None

    if failed:
        verdict = "not_closed"
        flagged = True
        worst = max(failed, key=lambda c: c["relative_error"] or 0.0)
        worst_rel = worst["relative_error"]
        worst_pct = f"{worst_rel * 100.0:.3g}%" if worst_rel is not None else "n/a"
        banner_message: str | None = (
            f"Balance closure failed for {', '.join(failed_keys)} "
            f"(worst relative error {worst_pct} on {worst['key']})."
        )
    elif evaluated:
        verdict = "closed"
        flagged = False
        banner_message = None
    else:
        verdict = "incomplete"
        flagged = False
        banner_message = None

    summary_lines: list[str] = []
    if banner_message:
        summary_lines.append(banner_message)
    for c in checks:
        if c["status"] == "evaluated":
            rel_str = f"{c['relative_error'] * 100.0:.3g}%" if c["relative_error"] is not None else "n/a"
            state_str = "CLOSED" if c["passed"] else "NOT CLOSED"
            summary_lines.append(
                f"{c['label']} ({c['key']}): {state_str}, residual={c['residual']:.3g} {c['unit']}, rel_err={rel_str}"
            )
        else:
            summary_lines.append(f"{c['label']} ({c['key']}): {c['status']} ({c['reason'] or 'n/a'})")

    return {
        "run_id": run_id,
        "draft_revision": draft_revision,
        "run_kind": run_kind,
        "verdict": verdict,
        "flagged": flagged,
        "failed_keys": failed_keys,
        "banner_message": banner_message,
        "evaluated_count": len(evaluated),
        "failed_count": len(failed),
        "not_modeled_count": len(not_modeled),
        "max_relative_error": max_rel_error,
        "checks": checks,
        "summary_lines": summary_lines,
    }


def evaluate_draft_run_closure(
    run: dict[str, Any],
    document: dict[str, Any],
    *,
    rel_tol: float = DEFAULT_REL_TOL,
    abs_tol: float = DEFAULT_ABS_TOL,
) -> dict[str, Any]:
    """Evaluate mass, species, elemental, and energy balance closure for a persisted draft run."""
    objects = document.get("objects") or {}
    mat_streams = sorted(
        (obj for obj in objects.values() if obj.get("kind") == "stream" and obj.get("type") != "EnergyStream"),
        key=lambda obj: str(obj.get("tag") or ""),
    )
    feeds = [s for s in mat_streams if s.get("source") is None]
    products = [s for s in mat_streams if s.get("target") is None and s.get("source") is not None]
    energy_streams_doc = sorted(
        (obj for obj in objects.values() if obj.get("kind") == "stream" and obj.get("type") == "EnergyStream"),
        key=lambda obj: str(obj.get("tag") or ""),
    )
    run_streams: dict[str, Any] = run.get("streams") or {}
    run_energy: dict[str, Any] = run.get("energy_streams") or {}
    mixed_balances: dict[str, Any] = (run.get("mixed_solve") or {}).get("balances") or {}
    doc_compounds: list[str] = [str(c) for c in (document.get("compounds") or [])]

    has_stream_data = bool(run_streams) or bool(mixed_balances)
    checks: list[dict[str, Any]] = []

    if not has_stream_data:
        no_data_reason = "run produced no stream results"
        checks.append(_make_check(key="total_mass", label="Total mass", category="mass", status="unavailable",
                                  unit="kg/s", reason=no_data_reason))
        for sp_key, sp_label in (("water", "Water (H2O)"), ("o2", "Oxygen (O2)"),
                                 ("co2", "Carbon dioxide (CO2)"), ("nitrogen", "Nitrogen (N2 / N-species)")):
            checks.append(_make_check(key=sp_key, label=sp_label, category="species", status="unavailable",
                                      unit="kg/s", reason=no_data_reason))
        for el_key, el_label, _ in _ELEMENT_SPECS:
            checks.append(_make_check(key=el_key, label=el_label, category="element", status="unavailable",
                                      unit="kg/s", reason=no_data_reason))
        checks.append(_make_check(key="energy", label="Energy", category="energy", status="unavailable",
                                  unit="kW", reason=no_data_reason))
        return _finalize_report(
            run_id=run.get("run_id"),
            draft_revision=run.get("draft_revision"),
            run_kind="process_draft",
            checks=checks,
        )

    # 1. Total mass
    if isinstance(mixed_balances.get("carrier_mass"), dict):
        checks.append(_reuse_mixed_balance(
            key="total_mass", label="Total mass", category="mass", row=mixed_balances["carrier_mass"],
        ))
    else:
        feed_flows = [_num((run_streams.get(s["tag"]) or {}).get("mass_flow_kg_s")) for s in feeds]
        prod_flows = [_num((run_streams.get(s["tag"]) or {}).get("mass_flow_kg_s")) for s in products]
        if (feeds or products) and all(f is not None for f in [*feed_flows, *prod_flows]):
            in_m = sum(f for f in feed_flows if f is not None)
            out_m = sum(f for f in prod_flows if f is not None)
            checks.append(_eval_values(
                key="total_mass", label="Total mass", category="mass", unit="kg/s",
                in_value=in_m, out_value=out_m, rel_tol=rel_tol, abs_tol=abs_tol,
            ))
        else:
            mb = run.get("mass_balance") or {}
            res_kg_s = _num(mb.get("residual_kg_s")) if mb.get("status") == "calculated" else None
            if res_kg_s is not None:
                boundary = mb.get("boundary_kg_s")
                scale = _num(boundary) if not isinstance(boundary, dict) else max(
                    (_num(boundary.get("in")) or 0.0), (_num(boundary.get("out")) or 0.0), 1e-12
                )
                scale_val = max(scale or 0.0, 1e-12)
                rel_err = abs(res_kg_s) / scale_val
                tol = max(abs_tol, rel_tol * scale_val)
                checks.append(_make_check(
                    key="total_mass", label="Total mass", category="mass", status="evaluated", unit="kg/s",
                    passed=abs(res_kg_s) <= abs_tol or rel_err <= rel_tol,
                    in_value=_num(boundary.get("in")) if isinstance(boundary, dict) else None,
                    out_value=_num(boundary.get("out")) if isinstance(boundary, dict) else None,
                    generated_value=0.0,
                    residual=res_kg_s,
                    relative_error=rel_err,
                    tolerance=tol,
                ))
            else:
                checks.append(_make_check(
                    key="total_mass", label="Total mass", category="mass", status="unavailable", unit="kg/s",
                    reason="no boundary mass flow results available",
                ))

    # 2. Species checks
    species_specs: tuple[tuple[str, str, tuple[str, ...], str | None, str], ...] = (
        ("water", "Water (H2O)", ("water", "h2o"), None, "Water is not modeled in this draft"),
        ("o2", "Oxygen (O2)", ("oxygen", "o2"), "dissolved_o2", "O2 is not modeled in this draft"),
        ("co2", "Carbon dioxide (CO2)", ("carbon dioxide", "co2"), "dic",
         "CO2 is not modeled in this draft (e.g. T1 assumes carbon non-limiting)"),
        ("nitrogen", "Nitrogen (N2 / N-species)", ("nitrogen", "n2", "ammonia", "nh3"), "nitrogen",
         "Nitrogen is not modeled in this draft"),
    )
    for sp_key, sp_label, aliases, mixed_key, not_modeled_msg in species_specs:
        if mixed_key and isinstance(mixed_balances.get(mixed_key), dict):
            checks.append(_reuse_mixed_balance(
                key=sp_key, label=sp_label, category="species", row=mixed_balances[mixed_key],
            ))
            continue
        sp_res = _species_boundary_flow(feeds, products, run_streams, doc_compounds, aliases)
        if isinstance(sp_res, tuple):
            checks.append(_eval_values(
                key=sp_key, label=sp_label, category="species", unit="kg/s",
                in_value=sp_res[0], out_value=sp_res[1], rel_tol=rel_tol, abs_tol=abs_tol,
            ))
        elif sp_res == "not_modeled":
            checks.append(_make_check(
                key=sp_key, label=sp_label, category="species", status="not_modeled",
                unit="kg/s", reason=not_modeled_msg,
            ))
        else:
            checks.append(_make_check(
                key=sp_key, label=sp_label, category="species", status="unavailable",
                unit="kg/s", reason=sp_res,
            ))

    if isinstance(mixed_balances.get("biomass"), dict):
        checks.append(_reuse_mixed_balance(
            key="biomass", label="Biomass", category="species", row=mixed_balances["biomass"],
        ))

    # 3. Elemental checks (C, N, O, H)
    has_culture_generation = bool(mixed_balances) and any(
        k in mixed_balances for k in ("biomass", "nitrogen", "dissolved_o2", "dic")
    )
    if has_culture_generation:
        for el_key, el_label, _ in _ELEMENT_SPECS:
            checks.append(_make_check(
                key=el_key, label=el_label, category="element", status="not_modeled", unit="kg/s",
                reason="T1 culture model tracks lumped biomass/nutrients without full elemental stoichiometry",
            ))
    else:
        boundary_compounds: set[str] = set()
        missing_boundary_data = not (feeds or products)
        for s in (*feeds, *products):
            res = run_streams.get(s["tag"])
            if not isinstance(res, dict) or _num(res.get("mass_flow_kg_s")) is None:
                missing_boundary_data = True
                continue
            fracs = res.get("mass_fractions")
            if not isinstance(fracs, dict) or (not fracs and (_num(res.get("mass_flow_kg_s")) or 0.0) != 0.0):
                missing_boundary_data = True
                continue
            for comp_name, val in fracs.items():
                f = _num(val)
                if f is not None and f > 0.0:
                    boundary_compounds.add(str(comp_name))
        if not boundary_compounds:
            for comp_name in doc_compounds:
                boundary_compounds.add(comp_name)

        unrecognized = sorted(c for c in boundary_compounds if _element_fractions(c) is None)
        if missing_boundary_data:
            for el_key, el_label, _ in _ELEMENT_SPECS:
                checks.append(_make_check(
                    key=el_key, label=el_label, category="element", status="unavailable", unit="kg/s",
                    reason="boundary stream mass flow or composition is missing",
                ))
        elif unrecognized:
            reason = f"unrecognized compound(s) on boundary streams without known formula: {', '.join(unrecognized)}"
            for el_key, el_label, _ in _ELEMENT_SPECS:
                checks.append(_make_check(
                    key=el_key, label=el_label, category="element", status="unavailable", unit="kg/s",
                    reason=reason,
                ))
        else:
            present_elements: set[str] = set()
            for comp_name in boundary_compounds:
                fracs_map = _element_fractions(comp_name) or {}
                present_elements.update(fracs_map.keys())
            for el_key, el_label, el_sym in _ELEMENT_SPECS:
                if el_sym not in present_elements:
                    checks.append(_make_check(
                        key=el_key, label=el_label, category="element", status="not_modeled", unit="kg/s",
                        reason=f"no compound containing {el_sym} is present in boundary streams",
                    ))
                    continue

                def _sum_element(group: list[dict[str, Any]], sym: str = el_sym) -> float:
                    total = 0.0
                    for s in group:
                        res = run_streams[s["tag"]]
                        m_flow = float(_num(res.get("mass_flow_kg_s")) or 0.0)
                        for comp_name, val in (res.get("mass_fractions") or {}).items():
                            f = _num(val) or 0.0
                            el_frac = (_element_fractions(str(comp_name)) or {}).get(sym, 0.0)
                            total += m_flow * f * el_frac
                    return total

                checks.append(_eval_values(
                    key=el_key, label=el_label, category="element", unit="kg/s",
                    in_value=_sum_element(feeds), out_value=_sum_element(products),
                    rel_tol=rel_tol, abs_tol=abs_tol,
                ))

    # 4. Energy check (kW)
    if not (feeds or products):
        checks.append(_make_check(
            key="energy", label="Energy", category="energy", status="not_modeled", unit="kW",
            reason="no boundary material streams to evaluate enthalpy balance",
        ))
    else:
        feed_enthalpies = [_stream_enthalpy_kw(run_streams.get(s["tag"]) or {}) for s in feeds]
        prod_enthalpies = [_stream_enthalpy_kw(run_streams.get(s["tag"]) or {}) for s in products]
        e_in_streams = [s for s in energy_streams_doc if s.get("source") is None and s.get("target") is not None]
        e_out_streams = [s for s in energy_streams_doc if s.get("target") is None and s.get("source") is not None]
        e_in_duties = [_energy_stream_duty_kw(run_energy.get(s["tag"]) or {}) for s in e_in_streams]
        e_out_duties = [_energy_stream_duty_kw(run_energy.get(s["tag"]) or {}) for s in e_out_streams]

        all_enthalpies_ok = all(v is not None for v in [*feed_enthalpies, *prod_enthalpies])
        all_duties_ok = all(v is not None for v in [*e_in_duties, *e_out_duties])
        if all_enthalpies_ok and all_duties_ok:
            e_in = sum(v for v in feed_enthalpies if v is not None) + sum(v for v in e_in_duties if v is not None)
            e_out = sum(v for v in prod_enthalpies if v is not None) + sum(v for v in e_out_duties if v is not None)
            checks.append(_eval_values(
                key="energy", label="Energy", category="energy", unit="kW",
                in_value=e_in, out_value=e_out, rel_tol=rel_tol, abs_tol=abs_tol,
            ))
        else:
            checks.append(_make_check(
                key="energy", label="Energy", category="energy", status="not_modeled", unit="kW",
                reason="enthalpy flow or energy stream duty is not reported on all boundary streams",
            ))

    return _finalize_report(
        run_id=run.get("run_id"),
        draft_revision=run.get("draft_revision"),
        run_kind="process_draft",
        checks=checks,
    )


def evaluate_dynamic_run_closure(
    manifest: dict[str, Any],
    *,
    rel_tol: float = DEFAULT_REL_TOL,
    abs_tol: float = DEFAULT_ABS_TOL,
) -> dict[str, Any]:
    """Evaluate mass, species, and energy balance closure for a dynamic run manifest."""
    balances = manifest.get("balances") if isinstance(manifest.get("balances"), dict) else None
    aggregate = (balances or {}).get("aggregate") if isinstance((balances or {}).get("aggregate"), dict) else {}
    bal_status = (balances or {}).get("status")
    checks: list[dict[str, Any]] = []

    dynamic_specs: tuple[tuple[str, str, str], ...] = (
        ("biomass", "Biomass", "species"),
        ("total_nitrogen", "Nitrogen (total N)", "species"),
        ("oxygen", "Oxygen (O2)", "species"),
    )
    for key, label, category in dynamic_specs:
        entry = aggregate.get(key) if isinstance(aggregate, dict) else None
        if isinstance(entry, dict) and bal_status != "partial":
            res_abs = _num(entry.get("residual_abs_kg"))
            res_rel = _num(entry.get("residual_rel"))
            if res_abs is not None and res_rel is not None:
                passed = res_abs <= abs_tol or res_rel <= rel_tol
                checks.append(_make_check(
                    key=key,
                    label=label,
                    category=category,
                    status="evaluated",
                    unit="kg",
                    passed=passed,
                    residual=res_abs,
                    relative_error=res_rel,
                    tolerance=rel_tol,
                    reason=None if passed else f"residual_rel={res_rel:.3g} exceeds rel_tol={rel_tol:.3g}",
                ))
                continue
        checks.append(_make_check(
            key=key,
            label=label,
            category=category,
            status="unavailable",
            unit="kg",
            reason="aggregate balance is partial or unavailable" if bal_status == "partial" else "no aggregate balance recorded",
        ))

    not_modeled_specs: tuple[tuple[str, str, str, str, str], ...] = (
        ("water", "Water (H2O)", "species", "kg", "T1 dynamic model tracks liquid volume/concentration without water mass balance"),
        ("co2", "Carbon dioxide (CO2)", "species", "kg", "T1 dynamic model assumes carbon non-limiting (no CO2 balance)"),
        ("carbon", "Carbon (C)", "element", "kg", "T1 dynamic model assumes carbon non-limiting (no elemental carbon balance)"),
        ("energy", "Energy", "energy", "kW", "T1 dynamic model does not solve an energy/enthalpy balance"),
    )
    for key, label, category, unit, reason in not_modeled_specs:
        checks.append(_make_check(
            key=key, label=label, category=category, status="not_modeled", unit=unit, reason=reason,
        ))

    return _finalize_report(
        run_id=manifest.get("job_id"),
        draft_revision=manifest.get("draft_revision"),
        run_kind="process_dynamic",
        checks=checks,
    )


def draft_run_balance_closure(workspace_id: str, draft_id: str, run_id: str) -> dict[str, Any]:
    """Load a persisted draft run + revision document and evaluate balance closure."""
    from app.modules.process_stack import draft

    directory = draft.draft_dir(workspace_id, draft_id)
    run = draft.get_run(workspace_id, draft_id, run_id)
    document = draft.load_revision(directory, run["draft_revision"])["document"]
    return evaluate_draft_run_closure(run, document)


def dynamic_run_balance_closure(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    """Load a persisted dynamic run manifest and evaluate balance closure."""
    from app.modules.process_stack import dynamic_jobs

    manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
    report = evaluate_dynamic_run_closure(manifest)
    if not report.get("run_id"):
        report["run_id"] = job_id
    return report
