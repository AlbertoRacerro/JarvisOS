"""Physical coverage manifest of a CFD case run, derived on read from its saved contract (spec 470).

The manifest is the ``coverage`` part of the run's ``quality`` result. It states the narrow study the saved contract
declares (one straight smooth tube bore, single-phase, steady, incompressible), the effects that solver does not
model together with the outputs they affect, and every category it cannot establish, as ``known`` or ``unknown`` with
a reason. Numerical convergence is a different statement and stays in the other quality checks.

Only the run's own saved ``contract.json`` and the digest stored in ``run.json`` are used. The saved contract is first
checked against that digest; a missing, unreadable, invalid or digest-inconsistent contract makes the whole coverage
``unknown`` and nothing is filled from current geometry, a template, AI output or a default. Pure and deterministic.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from app.modules.bluecad.cfd_pipe.contract import (
    DEVELOPMENT_MARGIN,
    LAMINAR_RE_MAX,
    TURBULENT_RE_MIN,
    UPSTREAM_STATION_FRACTION,
    PipeStudyContract,
    contract_digest,
)

DETAIL_LIMIT = 400
STUDY_SOLVER = "simpleFoam (steady, incompressible)"
ALL_OUTPUTS = ("pressure_gradient", "wall_shear", "pressure_field", "velocity_field")
CATEGORIES = ("solved_domain", "modelled_physics", "unmodelled_physics", "wider_component", "required_inputs",
              "validity_range")

# id, label, what the study does instead, affected outputs. The contract schema has no input for any of these.
UNMODELLED: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("heat_transfer", "heat transfer", "no energy equation; fluid properties stay at the constant contract values",
     ALL_OUTPUTS),
    ("compressibility", "compressible flow", "incompressible solver with constant density", ALL_OUTPUTS),
    ("multiphase_gas", "multiphase or gas flow", "one single-phase fluid; no gas, bubbles or second phase", ALL_OUTPUTS),
    ("free_surface", "free surface", "the bore is fully filled; no free surface is solved", ALL_OUTPUTS),
    ("wall_roughness", "wall roughness", "smooth wall treatment only; the contract has no roughness input",
     ALL_OUTPUTS),
    ("internal_bodies", "internal bodies or inserts", "one empty bore; no insert, baffle, probe or support is solved",
     ALL_OUTPUTS),
    ("bends_joints", "bends and joints", "one straight tube; no bend, fitting or junction loss is solved",
     ("pressure_gradient", "pressure_field", "velocity_field")),
    ("transient_effects", "transient effects", "steady solver; start-up, pulsation and vortex shedding are not resolved",
     ALL_OUTPUTS),
    ("non_newtonian_rheology", "non-Newtonian rheology", "constant dynamic viscosity", ALL_OUTPUTS),
)

_RANGE_TYPES = {"greater_than", "greater_than_equal", "less_than", "less_than_equal"}
_RANGE_TEXT = ("requested at Re=", "upstream pressure station")  # the validity-range messages of PipeStudyContract


def _text(value: str) -> str:
    text = " ".join(value.split())
    return text if len(text) <= DETAIL_LIMIT else text[: DETAIL_LIMIT - 1] + "…"


def _entry(entry_id: str, category: str, label: str, state: str, status: str, detail: str, source: str,
           affected: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"id": entry_id, "category": category, "label": label, "state": state, "status": status,
            "detail": _text(detail), "source": _text(source), "affected_outputs": list(affected)}


def contract_failure(cause: BaseException | None) -> dict[str, str]:
    """Why a run's ``contract.json`` could not be read: ``basis`` is a stable code, ``detail`` a plain sentence."""
    if isinstance(cause, FileNotFoundError):
        return {"basis": "contract_absent", "detail": "the run has no saved contract file"}
    if not isinstance(cause, ValidationError):
        return {"basis": "contract_unreadable", "detail": "the saved contract could not be read"}
    errors = cause.errors(include_url=False, include_context=False, include_input=False)
    if any(error["type"] == "json_invalid" for error in errors):
        return {"basis": "contract_unreadable", "detail": "the saved contract is not valid JSON"}
    names = sorted({".".join(str(part) for part in error["loc"]) for error in errors if error["type"] == "missing"})
    if names:
        return {"basis": "inputs_missing", "detail": f"required study inputs are missing: {', '.join(names[:6])}"}
    ranged = [error for error in errors if error["type"] in _RANGE_TYPES
              or any(text in str(error["msg"]) for text in _RANGE_TEXT)]
    if ranged:
        first = ranged[0]
        where = ".".join(str(part) for part in first["loc"])
        message = str(first["msg"]).removeprefix("Value error, ")
        return {"basis": "range_violation", "detail": f"{where + ': ' if where else ''}{message}"}
    first = errors[0] if errors else {"loc": (), "msg": "invalid"}
    where = ".".join(str(part) for part in first["loc"])
    message = str(first["msg"]).removeprefix("Value error, ")
    return {"basis": "contract_invalid", "detail": f"the saved contract is internally inconsistent: "
                                                   f"{where + ': ' if where else ''}{message}"}


