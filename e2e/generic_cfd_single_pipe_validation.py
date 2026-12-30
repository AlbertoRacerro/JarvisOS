"""Spec 506 criterion 1: laminar Hagen-Poiseuille pipe flow, Re 100, on the generic CFD path with no internal body.

Drives the product chain in-process on a fresh temporary data root: one native cylinder ``draft_body``
(D = 10 mm, L = 30 D, axis along x) -> Design component -> mapping of inlet, outlet and wall with no internal
body -> checked Spec 478 mesh -> Spec 491 ``simpleFoam`` laminar run with a ``volumetric_flow_rate`` inlet at the
Q that gives Re = 4 Q / (pi nu D) = 100. Three meshes with a refinement ratio of about 1.5 are run.

The three meshes are a systematic series: snappyHexMesh surface and feature refinement are switched off
(``surfaceLevel (0 0)``, ``featureLevel 0``, user-sourced, the same on every mesh), so the fluid is one uniform
background hex size snapped to the wall, and only the background cell count changes, by the ratio, with an odd
count across the box on every mesh (the pipe axis always runs through cell centres). With the product default
``surfaceLevel (2 2)`` the refined band near the wall is a fixed number of cells thick, so it thins as the background
is refined: the share of the section volume in each refinement level and the 2:1 transitions move through the
flow from mesh to mesh, and h = (V/N)^(1/3) does not follow the background ratio (the first real run measured
r21 1.35 and r32 1.28 with a background ratio of 1.5). The GCI is refused when an actual ratio from
h = (V/N)^(1/3) lies outside REFINEMENT_RATIO_WINDOW.

Per mesh the harness measures the cross-section area A and the wall perimeter P from the checked mesh and records
them BEFORE it reads any solver field. After the run it computes the area-averaged static pressure on two complete
cross-sections (10 D after the inlet and 2 D before the outlet) and the wall shear averaged over that section from
the final-time fields, and compares them with the references of Bird, Stewart and Lightfoot, section 2.3:

    dp_ref    = 128 mu L_s Q / (pi D_eff^4),   D_eff = sqrt(4 A / pi)
    tau_w_ref = dp_ref A / (P L_s),            D_h = 4 A / P

The Roache grid convergence index (Fs 1.25, observed order bounded to [1, 2]) is computed on dp/dp_ref and
tau_w/tau_w_ref. The bands below are declared before any run and are not options.

Convergence: the product writes only its last time directory (``purgeWrite 1``) and has no residual-based stop, so
the change of the section dp over the last 100 iterations is measured with a second run of the same case with
``endTime`` reduced by 100. Before the probe is used the harness proves it is the same case: every file under
``0/``, ``constant/`` and ``system/`` of the probe has the same SHA-256 as the main run's, except ``system/controlDict``,
which must be identical once its top-level ``endTime`` entry is removed, with the same ``writeInterval``; and both
runs reach the residual target. (Comparing residuals between the two runs is not a test: once converged, the
initial residuals are round-off noise of the parallel solve and do not reproduce.)

    PYTHONPATH=backend backend/.venv/bin/python e2e/generic_cfd_single_pipe_validation.py <evidence-dir> \
        --registry <operator registry yaml> [--end-time 4000] [--base-cells 19] [--ratio 1.5] [--nu 1.004e-6]
        [--max-local-cells 2000000] [--processors N] [--wall-seconds S] [--memory-mb M] [--disk-mb M]
        [--timeout-s 14400]

Exit status: 0 when every band is met, 1 when the criterion is not met, 2 when a measurement is missing or a step
failed (``summary.json`` carries ``error``). A failed band is reported, never adjusted.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

# --- the case and the bands declared by Spec 506 criterion 1 (never options) ---------------------------------------
DIAMETER_MM = 10.0
LENGTH_DIAMETERS = 30.0
REYNOLDS = 100.0
SECTION_START_DIAMETERS = 10.0  # after the inlet
SECTION_END_DIAMETERS = 2.0  # before the outlet
SAFETY_FACTOR = 1.25
ORDER_BOUNDS = (1.0, 2.0)
DP_BAND = 0.02
TAU_BAND = 0.03
GCI_CAP = {"dp": 0.02, "tau": 0.03}
CONVERGENCE_WINDOW = 100  # iterations
WRITE_INTERVAL = 100  # iterations; the probe at endTime - 100 must have a written time directory
CONVERGENCE_DP_CHANGE = 0.001
MESH_LABELS = ("coarse", "medium", "fine")
# Actual ratios h_coarser / h_finer from h = (V/N)^(1/3) outside this window refuse the GCI (declared before the rerun
# that follows the first real run, never widened after a result).
REFINEMENT_RATIO_WINDOW = (1.3, 1.7)

# --- systematic mesh series (user-sourced native snappyHexMesh settings, the same on every mesh) ---------------------
MESH_SURFACE_LEVEL = (0, 0)  # no surface refinement: one uniform hex size in the fluid
MESH_FEATURE_LEVEL = 0  # no feature-edge refinement
MESH_PADDING_FRACTION = 0.005  # of the bounding-box diagonal: 1.5 mm around the pipe, at least 2 coarse cells
MIN_PADDING_CELLS = 2.0

# --- measurement constants (not bands) -------------------------------------------------------------------------------
AXIAL_NORMAL_MIN = 0.99  # |n . axis| of a face counted as lying in a cross-section plane
PLANE_GAP_M = 1e-5  # axial gap that separates two cross-section planes
COMPLETE_PLANE_FRACTION = 0.9  # a plane is a full cross-section above this fraction of the largest plane area
SECTION_AREA_SPREAD = 0.05  # complete planes in the section must agree with the section area within this
PROBE_CASE_DIRS = ("0", "constant", "system")
LENGTH_CHECK_RTOL = 0.01


class HarnessError(RuntimeError):
    """A measurement is missing or a step failed: the run is an error, not a result."""


# --- pure functions --------------------------------------------------------------------------------------------------
def flow_rate_for_reynolds(reynolds: float, nu: float, diameter: float) -> float:
    """Q such that Re = 4 Q / (pi nu D)."""
    return reynolds * math.pi * nu * diameter / 4.0


def effective_diameter(area: float) -> float:
    return math.sqrt(4.0 * area / math.pi)


def hydraulic_diameter(area: float, perimeter: float) -> float:
    return 4.0 * area / perimeter


def reference_pressure_drop(mu: float, length: float, q: float, d_eff: float) -> float:
    """Hagen-Poiseuille: dp = 128 mu L Q / (pi D^4)."""
    return 128.0 * mu * length * q / (math.pi * d_eff**4)


def reference_wall_shear(dp_ref: float, area: float, perimeter: float, length: float) -> float:
    """Force balance on the section: tau_w = dp A / (P L)."""
    return dp_ref * area / (perimeter * length)


def mesh_size(volume: float, cells: int) -> float:
    return (volume / cells) ** (1.0 / 3.0)


def nearest_odd(value: float) -> int:
    """The odd integer nearest to ``value`` (a tie goes up), at least 1."""
    return max(1, 2 * math.floor((value - 1.0) / 2.0 + 0.5) + 1)


def refinement_series(base_cells: int, ratio: float, meshes: int = len(MESH_LABELS)) -> list[int]:
    """Background cells across the box, coarse first: odd counts nearest to base * ratio^k."""
    if base_cells < 3 or base_cells % 2 == 0:
        raise HarnessError(f"base cells {base_cells} must be odd and at least 3")
    return [nearest_odd(base_cells * ratio**k) for k in range(meshes)]


def check_refinement_ratio(name: str, ratio: float) -> None:
    low, high = REFINEMENT_RATIO_WINDOW
    if not (math.isfinite(ratio) and low <= ratio <= high):
        raise HarnessError(f"actual refinement ratio {name} = {ratio:.4g} from h = (V/N)^(1/3) is outside "
                           f"[{low}, {high}]: the mesh series is not systematic and no GCI is computed")


def check_refinement_ratios(h: list[float]) -> dict[str, float]:
    """``h`` ordered fine, medium, coarse; refuses the GCI when r21 or r32 lies outside the window."""
    r21, r32 = h[1] / h[0], h[2] / h[1]
    check_refinement_ratio("r21", r21)
    check_refinement_ratio("r32", r32)
    return {"r21": r21, "r32": r32}


def grid_convergence(phi: list[float], h: list[float]) -> dict[str, Any]:
    """Roache GCI on three solutions ordered fine, medium, coarse (Celik et al. 2008 for the observed order).

    ``convergent`` is False for a non-monotone or divergent triple; then no order or index is reported.
    """
    p1, p2, p3 = (float(v) for v in phi)
    r21, r32 = h[1] / h[0], h[2] / h[1]
    e21, e32 = p2 - p1, p3 - p2
    out: dict[str, Any] = {"phi": [p1, p2, p3], "h": [float(v) for v in h], "r21": r21, "r32": r32,
                           "e21": e21, "e32": e32, "safety_factor": SAFETY_FACTOR, "order_bounds": list(ORDER_BOUNDS),
                           "monotone": False, "convergent": False, "observed_order": None, "order_used": None,
                           "gci_fine": None, "extrapolated": None, "reason": None}
    if e21 == 0.0 or e32 == 0.0 or not math.isfinite(e21) or not math.isfinite(e32):
        out["reason"] = "a solution difference is zero or not finite"
        return out
    ratio = e32 / e21
    out["monotone"] = ratio > 0.0
    if not out["monotone"]:
        out["reason"] = "non-monotone: the two solution differences have opposite signs"
        return out
    if ratio <= 1.0:
        out["reason"] = "divergent: the error does not shrink from the coarse pair to the fine pair"
        return out
    out["convergent"] = True
    p = math.log(ratio) / math.log(r21)
    for _ in range(1000):
        if p <= 1e-9:
            break
        q = math.log((r21**p - 1.0) / (r32**p - 1.0))
        p_next = abs(math.log(ratio) + q) / math.log(r21)
        if abs(p_next - p) < 1e-12:
            p = p_next
            break
        p = p_next
    else:
        out["reason"] = "observed order did not converge"
        return out
    if not math.isfinite(p) or p <= 1e-9:
        out["reason"] = "observed order is not positive"
        return out
    used = min(max(p, ORDER_BOUNDS[0]), ORDER_BOUNDS[1])
    out["observed_order"], out["order_used"] = p, used
    out["gci_fine"] = SAFETY_FACTOR * abs(e21 / p1) / (r21**used - 1.0)
    out["extrapolated"] = (r21**used * p1 - p2) / (r21**used - 1.0)
    return out


def judge_quantity(gci: dict[str, Any], fine_ratio: float, band: float, gci_cap: float) -> dict[str, Any]:
    """Acceptance for one quantity: |phi_fine - 1| <= max(band, 2 GCI_fine) and GCI_fine <= gci_cap."""
    discrepancy = abs(fine_ratio - 1.0)
    gci_fine = gci["gci_fine"]
    allowed = max(band, 2.0 * gci_fine) if gci_fine is not None else None
    checks = {
        "convergent": bool(gci["convergent"]),
        "gci_within_cap": gci_fine is not None and gci_fine <= gci_cap,
        "discrepancy_within_allowed": allowed is not None and discrepancy <= allowed,
    }
    return {"discrepancy": discrepancy, "band": band, "gci_cap": gci_cap, "allowed": allowed,
            "gci_fine": gci_fine, "checks": checks, "passed": all(checks.values())}


def first_converged_iteration(rows: list[Any], fields: tuple[str, ...], target: float, window: int = 5) -> int | None:
    """First iteration that ends ``window`` consecutive iterations with every required initial residual below target."""
    run = 0
    for row in rows:
        run = run + 1 if all(name in row.initial and row.initial[name] < target for name in fields) else 0
        if run >= window:
            return int(row.iteration)
    return None


# --- mesh measurements -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MeshArrays:
    owner: np.ndarray
    neighbour: np.ndarray
    face_centres: np.ndarray
    face_areas: np.ndarray  # area vectors
    cell_centres: np.ndarray
    volumes: np.ndarray
    patches: dict[str, tuple[int, int]]


def axial_planes(m: MeshArrays, axis: int) -> list[dict[str, Any]]:
    """Cross-section planes: internal faces normal to the axis, grouped by axial position."""
    n_int = len(m.neighbour)
    vectors = m.face_areas[:n_int]
    mag = np.linalg.norm(vectors, axis=1)
    index = np.nonzero(np.abs(vectors[:, axis]) >= AXIAL_NORMAL_MIN * mag)[0]
    if len(index) == 0:
        raise HarnessError("no internal face is normal to the pipe axis")
    x = m.face_centres[index, axis]
    order = np.argsort(x)
    breaks = np.nonzero(np.diff(x[order]) > PLANE_GAP_M)[0] + 1
    planes = []
    for group in np.split(order, breaks):
        faces = index[group]
        area = float(mag[faces].sum())
        planes.append({"x": float(np.average(m.face_centres[faces, axis], weights=mag[faces])),
                       "faces": faces, "area": area})
    return planes


def measure_section(m: MeshArrays, axis: int, inlet: str, outlet: str, wall: str,
                    diameter: float) -> dict[str, Any]:
    """A, P and the two bounding planes of the compared section, from the mesh only (no solver field)."""
    def patch_slice(name: str) -> slice:
        if name not in m.patches:
            raise HarnessError(f"mesh has no patch {name!r}")
        start, count = m.patches[name]
        return slice(start, start + count)

    x_in = float(m.face_centres[patch_slice(inlet), axis].mean())
    x_out = float(m.face_centres[patch_slice(outlet), axis].mean())
    if not x_out > x_in:
        raise HarnessError("the outlet is not downstream of the inlet along the +axis direction")
    length = x_out - x_in
    expected = LENGTH_DIAMETERS * diameter
    if abs(length - expected) > LENGTH_CHECK_RTOL * expected:
        raise HarnessError(f"mesh pipe length {length:.6g} m differs from {expected:.6g} m by more than "
                           f"{LENGTH_CHECK_RTOL:.0%}")
    target_a, target_b = x_in + SECTION_START_DIAMETERS * diameter, x_out - SECTION_END_DIAMETERS * diameter

    planes = axial_planes(m, axis)
    central = [pl for pl in planes if x_in + 2.0 * diameter <= pl["x"] <= x_out - 2.0 * diameter]
    if not central:
        raise HarnessError("no cross-section plane in the central part of the pipe")
    largest = max(pl["area"] for pl in central)
    complete = [pl for pl in planes if x_in < pl["x"] < x_out and pl["area"] >= COMPLETE_PLANE_FRACTION * largest]

    def nearest(target: float) -> dict[str, Any]:
        return min(complete, key=lambda pl: abs(pl["x"] - target))

    plane_a, plane_b = nearest(target_a), nearest(target_b)
    if not plane_b["x"] > plane_a["x"]:
        raise HarnessError("the section planes are not ordered along the axis")
    ls = plane_b["x"] - plane_a["x"]
    in_section = [pl for pl in complete if plane_a["x"] <= pl["x"] <= plane_b["x"]]

    slab = (m.cell_centres[:, axis] > plane_a["x"]) & (m.cell_centres[:, axis] < plane_b["x"])
    volume = float(m.volumes[slab].sum())
    area = volume / ls
    wall_faces = np.arange(m.patches[wall][0], m.patches[wall][0] + m.patches[wall][1])
    wall_x = m.face_centres[wall_faces, axis]
    wall_in = wall_faces[(wall_x > plane_a["x"]) & (wall_x < plane_b["x"])]
    if len(wall_in) == 0:
        raise HarnessError("no wall face lies in the compared section")
    wall_area = float(np.linalg.norm(m.face_areas[wall_in], axis=1).sum())
    perimeter = wall_area / ls
    plane_areas = [pl["area"] for pl in in_section]
    spread = max(abs(a - area) / area for a in plane_areas)
    if spread > SECTION_AREA_SPREAD:
        raise HarnessError(f"complete cross-sections in the section differ from the section area by {spread:.1%}")
    return {
        "axis": axis, "x_inlet_m": x_in, "x_outlet_m": x_out, "pipe_length_m": length,
        "target_start_m": target_a, "target_end_m": target_b,
        "plane_a": {"x_m": plane_a["x"], "area_m2": plane_a["area"], "faces": len(plane_a["faces"])},
        "plane_b": {"x_m": plane_b["x"], "area_m2": plane_b["area"], "faces": len(plane_b["faces"])},
        "section_length_m": ls, "section_length_diameters": ls / diameter,
        "section_volume_m3": volume, "section_cells": int(slab.sum()), "wall_faces": int(len(wall_in)),
        "area_m2": area, "wall_area_m2": wall_area, "perimeter_m": perimeter,
        "effective_diameter_m": effective_diameter(area), "hydraulic_diameter_m": hydraulic_diameter(area, perimeter),
        "complete_planes_in_section": len(in_section),
        "plane_area_min_m2": min(plane_areas), "plane_area_max_m2": max(plane_areas),
        "plane_faces_a": plane_a["faces"], "plane_faces_b": plane_b["faces"], "wall_faces_in_section": wall_in,
        "section_planes": [(pl["x"], pl["faces"]) for pl in in_section],
        "section_plane_covered_area_fraction": [{"x_m": pl["x"], "covered_area_fraction": pl["area"] / area}
                                                for pl in in_section],
        "plane_a_covered_area_fraction": plane_a["area"] / area,
        "plane_b_covered_area_fraction": plane_b["area"] / area,
    }


def plane_pressure(m: MeshArrays, faces: np.ndarray, p_cells: np.ndarray) -> float:
    """Area-averaged static pressure on a cross-section: linear face interpolation, weighted by face area."""
    own, nei = m.owner[faces], m.neighbour[faces]
    vectors = m.face_areas[faces]
    mag = np.linalg.norm(vectors, axis=1)
    unit = vectors / mag[:, None]
    d_own = np.abs(np.einsum("nk,nk->n", m.face_centres[faces] - m.cell_centres[own], unit))
    d_nei = np.abs(np.einsum("nk,nk->n", m.face_centres[faces] - m.cell_centres[nei], unit))
    p_face = (d_nei * p_cells[own] + d_own * p_cells[nei]) / (d_own + d_nei)
    return float(np.sum(p_face * mag) / mag.sum())


def mean_wall_shear(m: MeshArrays, wall: str, shear: np.ndarray, wall_faces_in_section: np.ndarray) -> float:
    """Area-weighted mean of |tau| over the wall faces of the section; ``shear`` is the patch field in patch order."""
    start, count = m.patches[wall]
    if shear.shape != (count, 3):
        raise HarnessError(f"wallShearStress on {wall!r} has shape {shear.shape}, expected {(count, 3)}")
    local = wall_faces_in_section - start
    area = np.linalg.norm(m.face_areas[wall_faces_in_section], axis=1)
    return float(np.sum(np.linalg.norm(shear[local], axis=1) * area) / area.sum())


def pressure_profile(m: MeshArrays, section: dict[str, Any], p_cells: np.ndarray) -> dict[str, Any]:
    """Diagnostic only: the section pressure on every complete plane against a straight line."""
    xs = np.array([x for x, _ in section["section_planes"]])
    ps = np.array([plane_pressure(m, faces, p_cells) for _, faces in section["section_planes"]])
    slope, intercept = np.polyfit(xs, ps, 1)
    span = abs(ps[-1] - ps[0]) or 1.0
    return {"planes": len(xs), "slope_per_m": float(slope),
            "max_deviation_from_line_over_dp": float(np.max(np.abs(ps - (slope * xs + intercept))) / span)}


# --- product chain ---------------------------------------------------------------------------------------------------
def geometry_spec() -> dict:
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "single_pipe_hagen_poiseuille",
        "parts": [{"part_id": "pipe", "kind": "draft_body", "label": "pipe",
                   "params": {"shape": "cylinder", "diameter": DIAMETER_MM, "length": DIAMETER_MM * LENGTH_DIAMETERS},
                   "frame": {"origin": [0.0, 0.0, 0.0], "direction": [1.0, 0.0, 0.0]}}],
        "connections": [],
    }


def background_blocks(cells_across: int, padding_fraction: float) -> list[int]:
    """Background blocks that give near-cubic cells over the padded bounding box of the pipe (axis x)."""
    d, length = DIAMETER_MM / 1000.0, DIAMETER_MM * LENGTH_DIAMETERS / 1000.0
    pad = padding_fraction * math.sqrt(length**2 + 2.0 * d**2)
    box_x, box_yz = length + 2.0 * pad, d + 2.0 * pad
    return [max(1, round(cells_across * box_x / box_yz)), cells_across, cells_across]


def padding_cells(cells_across: int, padding_fraction: float = MESH_PADDING_FRACTION) -> float:
    """Background cells between the pipe wall and the box side."""
    d, length = DIAMETER_MM / 1000.0, DIAMETER_MM * LENGTH_DIAMETERS / 1000.0
    pad = padding_fraction * math.sqrt(length**2 + 2.0 * d**2)
    return pad / ((d + 2.0 * pad) / cells_across)


def build_candidate(data_ws: str, geometry: dict, label: str) -> str:
    """Build a deterministic native CAD candidate in the current temporary data root."""
    from app.core.database import open_sqlite_connection
    from app.modules.bluecad.candidate_build import build_geometry_candidate
    from app.modules.bluecad.ledger import get_candidate

    candidate_id, attempt_id = str(uuid.uuid4()), str(uuid.uuid4())
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, parked_reason, "
            "spec_artifact_id, glb_artifact_id, report_artifact_id, promoted_decision_id, origin, "
            "parent_candidate_id, loop_config_json, created_at, updated_at, notes) VALUES "
            "(?, ?, ?, 'spec-506', 'generating', NULL, NULL, NULL, NULL, NULL, "
            "'template', NULL, '{}', ?, ?, 'spec 506 validation harness')", (candidate_id, data_ws, label, now, now))
        connection.execute(
            "INSERT INTO bluecad_attempts (id, candidate_id, attempt_no, route_class, proposal_ai_job_id, "
            "proposal_outcome, build_outcome, validation_verdict, spec_artifact_id, report_artifact_id, "
            "manifest_artifact_id, started_at, finished_at, error_detail_json) VALUES "
            "(?, ?, 1, 'deterministic:validation', NULL, 'not_applicable', NULL, NULL, NULL, NULL, NULL, ?, NULL, '{}')",
            (attempt_id, candidate_id, now))
        connection.commit()
    built = build_geometry_candidate(data_ws, candidate_id, attempt_id, geometry,
                                     producer_notes=label, failure_reason="template_build_failed", timeout_s=300)
    candidate = get_candidate(data_ws, candidate_id)
    if not built or candidate is None or candidate.status != "valid":
        raise HarnessError(f"candidate not valid: {candidate}")
    return candidate_id


_CONTROL_ENTRY = r"^{name}[ \t]+([^;\s]+)[ \t]*;[ \t]*$"


def _control_entry(text: str, name: str) -> tuple[str, str]:
    """The single top-level ``name value;`` entry of a controlDict and the text with that line neutralised."""
    pattern = re.compile(_CONTROL_ENTRY.format(name=re.escape(name)), re.MULTILINE)
    found = pattern.findall(text)
    if len(found) != 1:
        raise HarnessError(f"controlDict has {len(found)} top-level {name!r} entries, expected 1")
    return found[0], pattern.sub(f"{name} <compared separately>;", text)


def case_input_digests(case: Path) -> dict[str, Any]:
    """SHA-256 of every file under 0/, constant/ and system/; controlDict hashed without its endTime value."""
    files: dict[str, str] = {}
    for top in PROBE_CASE_DIRS:
        base = case / top
        if not base.is_dir():
            raise HarnessError(f"{case} has no {top}/ directory")
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            files[path.relative_to(case).as_posix()] = _sha256(path)
    control = case / "system" / "controlDict"
    if not control.is_file():
        raise HarnessError(f"{case} has no system/controlDict")
    end_time, without_end = _control_entry(control.read_text(encoding="utf-8"), "endTime")
    write_interval, _ = _control_entry(without_end, "writeInterval")
    files["system/controlDict"] = hashlib.sha256(without_end.encode("utf-8")).hexdigest()
    return {"files": files, "endTime": end_time, "writeInterval": write_interval}


def compare_probe_case(main: dict[str, Any], probe: dict[str, Any], main_end: int, probe_end: int) -> dict[str, Any]:
    """Prove the probe is the main case with only endTime changed, from two ``case_input_digests`` results."""
    a, b = main["files"], probe["files"]
    differing = sorted(name for name in set(a) & set(b) if a[name] != b[name])
    only_main, only_probe = sorted(set(a) - set(b)), sorted(set(b) - set(a))

    def number(value: str) -> float:
        try:
            return float(value)
        except ValueError:
            return math.nan

    end_times_ok = number(main["endTime"]) == main_end and number(probe["endTime"]) == probe_end
    write_ok = main["writeInterval"] == probe["writeInterval"]
    return {
        "compared": [f"{top}/" for top in PROBE_CASE_DIRS],
        "excluded": "the top-level endTime value of system/controlDict (compared as values below)",
        "files_compared": len(set(a) & set(b)), "differing_files": differing,
        "only_in_main": only_main, "only_in_probe": only_probe,
        "end_time": {"main": main["endTime"], "probe": probe["endTime"], "expected_main": main_end,
                     "expected_probe": probe_end, "as_expected": end_times_ok},
        "write_interval": {"main": main["writeInterval"], "probe": probe["writeInterval"], "equal": write_ok},
        "main_digests": a, "probe_digests": b,
        "identical_except_end_time": not differing and not only_main and not only_probe and end_times_ok and write_ok,
    }


def check_probe_is_written(end_time: int, write_interval: int = WRITE_INTERVAL) -> None:
    """endTime and the probe time must land on a write: OpenFOAM does not force a write at endTime."""
    probe = end_time - CONVERGENCE_WINDOW
    if end_time % write_interval or probe % write_interval:
        raise HarnessError(f"endTime {end_time} and endTime - {CONVERGENCE_WINDOW} = {probe} must both be multiples "
                           f"of writeInterval {write_interval}")


def _jsonable(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _latest_time_dir(case: Path) -> Path:
    found = []
    for entry in case.iterdir():
        try:
            value = float(entry.name)
        except ValueError:
            continue
        if entry.is_dir() and value > 0.0:
            found.append((value, entry))
    if not found:
        raise HarnessError(f"{case} has no written time directory")
    return max(found, key=lambda item: item[0])[1]


def _read_scalar_field(path: Path, cells: int) -> np.ndarray:
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field

    if not path.is_file():
        raise HarnessError(f"missing final-time field {path}")
    kind, value = parse_foam_field(path.read_text(encoding="utf-8"))["internalField"]
    arr = np.full(cells, float(value)) if kind == "uniform" else np.asarray(value, dtype=float)
    if arr.shape != (cells,):
        raise HarnessError(f"{path.name} has {arr.shape} values for {cells} cells")
    return arr


def _read_wall_shear_field(path: Path, patch: str, count: int) -> np.ndarray:
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field

    if not path.is_file():
        raise HarnessError(f"missing final-time field {path}")
    entry = parse_foam_field(path.read_text(encoding="utf-8"), vector=True)["boundaryField"].get(patch, {})
    if "value" not in entry:
        raise HarnessError(f"{path.name} has no values on patch {patch!r}")
    kind, value = entry["value"]
    return np.broadcast_to(value, (count, 3)).copy() if kind == "uniform" else np.asarray(value, dtype=float)


def load_mesh_arrays(polymesh: Path) -> tuple[MeshArrays, dict[str, Any]]:
    from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry, read_polymesh

    mesh = read_polymesh(polymesh)
    centres, areas = face_geometry(mesh["points"], mesh["faces"])
    cell_centres, volumes = cell_geometry(mesh, centres, areas)
    if not (np.isfinite(cell_centres).all() and np.isfinite(volumes).all() and (volumes > 0).all()):
        raise HarnessError("mesh has non-finite or non-positive cell geometry")
    arrays = MeshArrays(mesh["owner"], mesh["neighbour"], centres, areas, cell_centres, volumes, mesh["patches"])
    return arrays, {"points": mesh["points"], "cells": len(volumes), "total_volume_m3": float(volumes.sum())}


@dataclass
class FlowOutcome:
    detail: dict[str, Any]
    case: Path
    rows: list[Any]
    final_time: float
    p_kin: np.ndarray
    shear: np.ndarray


def _case_logs(case: Path, destination: Path) -> list[dict[str, str]]:
    destination.mkdir(parents=True, exist_ok=True)
    copied = []
    for log in sorted(case.glob("*.log")):
        shutil.copyfile(log, destination / log.name)
        copied.append({"name": log.name, "sha256": _sha256(log), "source": str(log)})
    return copied


def _case_files(directory: Path, names: tuple[str, ...], destination: Path) -> list[dict[str, str]]:
    destination.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in names:
        source = directory / name
        if not source.is_file():
            raise HarnessError(f"missing generated dictionary {source}")
        shutil.copyfile(source, destination / name)
        copied.append({"name": name, "sha256": _sha256(source), "source": str(source)})
    return copied


def _is_run_settled(detail: dict[str, Any]) -> bool:
    """Wait until solver state (including ``stopping``) and any configured archive step are terminal."""
    if detail.get("state") in ("queued", "running", "stopping"):
        return False
    arch_status = detail.get("archive_status")
    if arch_status in ("pending", "archiving", "cleaning"):
        return False
    return True


def _verified_case_dir(run_path: Path, staging_root: Path, label: str) -> Path:
    """Return local ``case/`` if populated, otherwise extract verified archive into a staging dir."""
    from app.modules.bluecad.cfd_pipe import archive as cfd_archive

    local_case = run_path / "case"
    if local_case.is_symlink():
        raise HarnessError(f"{label} case directory must not be a symlink")
    if local_case.is_dir() and any(local_case.iterdir()):
        return local_case
    if cfd_archive.has_verified_archive(run_path):
        staged = staging_root / f"verified_{label}_{run_path.name}"
        if staged.exists():
            return staged
        cfd_archive.extract_archived_case_to_staging(run_path, staged)
        return staged
    raise HarnessError(f"{label} case directory is missing and no verified archive exists")


def _main_wait_helper(poll, what: str, timeout_s: float) -> dict[str, Any]:
    deadline = time.time() + timeout_s + 600
    while True:
        detail = poll()
        if _is_run_settled(detail):
            return detail
        if time.time() > deadline:
            raise HarnessError(f"{what} timed out")
        time.sleep(5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     epilog="The bands, the section, the Reynolds number and the geometry are fixed by "
                                            "Spec 506 criterion 1 and are not options.")
    parser.add_argument("evidence")
    parser.add_argument("--registry", required=True, help="operator registry yaml with the OpenFOAM v2412 tools")
    parser.add_argument("--end-time", type=int, default=4000,
                        help="endTime in iterations for every main run (the probe run uses endTime - 100)")
    parser.add_argument("--base-cells", type=int, default=19,
                        help="background cells across the padded box in y and z on the coarse mesh (odd; the "
                             "medium and fine meshes use the odd counts nearest to base * ratio and base * ratio^2)")
    parser.add_argument("--ratio", type=float, default=1.5, help="target refinement ratio between meshes")
    parser.add_argument("--nu", type=float, default=1.004e-6, help="kinematic viscosity in m2/s (user-sourced setting)")
    parser.add_argument("--max-local-cells", type=int, default=2_000_000,
                        help="snappyHexMesh maxLocalCells (user-sourced; keeps the default 100000 from truncating refinement)")
    parser.add_argument("--processors", type=int, help="MPI ranks for the solver (user-sourced when supplied)")
    parser.add_argument("--wall-seconds", type=float, help="solver wall limit in seconds (user-sourced when supplied)")
    parser.add_argument("--memory-mb", type=int,
                        help="solver memory limit in MiB (user-sourced when supplied, never altered; without it the "
                             "product default is used, lowered to the host ceiling the backend reports when the "
                             "default exceeds it)")
    parser.add_argument("--disk-mb", type=int, help="solver disk limit in MiB (user-sourced when supplied)")
    parser.add_argument("--timeout-s", type=float, default=4 * 3600, help="wait per mesh or solver run")
    args = parser.parse_args()
    if args.end_time <= 2 * CONVERGENCE_WINDOW:
        parser.error(f"end-time must exceed {2 * CONVERGENCE_WINDOW} iterations")
    if not args.ratio > 1.0:
        parser.error("ratio must be above 1")
    try:
        series = refinement_series(args.base_cells, args.ratio)
    except HarnessError as exc:
        parser.error(str(exc))
    if padding_cells(series[0]) < MIN_PADDING_CELLS:
        parser.error(f"base-cells {args.base_cells} leaves {padding_cells(series[0]):.2f} coarse cells of padding "
                     f"around the pipe; at least {MIN_PADDING_CELLS} are needed")

    try:
        check_probe_is_written(args.end_time)
    except HarnessError as exc:
        parser.error(str(exc))

    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    registry = evidence / "operator_registry.yaml"
    shutil.copyfile(args.registry, registry)
    data_root = Path(tempfile.mkdtemp(prefix="jarvisos-506-pipe-"))
    (data_root / "host").mkdir(mode=0o700)
    os.environ.update({
        "JARVISOS_DATA_ROOT": str(data_root), "JARVISOS_BLUECAD_TOOL_REGISTRY": str(registry),
        "XDG_STATE_HOME": str(data_root / "host"), "LOCALAPPDATA": str(data_root / "host"),
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    })
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "backend"))

    from app.core.database import initialize_database, open_sqlite_connection
    from app.core.paths import build_paths
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import SETTING_FIELDS as FLOW_FIELDS
    from app.modules.bluecad.cfd_pipe.residuals import ResidualStream, required_fields
    from app.modules.workspaces.design_components import (
        ComponentCreate,
        GeometryAttachment,
        attach_component_geometry,
        create_design_component,
        list_design_components,
    )
    from app.modules.workspaces.design_generic_cfd import (
        GenericCfdSetupSet,
        get_component_generic_cfd_run,
        get_component_generic_cfd_schema,
        set_component_generic_cfd_setup,
        start_component_generic_cfd_run,
    )
    from app.modules.workspaces.design_mesh import (
        MeshSetupSet,
        component_mesh_faces,
        get_component_mesh_run,
        set_component_mesh_setup,
        start_component_mesh_run,
    )
    from app.modules.workspaces.design_versions import list_design_versions
    from app.modules.workspaces.models import WorkspaceCreate
    from app.modules.workspaces.routes import create_workspace_endpoint

    def generic_schema_default_memory_mb() -> int:
        return int(FLOW_FIELDS["memory_mb"].default)

    initialize_database()
    diameter = DIAMETER_MM / 1000.0
    q_nominal = flow_rate_for_reynolds(REYNOLDS, args.nu, diameter)
    summary: dict[str, Any] = {
        "spec": "506", "criterion": 1,
        "case": "empty pipe, laminar Re 100, Hagen-Poiseuille, no internal body",
        "head": subprocess.run(["git", "rev-parse", "HEAD"], check=False, cwd=root, capture_output=True,
                               text=True).stdout.strip(),
        "worktree_dirty": bool(subprocess.run(["git", "status", "--porcelain"], check=False, cwd=root,
                                              capture_output=True, text=True).stdout.strip()),
        "data_root": "fresh temporary JARVISOS_DATA_ROOT",
        "geometry": geometry_spec(),
        "nominal": {"diameter_m": diameter, "length_m": diameter * LENGTH_DIAMETERS, "reynolds": REYNOLDS,
                    "nu_m2_s": args.nu, "flow_rate_m3_s": q_nominal,
                    "mean_velocity_m_s": 4.0 * q_nominal / (math.pi * diameter**2)},
        "bands": {"dp": DP_BAND, "tau": TAU_BAND, "gci_cap": GCI_CAP, "safety_factor": SAFETY_FACTOR,
                  "order_bounds": list(ORDER_BOUNDS), "convergence_window_iterations": CONVERGENCE_WINDOW,
                  "convergence_dp_change": CONVERGENCE_DP_CHANGE,
                  "refinement_ratio_window": list(REFINEMENT_RATIO_WINDOW),
                  "section_diameters_after_inlet": SECTION_START_DIAMETERS,
                  "section_diameters_before_outlet": SECTION_END_DIAMETERS},
        "notes": [
            "tau_w band and GCI cap are both 3 % ('with 3 % in place of 2 %'): max(3 %, 2 GCI_fine), GCI_fine <= 3 %.",
            "The product writes only its last time directory and has no residual stop; the 100-iteration dp change "
            "is measured with a second run of the same case at endTime - 100.",
            f"writeInterval is set to {WRITE_INTERVAL} (user-sourced) for the main and probe runs: with stopAt endTime "
            "OpenFOAM does not force a write at endTime, and the product default 1000 would leave no time "
            "directory at endTime - 100. It is an output control and does not change the solution.",
            "The dp-change check compares the two end points endTime - 100 and endTime, not every iteration in the "
            "window.",
            "The probe is proved to be the same case by file digests of 0/, constant/ and system/ (controlDict "
            "without its endTime entry, writeInterval compared) and by both runs reaching the residual target; the "
            "first real run's residual-reproduction test was removed because converged residuals are round-off "
            "noise of the parallel solve.",
            "Mesh series: surfaceLevel (0 0), featureLevel 0 and padding_fraction 0.005 (user-sourced, the same on "
            "every mesh) give one uniform background hex size in the fluid; only the background blocks change, with "
            "odd counts across the box. The actual ratios from h = (V/N)^(1/3) must lie in "
            f"{list(REFINEMENT_RATIO_WINDOW)} or no GCI is computed (declared after the first real run, whose product "
            "default surfaceLevel (2 2) gave r21 1.35 and r32 1.28, and before the rerun).",
            "memory_mb: a value from --memory-mb is sent unchanged. Otherwise the product default (6 GiB) is used "
            "unless the backend-reported host memory ceiling is lower, in which case the ceiling is sent "
            "(user-sourced); the value sent is recorded in each run setup step.",
            "The section is bounded by the complete cross-section planes of the mesh nearest to 10 D after the "
            "inlet and 2 D before the outlet; the actual section length is reported and used in the references.",
        ],
        "steps": [], "meshes": [],
    }

    def write_summary() -> None:
        (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True, default=_jsonable))

    def record(name: str, **data: Any) -> None:
        summary["steps"].append({"name": name, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **data})
        write_summary()

    def wait(poll, what: str) -> dict[str, Any]:
        return _main_wait_helper(poll, what, args.timeout_s)

    try:
        ws = create_workspace_endpoint(WorkspaceCreate(
            name="Spec 506 Pipe", slug=f"pipe-{uuid.uuid4().hex[:8]}")).model_dump()
        version_id = list_design_versions(ws["id"]).model_dump()["active_version_id"]
        with open_sqlite_connection() as connection:
            data_ws = connection.execute("SELECT data_workspace_id FROM design_project_versions WHERE id = ?",
                                         (version_id,)).fetchone()[0]
        component = create_design_component(ws["id"], version_id, ComponentCreate(
            name="Empty pipe", parent_id=None, expected_active_version_id=version_id)).model_dump()
        candidate_id = build_candidate(data_ws, summary["geometry"], summary["case"])
        component = attach_component_geometry(ws["id"], version_id, component["id"], GeometryAttachment(
            candidate_id=candidate_id, expected_revision=component["revision"],
            expected_active_version_id=version_id)).model_dump()
        record("cad_candidate", candidate_id=candidate_id)

        faces = component_mesh_faces(ws["id"], version_id, component["id"])
        if len(faces["solids"]) != 1:
            raise HarnessError(f"expected one solid, found {len(faces['solids'])}")
        pipe = faces["solids"][0]
        caps = sorted((f for f in pipe["faces"] if "PLANE" in str(f["type"]).upper()), key=lambda f: f["center"][0])
        if len(caps) != 2 or caps[0]["center"][0] == caps[1]["center"][0]:
            raise HarnessError("expected two planar end caps along x")
        inlet_face, outlet_face = caps
        wall_faces = sorted(f["id"] for f in pipe["faces"] if f is not inlet_face and f is not outlet_face)
        if not wall_faces:
            raise HarnessError("pipe has no wall face")
        mapping = {
            "candidate_digest": faces["candidate_digest"], "enclosure_id": pipe["part_id"],
            "solid_id": None, "solid_wall": None,
            "inlet": {"name": "inlet", "faces": [inlet_face["id"]]},
            "outlet": {"name": "outlet", "faces": [outlet_face["id"]]},
            "enclosure_wall": {"name": "walls", "faces": wall_faces},
        }

        def refresh_component() -> dict[str, Any]:
            return next(item.model_dump() for item in list_design_components(ws["id"], version_id)
                        if item.id == component["id"])

        def run_dir(run_id: str) -> Path:
            return build_paths().workspaces_dir / data_ws / "design_cfd_runs" / component["id"] / run_id

        def flow_run(mesh_id: str, end_time: int, label: str) -> FlowOutcome:
            values: dict[str, Any] = {
                "simulationType": "laminar", "inlet_spec": "volumetric_flow_rate",
                "volumetric_flow_rate_m3_s": q_nominal, "nu": args.nu, "endTime": end_time,
                "writeInterval": WRITE_INTERVAL,
            }
            if args.memory_mb is None:
                ceiling = (get_component_generic_cfd_schema(ws["id"], version_id, component["id"])
                           .get("host_ceilings") or {}).get("memory_mb")
                default = int(generic_schema_default_memory_mb())
                if isinstance(ceiling, int) and ceiling < default:
                    values["memory_mb"] = ceiling
                    summary["memory_mb_clamped_to_host_ceiling"] = {"default": default, "ceiling": ceiling}
            for key, option in (("processors", args.processors), ("wall_seconds", args.wall_seconds),
                                ("memory_mb", args.memory_mb), ("disk_mb", args.disk_mb)):
                if option is not None:
                    values[key] = option
            current = refresh_component()
            saved = set_component_generic_cfd_setup(ws["id"], version_id, component["id"], GenericCfdSetupSet.model_validate({
                "mesh_run_id": mesh_id, "settings": {"values": values, "sources": {k: "user" for k in values}},
                "expected_revision": current["revision"], "expected_active_version_id": version_id}))
            record(f"{label}_setup", values=values, settings=saved.get("settings"))
            run = start_component_generic_cfd_run(ws["id"], version_id, component["id"])
            detail = wait(lambda: get_component_generic_cfd_run(ws["id"], version_id, component["id"], run["run_id"]),
                          f"{label} solver run")
            (evidence / f"{label}_run_detail.json").write_text(json.dumps(detail, indent=2, sort_keys=True,
                                                                          default=_jsonable))
            record(f"{label}_run", run_id=run["run_id"], state=detail["state"], message=detail.get("message"))
            if detail["state"] != "finished":
                raise HarnessError(f"{label} solver run {detail['state']}: {detail.get('message')}")
            case = _verified_case_dir(run_dir(run["run_id"]), evidence / "archive_reads", label)
            log = case / "simpleFoam.log"
            if not log.is_file():
                raise HarnessError(f"missing solver log {log}")
            stream = ResidualStream()
            rows = stream.feed(log.read_text(encoding="utf-8", errors="replace"))
            rows.extend(stream.close())
            if not rows:
                raise HarnessError(f"{label} solver log has no iterations")
            return FlowOutcome(detail, case, rows, 0.0, np.empty(0), np.empty((0, 3)))

        def read_fields(outcome: FlowOutcome, cells: int, wall: str, wall_count: int) -> None:
            final = _latest_time_dir(outcome.case)
            outcome.final_time = float(final.name)
            outcome.p_kin = _read_scalar_field(final / "p", cells)
            outcome.shear = _read_wall_shear_field(final / "wallShearStress", wall, wall_count)

        summary["mesh_series"] = {"cells_across_background": dict(zip(MESH_LABELS, series, strict=True)),
                                  "surfaceLevel": list(MESH_SURFACE_LEVEL), "featureLevel": MESH_FEATURE_LEVEL,
                                  "padding_fraction": MESH_PADDING_FRACTION,
                                  "padding_coarse_cells": padding_cells(series[0])}
        for index, label in enumerate(MESH_LABELS):
            cells_across = series[index]
            blocks = background_blocks(cells_across, MESH_PADDING_FRACTION)
            entry: dict[str, Any] = {"label": label, "blocks": blocks, "cells_across_background": cells_across}
            summary["meshes"].append(entry)

            mesh_values = {"padding_fraction": MESH_PADDING_FRACTION, "blocks": blocks,
                           "surfaceLevel": list(MESH_SURFACE_LEVEL), "featureLevel": MESH_FEATURE_LEVEL,
                           "maxLocalCells": args.max_local_cells}
            current = refresh_component()
            setup = set_component_mesh_setup(ws["id"], version_id, component["id"], MeshSetupSet.model_validate({
                "mapping": mapping, "settings": {"values": mesh_values, "sources": {k: "user" for k in mesh_values}},
                "expected_revision": current["revision"], "expected_active_version_id": version_id}))
            entry["mesh_settings"] = {"values": mesh_values, "sources": {k: "user" for k in mesh_values}}
            record(f"{label}_mesh_setup", setup_digest=setup.get("setup_digest"), clearance_m=setup.get("clearance_m"))
            mesh_run = start_component_mesh_run(ws["id"], version_id, component["id"])
            mesh_id = mesh_run["run_id"]
            mesh = wait(lambda mesh_id=mesh_id: get_component_mesh_run(ws["id"], version_id, component["id"], mesh_id),
                        f"{label} mesh run")
            record(f"{label}_mesh_run", run_id=mesh_id, state=mesh["state"], mesh=mesh.get("mesh"),
                   message=mesh.get("message"))
            mesh_info = mesh.get("mesh") or {}
            if mesh["state"] != "finished" or mesh_info.get("status") != "meshed":
                raise HarnessError(f"{label} mesh not finished/meshed: {mesh['state']} {mesh.get('message')}")
            mesh_case = _verified_case_dir(run_dir(mesh_id), evidence / "archive_reads", f"{label}_mesh")
            entry["mesh_run_id"], entry["mesh"] = mesh_id, mesh_info
            entry["mesh_logs"] = _case_logs(mesh_case, evidence / label / "mesh")
            entry["mesh_dictionaries"] = _case_files(mesh_case / "system", ("blockMeshDict", "snappyHexMeshDict"),
                                                     evidence / label / "mesh")

            # Measure A and P from the checked mesh and record them before any solver field is read.
            polymesh = mesh_case / "2" / "polyMesh"
            for name, digest in (mesh_info.get("polymesh_sha256") or {}).items():
                if _sha256(polymesh / name) != digest:
                    raise HarnessError(f"{label} polyMesh/{name} differs from the checked mesh run")
            arrays, extra = load_mesh_arrays(polymesh)
            if extra["cells"] != mesh_info.get("cells"):
                raise HarnessError(f"{label} polyMesh has {extra['cells']} cells, the mesh run reports {mesh_info.get('cells')}")
            section = measure_section(arrays, 0, "inlet", "outlet", "walls", diameter)
            measured = {key: value for key, value in section.items()
                        if not isinstance(value, np.ndarray) and key != "section_planes"}
            measured.update(cells=extra["cells"], total_volume_m3=extra["total_volume_m3"],
                            h_m=mesh_size(extra["total_volume_m3"], extra["cells"]),
                            nominal_diameter_m=diameter,
                            measured_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            entry["mesh_measurements"] = measured
            (evidence / label / "mesh_measurements.json").write_text(
                json.dumps(measured, indent=2, sort_keys=True, default=_jsonable))
            record(f"{label}_mesh_measured", cells=extra["cells"], area_m2=section["area_m2"],
                   perimeter_m=section["perimeter_m"], effective_diameter_m=section["effective_diameter_m"],
                   hydraulic_diameter_m=section["hydraulic_diameter_m"], h_m=measured["h_m"])
            if index:  # refuse a non-systematic series before spending solver time on it
                coarser = summary["meshes"][index - 1]["mesh_measurements"]["h_m"]
                check_refinement_ratio(f"h_{MESH_LABELS[index - 1]} / h_{label}", coarser / measured["h_m"])

            # Solver runs: only now are fields read.
            main_run = flow_run(mesh_id, args.end_time, f"{label}_main")
            read_fields(main_run, extra["cells"], "walls", arrays.patches["walls"][1])
            if not main_run.final_time == args.end_time:
                raise HarnessError(f"{label} final time {main_run.final_time} is not endTime {args.end_time}")
            probe_run = flow_run(mesh_id, args.end_time - CONVERGENCE_WINDOW, f"{label}_probe")
            read_fields(probe_run, extra["cells"], "walls", arrays.patches["walls"][1])
            if not probe_run.final_time == args.end_time - CONVERGENCE_WINDOW:
                raise HarnessError(f"{label} probe final time {probe_run.final_time} is not endTime - "
                                   f"{CONVERGENCE_WINDOW}")

            values = main_run.detail["settings"]["values"]
            rho, nu = float(values["rho_ref"]), float(values["nu"])
            mu, q = rho * nu, float(values["volumetric_flow_rate_m3_s"])
            dp_kin = plane_pressure(arrays, section["plane_faces_a"], main_run.p_kin) \
                - plane_pressure(arrays, section["plane_faces_b"], main_run.p_kin)
            dp_probe_kin = plane_pressure(arrays, section["plane_faces_a"], probe_run.p_kin) \
                - plane_pressure(arrays, section["plane_faces_b"], probe_run.p_kin)
            dp, dp_probe = rho * dp_kin, rho * dp_probe_kin
            tau = rho * mean_wall_shear(arrays, "walls", main_run.shear, section["wall_faces_in_section"])
            ls, area, perimeter, d_eff = (section["section_length_m"], section["area_m2"], section["perimeter_m"],
                                          section["effective_diameter_m"])
            dp_ref = reference_pressure_drop(mu, ls, q, d_eff)
            tau_ref = reference_wall_shear(dp_ref, area, perimeter, ls)

            required = required_fields((), solver_mode="simpleFoam")
            target = float(values["residual_target"])
            probe_target = float(probe_run.detail["settings"]["values"]["residual_target"])
            reached = first_converged_iteration(main_run.rows, required, target)
            probe_reached = first_converged_iteration(probe_run.rows, required, probe_target)
            probe_case = compare_probe_case(case_input_digests(main_run.case), case_input_digests(probe_run.case),
                                            args.end_time, args.end_time - CONVERGENCE_WINDOW)
            same_case = probe_case["identical_except_end_time"] and probe_target == target
            dp_change = abs(dp - dp_probe) / abs(dp) if dp else math.inf
            detail = main_run.detail
            entry.update({
                "cells": extra["cells"], "h_m": measured["h_m"],
                "settings": detail["settings"],
                "settings_changed_from_default": {k: {"value": v, "source": detail["settings"]["sources"][k]}
                                                  for k, v in detail["settings"]["values"].items()
                                                  if detail["settings"]["sources"][k] != "default"},
                "tool_versions": detail.get("tool_versions"), "tool_runs": detail.get("tool_runs"),
                "observable_errors": detail.get("observable_errors") or [], "reasons": detail.get("reasons") or [],
                "full_length_pressure_drop_pa_not_compared": (detail.get("observables") or {}).get("pressure_drop_pa"),
                "flow_logs": _case_logs(main_run.case, evidence / label / "main")
                + _case_logs(probe_run.case, evidence / label / "probe"),
                "final_time": main_run.final_time, "probe_final_time": probe_run.final_time,
                "reference": {"mu_pa_s": mu, "rho_kg_m3": rho, "nu_m2_s": nu, "q_m3_s": q,
                              "nominal_diameter_m": diameter, "effective_diameter_m": d_eff,
                              "hydraulic_diameter_m": section["hydraulic_diameter_m"], "area_m2": area,
                              "perimeter_m": perimeter, "section_length_m": ls,
                              "reynolds_effective": 4.0 * q / (math.pi * nu * d_eff),
                              "dp_ref_pa": dp_ref, "tau_w_ref_pa": tau_ref},
                "observed": {"dp_pa": dp, "tau_w_pa": tau, "dp_kinematic": dp_kin,
                             "pressure_profile": pressure_profile(arrays, section, main_run.p_kin),
                             "force_balance_tau_P_Ls_over_dp_A": tau * perimeter * ls / (dp * area)},
                "ratios": {"dp_over_ref": dp / dp_ref, "tau_over_ref": tau / tau_ref},
                "discrepancy": {"dp": abs(dp - dp_ref) / dp_ref, "tau": abs(tau - tau_ref) / tau_ref},
                "convergence": {
                    "residual_target": target, "residual_converged_flag": bool(detail.get("residual_converged")),
                    "first_iteration_target_reached": reached, "end_time": args.end_time,
                    "dp_pa_at_probe": dp_probe, "probe_end_time": args.end_time - CONVERGENCE_WINDOW,
                    "dp_change_last_window": dp_change, "dp_change_limit": CONVERGENCE_DP_CHANGE,
                    "probe_residual_target": probe_target,
                    "probe_residual_converged_flag": bool(probe_run.detail.get("residual_converged")),
                    "probe_first_iteration_target_reached": probe_reached,
                    "probe_case": probe_case,
                    "checks": {
                        "residual_target_reached_before_end": bool(detail.get("residual_converged"))
                        and reached is not None and reached <= args.end_time,
                        "probe_residual_target_reached_before_end": bool(probe_run.detail.get("residual_converged"))
                        and probe_reached is not None and probe_reached <= args.end_time - CONVERGENCE_WINDOW,
                        "probe_is_main_case_except_end_time": same_case,
                        "dp_change_below_limit": same_case and dp_change < CONVERGENCE_DP_CHANGE,
                    },
                },
            })
            entry["convergence"]["passed"] = all(entry["convergence"]["checks"].values())
            record(f"{label}_measured", dp_pa=dp, dp_ref_pa=dp_ref, tau_w_pa=tau, tau_w_ref_pa=tau_ref,
                   convergence=entry["convergence"])

        # Roache GCI on the normalised ratios, fine -> medium -> coarse.
        fine, medium, coarse = summary["meshes"][2], summary["meshes"][1], summary["meshes"][0]
        order = [fine, medium, coarse]
        h = [e["h_m"] for e in order]
        summary["refinement"] = {"h_m": {e["label"]: e["h_m"] for e in order}, "r21": h[1] / h[0], "r32": h[2] / h[1],
                                 "ratio_window": list(REFINEMENT_RATIO_WINDOW),
                                 "section_plane_covered_area_fraction": {
                                     e["label"]: {"plane_a": e["mesh_measurements"]["plane_a_covered_area_fraction"],
                                                  "plane_b": e["mesh_measurements"]["plane_b_covered_area_fraction"],
                                                  "all_planes": e["mesh_measurements"]["section_plane_covered_area_fraction"]}
                                     for e in order},
                                 "target": args.ratio, "cells": {e["label"]: e["cells"] for e in order}}
        write_summary()
        check_refinement_ratios(h)
        verdicts: dict[str, Any] = {}
        for name, key, band in (("dp", "dp_over_ref", DP_BAND), ("tau", "tau_over_ref", TAU_BAND)):
            gci = grid_convergence([e["ratios"][key] for e in order], h)
            verdicts[name] = {"gci": gci, **judge_quantity(gci, fine["ratios"][key], band, GCI_CAP[name])}
        summary["acceptance"] = {
            "quantities": verdicts,
            "convergence": {e["label"]: e["convergence"]["passed"] for e in order},
        }
        summary["acceptance"]["bands_met"] = (all(v["passed"] for v in verdicts.values())
                                              and all(summary["acceptance"]["convergence"].values()))
        record("acceptance", bands_met=summary["acceptance"]["bands_met"])
        return 0 if summary["acceptance"]["bands_met"] else 1
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        record("error")
        print(summary["error"], file=sys.stderr)
        return 2
    finally:
        summary["data_root_preserved"] = True
        summary["data_root_kept"] = "<temporary JARVISOS_DATA_ROOT preserved for recovery>"
        write_summary()


if __name__ == "__main__":
    raise SystemExit(main())
