"""One admission of a saved mesh setup (spec 478), shared by the Design save and the mesh run.

A setup is the explicit region mapping, the native mesh settings, the run limits, an optional
user ``locationInMesh`` point and the bands of the independent mesh reading, each value with its
source. Saving and running admit it with this same function, so a setup that saves is a setup
the run accepts up to launch, against the host readings of that moment, except for what only the
run can check: the installed tool versions and the tessellation of the exported surfaces.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.modules.bluecad.cfd_pipe.mesh_limits import (
    SOURCES,
    HostReadings,
    MeshLimitAdmission,
    MeshLimitError,
    admit_mesh_limits,
    pre_launch_cell_refusals,
)
from app.modules.bluecad.cfd_pipe.mesh_location import Point, enclosure_bounds_m, select_location
from app.modules.bluecad.cfd_pipe.mesh_reading import DEFAULT_BANDS
from app.modules.bluecad.cfd_pipe.region_mapping import CheckedRegion, RegionMapping, check_native_candidate
from app.modules.bluecad.cfd_pipe.snappy_settings import (
    PATCH_ROLES,
    MeshSettingError,
    MeshSettingsAdmission,
    admit_mesh_settings,
    background_cells,
    mesh_dictionaries,
)

BAND_DOMAIN = "greater than 0 and less than 1"  # a relative error band; 1 would admit any measurement


@dataclass(frozen=True)
class MeshSetupAdmission:
    region: CheckedRegion
    settings: MeshSettingsAdmission
    limits: MeshLimitAdmission
    location_point: Point | None
    location_source: str
    bands: dict[str, float]
    band_sources: dict[str, str]


def _source(name: str, given: bool, source: Any) -> str:
    source = source if source is not None else (None if given else "default")
    if source not in SOURCES or (source == "default") == given:
        raise MeshSettingError("SETTING_SOURCE_INVALID", name,
                               "a set value needs its source: user, chat or local_model", {"source": source})
    return source


def admit_bands(values: Mapping[str, Any] | None, sources: Mapping[str, str] | None) -> tuple[dict, dict]:
    values, sources = dict(values or {}), dict(sources or {})
    unknown = sorted((set(values) | set(sources)) - set(DEFAULT_BANDS))
    if unknown:
        raise MeshSettingError("SETTING_UNKNOWN", f"bands.{unknown[0]}", "is not a mesh reading band")
    bands, origin = {}, {}
    for name, default in DEFAULT_BANDS.items():
        origin[name] = _source(f"bands.{name}", name in values, sources.get(name))
        value = values.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) \
                or not 0 < value < 1:
            raise MeshSettingError("SETTING_OUT_OF_DOMAIN", f"bands.{name}", f"must be {BAND_DOMAIN}",
                                   {"value": value, "domain": BAND_DOMAIN})
        bands[name] = float(value)
    return bands, origin


def admit_location(location: Mapping[str, Any] | None) -> tuple[Point | None, str]:
    location = dict(location or {})
    unknown = sorted(set(location) - {"point", "source"})
    if unknown:
        raise MeshSettingError("SETTING_UNKNOWN", f"locationInMesh.{unknown[0]}", "is not a location field")
    point = location.get("point")
    source = _source("locationInMesh", point is not None, location.get("source"))
    if point is None:
        return None, source
    if not isinstance(point, list | tuple) or len(point) != 3 or any(
            isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) for v in point):
        raise MeshSettingError("SETTING_WRONG_TYPE", "locationInMesh", "must be 3 finite numbers in m",
                               {"value": point})
    return (float(point[0]), float(point[1]), float(point[2])), source


def admit_mesh_setup(setup: Mapping[str, Any], geometry_spec: dict[str, Any],
                     readings: HostReadings) -> MeshSetupAdmission:
    """Admit every part of a setup as the run would before launching any tool; raise on the first refusal."""
    mapping = setup["mapping"]
    region = check_native_candidate(mapping if isinstance(mapping, RegionMapping)
                                    else RegionMapping.model_validate(mapping), geometry_spec)
    settings_part, limits_part = setup.get("settings") or {}, setup.get("limits") or {}
    settings = admit_mesh_settings(settings_part.get("values"), settings_part.get("sources"))
    limits = admit_mesh_limits(limits_part.get("values"), limits_part.get("sources"), readings)
    refusals = pre_launch_cell_refusals(limits, background_cells(settings), settings.values["maxGlobalCells"])
    if refusals:
        raise MeshLimitError("LIMIT_PRE_LAUNCH", "cell_limit", "; ".join(refusals), {"reasons": refusals})
    bands_part = setup.get("bands") or {}
    bands, band_sources = admit_bands(bands_part.get("values"), bands_part.get("sources"))
    point, point_source = admit_location(setup.get("location"))
    location = select_location(region, settings, point)
    patches = {role: getattr(region.mapping, role).name for role in PATCH_ROLES}
    mesh_dictionaries(settings, patches, *enclosure_bounds_m(region), location.point)
    return MeshSetupAdmission(region, settings, limits, point, point_source, bands, band_sources)