def _verification(record: dict[str, Any], contract: PipeStudyContract) -> dict[str, str] | None:
    """``None`` when the contract is the one the run recorded; otherwise the reason it cannot be trusted."""
    stored = record.get("contract_digest")
    if not isinstance(stored, str) or not stored:
        return {"basis": "digest_missing", "detail": "the run record stores no contract digest, so the saved contract "
                                                     "cannot be verified as the one the run used"}
    if contract_digest(contract) != stored:
        return {"basis": "digest_mismatch", "detail": "the saved contract does not match the contract digest stored "
                                                      "with the run record"}
    geometry = record.get("geometry_digest")
    if isinstance(geometry, str) and geometry and geometry != contract.domain.geometry_digest:
        return {"basis": "digest_mismatch", "detail": "the saved contract names a different source geometry than the "
                                                      "run record"}
    return None


def _unknown(failure: dict[str, str]) -> dict[str, Any]:
    basis, reason = failure["basis"], failure["detail"]
    pending = "not assessed: the saved contract is not available as verified evidence"
    source = "saved run contract and digest"
    rows = {category: _entry(category, category, category.replace("_", " "), "unknown", "missing", pending, source)
            for category in CATEGORIES}
    if basis == "inputs_missing":
        rows["required_inputs"] = _entry("required_inputs", "required_inputs", "required inputs", "known", "missing",
                                         reason, "strict contract schema validation of the saved contract")
    if basis == "range_violation":
        rows["validity_range"] = _entry("validity_range", "validity_range", "validity range", "known", "out_of_range",
                                        reason, "contract validity limits (Reynolds regime limits, development length)")
    rows["wider_component"] = _wider_component()
    return {"state": "unknown", "reason": _text(reason), "basis": basis, "scope": None,
            "entries": [rows[category] for category in CATEGORIES]}


def _wider_component() -> dict[str, Any]:
    return _entry("wider_component", "wider_component", "wider component", "unknown", "missing",
                  "the contract digest identifies the source geometry but not its full body inventory; other bodies "
                  "of the component are not shown to be covered by this run", "saved contract domain geometry_digest")


def _known(contract: PipeStudyContract) -> dict[str, Any]:
    domain = contract.domain
    version = contract.contract_version
    turbulence = contract.turbulence_model
    regime = "laminar" if contract.regime == "laminar" else f"turbulent RANS ({turbulence}, {contract.wall_treatment})"
    entries = [
        _entry("solved_domain", "solved_domain", "solved domain", "known", "covered",
               f"one straight smooth tube bore, inner diameter {domain.inner_diameter_m:.6g} m, length "
               f"{domain.length_m:.6g} m (source part {domain.source_part_id})",
               f"saved contract {version}; geometry_digest {domain.geometry_digest}"),
        _entry("modelled_physics", "modelled_physics", "modelled physics", "known", "covered",
               f"single-phase, steady, incompressible, {regime} flow of {contract.fluid.name} at constant properties",
               f"saved contract {version} regime and turbulence settings; solver {STUDY_SOLVER}"),
    ]
    entries += [_entry(f"unmodelled.{effect}", "unmodelled_physics", label, "known", "skipped", detail,
                       f"{version} has no input for it; solver {STUDY_SOLVER}", outputs)
                for effect, label, detail, outputs in UNMODELLED]
    limit = (f"laminar requires Re <= {LAMINAR_RE_MAX:g}" if contract.regime == "laminar"
             else f"turbulent_rans requires Re >= {TURBULENT_RE_MIN:g}")
    station = UPSTREAM_STATION_FRACTION * domain.length_m
    entries += [
        _wider_component(),
        _entry("required_inputs", "required_inputs", "required inputs", "known", "none",
               "no required study input is missing: the saved contract validates against the strict study schema "
               "and matches the stored contract digest", "strict contract schema validation; contract_digest"),
        _entry("validity_range.reynolds", "validity_range", "Reynolds number and regime", "known", "covered",
               f"Re = {contract.reynolds:.0f} from the saved inlet and fluid; {limit}",
               "PipeStudyContract regime limits"),
        _entry("validity_range.development_length", "validity_range", "development length", "known", "covered",
               f"upstream pressure station at {station:.4g} m; developed flow needs "
               f"{contract.required_length_m:.4g} m (entrance length x {DEVELOPMENT_MARGIN:g})",
               "PipeStudyContract development-length rule"),
    ]
    order = {category: index for index, category in enumerate(CATEGORIES)}
    entries.sort(key=lambda row: order[row["category"]])
    scope = {"domain": {"kind": "straight_smooth_tube_bore", "inner_diameter_m": domain.inner_diameter_m,
                        "length_m": domain.length_m, "geometry_digest": domain.geometry_digest,
                        "source_part_id": domain.source_part_id},
             "physics": {"phase": "single_phase", "time": "steady", "compressibility": "incompressible",
                         "regime": contract.regime, "turbulence_model": turbulence,
                         "wall_treatment": contract.wall_treatment}}
    return {"state": "known", "reason": None, "basis": "verified", "scope": scope, "entries": entries}


def coverage_manifest(record: dict[str, Any], contract: PipeStudyContract | None,
                      failure: dict[str, str] | None = None) -> dict[str, Any]:
    """The coverage manifest of one run; ``failure`` says why ``contract`` is ``None`` when the reader knows."""
    if contract is None:
        return _unknown(failure or contract_failure(None))
    problem = _verification(record, contract)
    return _unknown(problem) if problem else _known(contract)
