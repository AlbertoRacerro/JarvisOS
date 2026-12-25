"""Typed settings of particle tracks, collimated light and exposure (spec 504): pure data and validation.

One contract serves the user and the AI: the same names, ranges, units, defaults and per-setting
source. Three groups are admitted separately, so a threshold-only change leaves the tracks and the
light field digests as they were. Settings the spec names no default for are required. Fixed
settings are listed with the value used and the reason they cannot be edited.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from app.modules.bluecad.cfd_pipe.mesh_limits import SOURCES

ALGORITHM = "504-light-v1"
MAX_SEEDS = 200
MAX_BEAMS = 8
MAX_FLUX_W_M2 = 5000.0
MAX_ABSORPTION_1_M = 10_000.0
MAX_THRESHOLD_W_M2 = 5000.0
INTERPOLATION_SCHEMES = ("cellPoint", "cell")
STAGNATION_FLOOR_FRACTION = 1e-4  # of the mean inlet speed
BOUNDARY_TOLERANCE_M = 1e-6
MIN_SEED_SHIFT_M = 1e-7
SEED_SHIFT_SINGLE_STEPS = 4
MAX_FIELD_RAYS = 1_000_000
RAY_SETTINGS: dict[str, Any] = {
    "direction": "backward", "nSubCycle": 2, "lifeTime": 1_000_000, "interpolationScheme": "cellPoint",
}


@dataclass(frozen=True)
class LightField:
    group: Literal["tracks", "light", "exposure"]
    unit: str
    domain: str
    default: Any  # None: required, the spec states no default


EDITABLE_FIELDS: dict[str, LightField] = {
    "seeds": LightField("tracks", "m", f"1 to {MAX_SEEDS} points inside the fluid, no two equal", None),
    "nSubCycle": LightField("tracks", "steps per cell", "integer 2 to 100", 5),
    "lifeTime": LightField("tracks", "maximum steps", "integer 1000 to 1000000", 100_000),
    "interpolationScheme": LightField("tracks", "", " or ".join(INTERPOLATION_SCHEMES), "cellPoint"),
    "window_patches": LightField("light", "", "whole mapped patches, not the wall of an internal body", None),
    "beams": LightField("light", "direction of travel; W/m2 normal to the beam",
                        f"1 to {MAX_BEAMS} beams: nonzero direction, flux above 0 up to {MAX_FLUX_W_M2:g}", None),
    "absorption_coefficient_1_m": LightField("light", "1/m", f"0 to {MAX_ABSORPTION_1_M:g}", None),
    "dark_threshold_w_m2": LightField("exposure", "W/m2", f"0 to {MAX_THRESHOLD_W_M2:g}; equality is light", None),
}

READ_ONLY_SETTINGS: dict[str, dict[str, Any]] = {
    "trackLength": {"value": None, "reason": "not set: it replaces nSubCycle"},
    "direction": {"value": "forward", "reason": "only forward has a meaning as a history"},
    "bounds": {"value": None, "reason": "not set and not checked"},
    "seedSampleSet": {"value": "cloud", "reason": "other seed sets are not checked"},
    "otherInterpolationSchemes": {"value": None, "reason": "not checked"},
    **{f"ray_{name}": {"value": value, "reason": "the field is uniform, so the ray is straight whatever it is; "
                       "higher values only cost memory and disk"} for name, value in RAY_SETTINGS.items()},
    "stagnation_floor_fraction": {"value": STAGNATION_FLOOR_FRACTION,
                                  "reason": "part of the timing rule, as a fraction of the mean inlet speed"},
    "boundary_tolerance_m": {"value": BOUNDARY_TOLERANCE_M, "reason": "part of the end-point matching rule"},
    "seed_shift_m": {"value": f"max({MIN_SEED_SHIFT_M:g}, {SEED_SHIFT_SINGLE_STEPS} single-precision steps of the "
                              "largest coordinate)", "reason": "the tool drops seeds placed exactly on a wall"},
    "max_field_rays": {"value": MAX_FIELD_RAYS, "reason": "cap of the cell-centre field, one ray per cell and beam"},
}

NOT_INCLUDED = (
    "refraction and reflection at the wall", "scattering", "light spectrum",
    "diffuse light other than through several beams",
)
TURBULENCE_NOTE = ("Tracks follow the mean velocity. In a turbulent flow the eddies that move cells between light and "
                   "dark are missing, so dark spells from mixing are not predicted.")


class LightSettingError(ValueError):
    """A value that refuses the launch; ``field`` names the setting."""

    def __init__(self, code: str, field: str, message: str, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {field}: {message}")
        self.code = code
        self.field = field
        self.detail = detail or {}


@dataclass(frozen=True)
class LightAdmission:
    group: str
    values: dict[str, Any]
    sources: dict[str, str]
    digest: str


def _finite_number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise LightSettingError("SETTING_WRONG_TYPE", name, "must be a finite number", {"value": value})
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number):
        raise LightSettingError("SETTING_NOT_FINITE", name, "must be finite", {"value": value})
    return number


def _out_of_domain(name: str, value: Any) -> LightSettingError:
    return LightSettingError("SETTING_OUT_OF_DOMAIN", name, f"must be {EDITABLE_FIELDS[name].domain}",
                             {"value": value})


def _integer(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LightSettingError("SETTING_WRONG_TYPE", name, "must be an integer", {"value": value})
    if not low <= value <= high:
        raise _out_of_domain(name, value)
    return value


def _bounded(name: str, value: Any, high: float) -> float:
    number = _finite_number(name, value)
    if not 0.0 <= number <= high:
        raise _out_of_domain(name, value)
    return number


def _vector(name: str, value: Any) -> list[float]:
    if not isinstance(value, list | tuple) or len(value) != 3:
        raise LightSettingError("SETTING_WRONG_TYPE", name, "must be 3 numbers", {"value": value})
    return [_finite_number(name, item) for item in value]


def _seeds(value: Any) -> list[list[float]]:
    if not isinstance(value, list | tuple) or not 1 <= len(value) <= MAX_SEEDS:
        raise _out_of_domain("seeds", value)
    seeds = [_vector("seeds", point) for point in value]
    # The tool writes its points in single precision: seeds equal there cannot be told apart in its output.
    seen: dict[tuple[float, ...], int] = {}
    with np.errstate(over="ignore"):
        single = np.asarray(seeds, dtype=np.float32)
    if not np.isfinite(single).all():
        raise _out_of_domain("seeds", value)
    for index, point in enumerate(single):
        key = tuple(float(v) + 0.0 for v in point)
        if key in seen:
            raise LightSettingError("SEEDS_EQUAL", "seeds", f"seeds {seen[key]} and {index} are equal",
                                    {"seeds": [seen[key], index]})
        seen[key] = index
    return seeds


def _beams(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list | tuple) or not 1 <= len(value) <= MAX_BEAMS:
        raise _out_of_domain("beams", value)
    beams = []
    for beam in value:
        if not isinstance(beam, Mapping) or set(beam) != {"direction", "flux_w_m2"}:
            raise LightSettingError("SETTING_WRONG_TYPE", "beams", "each beam has a direction and a flux_w_m2",
                                    {"value": value})
        direction = _vector("beams", beam["direction"])
        flux = _finite_number("beams", beam["flux_w_m2"])
        norm = math.hypot(*direction)
        if not (math.isfinite(norm) and norm > 0.0 and 0.0 < flux <= MAX_FLUX_W_M2):
            raise _out_of_domain("beams", value)
        beams.append({"direction": direction, "flux_w_m2": flux})
    return beams


def _scheme(value: Any) -> str:
    if value not in INTERPOLATION_SCHEMES:
        raise _out_of_domain("interpolationScheme", value)
    return str(value)


def _admit(group: str, values: Mapping[str, Any] | None, sources: Mapping[str, str] | None,
           checks: Mapping[str, Any]) -> LightAdmission:
    values = dict(values or {})
    sources = dict(sources or {})
    keys = sorted(set(values) | set(sources))
    for key in keys:
        if key in READ_ONLY_SETTINGS:
            raise LightSettingError("SETTING_READ_ONLY", key, READ_ONLY_SETTINGS[key]["reason"])
        if key not in checks:
            raise LightSettingError("SETTING_UNKNOWN", key, f"is not an editable {group} setting")
    admitted: dict[str, Any] = {}
    origin: dict[str, str] = {}
    for name, check in checks.items():
        spec = EDITABLE_FIELDS[name]
        if name not in values and spec.default is None:
            raise LightSettingError("SETTING_REQUIRED", name, "has no default and must be set")
        source = sources.get(name, "default" if name not in values else None)
        if source not in SOURCES or (source == "default") != (name not in values):
            raise LightSettingError("SETTING_SOURCE_INVALID", name,
                                    "a set value needs its source: user, chat or local_model", {"source": source})
        admitted[name] = check(values.get(name, spec.default))
        origin[name] = source
    payload = json.dumps({"algorithm": ALGORITHM, "group": group, "values": admitted}, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return LightAdmission(group, admitted, origin, "sha256:" + hashlib.sha256(payload.encode()).hexdigest())


def admit_track_settings(values: Mapping[str, Any] | None,
                         sources: Mapping[str, str] | None) -> LightAdmission:
    return _admit("tracks", values, sources, {
        "seeds": _seeds,
        "nSubCycle": lambda v: _integer("nSubCycle", v, 2, 100),
        "lifeTime": lambda v: _integer("lifeTime", v, 1000, 1_000_000),
        "interpolationScheme": _scheme,
    })


def admit_light_settings(values: Mapping[str, Any] | None, sources: Mapping[str, str] | None,
                         patches: Mapping[str, str]) -> LightAdmission:
    """``patches`` maps each mesh role to its patch name; the internal body's wall is opaque."""
    opaque = patches.get("solid_wall")
    mapped = set(patches.values())

    def window(value: Any) -> list[str]:
        if not isinstance(value, list | tuple) or not value or not all(isinstance(v, str) for v in value):
            raise _out_of_domain("window_patches", value)
        if opaque is not None and opaque in value:
            raise LightSettingError("WINDOW_OPAQUE", "window_patches",
                                    f"{opaque} is the wall of an internal body and is opaque", {"patch": opaque})
        unknown = sorted(set(value) - mapped)
        if unknown:
            raise LightSettingError("WINDOW_UNKNOWN", "window_patches", f"no mapped patch {', '.join(unknown)}",
                                    {"patches": sorted(mapped)})
        return sorted(set(value))

    return _admit("light", values, sources, {
        "window_patches": window,
        "beams": _beams,
        "absorption_coefficient_1_m": lambda v: _bounded("absorption_coefficient_1_m", v, MAX_ABSORPTION_1_M),
    })


def admit_exposure_settings(values: Mapping[str, Any] | None,
                            sources: Mapping[str, str] | None) -> LightAdmission:
    return _admit("exposure", values, sources, {
        "dark_threshold_w_m2": lambda v: _bounded("dark_threshold_w_m2", v, MAX_THRESHOLD_W_M2),
    })
