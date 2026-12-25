"""A straight pipe in the flowsheet: what friction, fittings and height take from the pressure of the stream.

Friction is the screening correlation of `correlations` (Darcy-Weisbach, `fluids`). The stream keeps its composition and
temperature: the wall is opaque and insulated, nothing grows and no heat is exchanged.
"""

from __future__ import annotations

import copy
import math
from typing import Any

from app.modules.process_stack._common import EvaluationRefusal

EVALUATOR_ID = "jarvis.pipe"
MODEL_VERSION = "pipe_v1"
G = 9.80665
MOSTLY_WATER = 0.9  # by mass: below it the density of water is no longer a fair stand-in
SINGLE_PHASE = 1e-6  # vapor fraction this near 0 or 1 is one phase


class PipeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _friction(**flow: float) -> tuple[float, float, float, bool]:
    """Reynolds, friction factor, pressure drop, and whether the flow is between laminar and turbulent.

    There the correlation refuses, because nobody knows which of the two holds. A pump must be able to feed either, so
    the turbulent value, the larger one, is used and said.
    """
    from app.modules.process_stack.correlations import darcy_pipe_pressure_drop

    try:
        return (*darcy_pipe_pressure_drop(**flow), False)
    except EvaluationRefusal as refused:
        if refused.backend_code != "transitional_regime":
            raise PipeError(f"PIPE_{refused.backend_code.upper()}", refused.message) from None
    from fluids.core import K_from_f, Reynolds, dP_from_K
    from fluids.friction import friction_factor

    reynolds = float(Reynolds(V=flow["velocity"], D=flow["diameter"], rho=flow["density"], mu=flow["dynamic_viscosity"]))
    factor = float(friction_factor(Re=reynolds, eD=flow["roughness"] / flow["diameter"], Method="Clamond"))
    drop = float(dP_from_K(K=K_from_f(fd=factor, L=flow["length"], D=flow["diameter"]), rho=flow["density"], V=flow["velocity"]))
    return reynolds, factor, drop, True


def coolprop_water_density(temperature_k: float, pressure_pa: float) -> float | None:
    from CoolProp.CoolProp import PropsSI

    try:
        value = float(PropsSI("D", "T", temperature_k, "P", pressure_pa, "Water"))
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def evaluate(unit: dict[str, Any], inlet: dict[str, Any], *, guess: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """The outlet stream and what the pipe reports.

    ``guess``: the pressure that enters is not computed yet (a check before the run, the first turn of a loop), so a pipe
    that would use it all is no reason to stop: the pressure goes through as it is until there is a real one.
    """
    from app.modules.process_stack.shear_exposure import coolprop_water_viscosity

    values = {key: float(item["si"]) for key, item in unit["params"].items()}
    outlet = copy.deepcopy(inlet)
    density, flow, pressure = inlet.get("density_kg_m3"), inlet.get("mass_flow_kg_s"), inlet.get("pressure_Pa")
    result: dict[str, Any] = {
        "owner": "jarvis_bio", "calculated": True, "evaluator": EVALUATOR_ID, "version": 1,
        "model_version": MODEL_VERSION, "fidelity": "screening — straight pipe, one phase, no heat exchange",
        "caveats": [], "reported": {}}
    if flow is None or pressure is None or inlet.get("temperature_K") is None:
        raise PipeError("PIPE_INLET_UNKNOWN", "Flow, pressure or temperature of the stream entering the pipe is not known.")
    vapor = float(inlet.get("vapor_fraction") or 0.0)
    if SINGLE_PHASE < vapor < 1.0 - SINGLE_PHASE:
        raise PipeError("PIPE_TWO_PHASES", "The stream is partly gas and partly liquid: this pipe computes one phase only.")
    caveats: list[str] = []
    if density is None:  # the guess a loop starts from has not been through DWSIM
        water = float((inlet.get("mass_fractions") or {}).get("Water") or 0.0) >= MOSTLY_WATER
        density = coolprop_water_density(float(inlet["temperature_K"]), float(pressure)) if vapor < 0.5 and water else None
        if density is None and guess:
            density = 1000.0
        if density is None:
            raise PipeError("PIPE_DENSITY_MISSING", "The stream that closes this loop enters the pipe without a computed density, "
                            "and it is not water: close the loop at another stream, one that enters a DWSIM unit.")
        caveats.append("Density of pure water at the state of the stream, which a loop has not computed yet.")
    viscosity = values.get("fluid_viscosity")
    if viscosity is None:
        if vapor > 0.5:
            raise PipeError("PIPE_VISCOSITY_MISSING", "The stream is a gas: give its viscosity.")
        viscosity = coolprop_water_viscosity(float(inlet["temperature_K"]), float(pressure))
        if viscosity is None:
            raise PipeError("PIPE_VISCOSITY_MISSING", "The viscosity of this stream is not known: give it.")
        caveats.append("Viscosity of pure water at the temperature of the stream; give it for any other fluid.")
    diameter, tubes = values["inner_diameter"], values["parallel_pipes"]
    velocity = float(flow) / tubes / float(density) / (math.pi * diameter**2 / 4)
    reynolds = factor = friction = fittings = 0.0
    if velocity > 0:
        reynolds, factor, friction, between = _friction(
            density=float(density), dynamic_viscosity=viscosity, velocity=velocity, diameter=diameter,
            length=values["length"], roughness=values["roughness"])
        fittings = values["k_minor"] * float(density) * velocity**2 / 2
        if between:
            caveats.append(f"Reynolds {reynolds:.0f} is between laminar and turbulent: the larger loss, the turbulent one, is used.")
    height = float(density) * G * values["elevation_change"]
    drop = friction + fittings + height
    if drop >= float(pressure) and guess:
        drop = 0.0
        caveats.append("The pressure before the pipe is still a guess: its loss is not taken away yet.")
    elif drop >= float(pressure):
        raise PipeError("PIPE_PRESSURE_EXHAUSTED", f"The pipe takes {drop / 1e5:.3g} bar and the stream enters with "
                        f"{float(pressure) / 1e5:.3g} bar: a larger diameter, less length or more pressure before it.")
    if vapor > 0.5 and abs(drop) > 0.1 * float(pressure):
        caveats.append("The gas loses more than a tenth of its pressure: its density changes along the pipe, here it does not.")
    outlet["pressure_Pa"] = float(pressure) - drop
    result["caveats"] = caveats
    result["reported"] = {
        "pressure_drop": {"value": drop, "units": "Pa"}, "friction_loss": {"value": friction, "units": "Pa"},
        "fittings_loss": {"value": fittings, "units": "Pa"}, "height_loss": {"value": height, "units": "Pa"},
        "velocity": {"value": velocity, "units": "m/s"}, "reynolds_number": {"value": reynolds, "units": "1"},
        "friction_factor": {"value": factor, "units": "1"}}
    return outlet, result
