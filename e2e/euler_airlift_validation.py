"""Spec 502 Case 2: checked two-part CAD airlift on real OpenFOAM v2412.

Uses the Deen validation driver's fresh data root, service chain and evidence layout.
The acceptance bands below are declared before any measurements are read.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from euler_deen_validation import main, verified_run_case_dir
from fastapi import HTTPException

COLUMN_MM = (200.0, 50.0, 600.0)
BAFFLE_X_MM = 20.0
BAFFLE_BOTTOM_MM = 80.0
BAFFLE_HEIGHT_MM = 400.0
LIQUID_HEIGHT_M = 0.52
RISER_SUPERFICIAL_GAS_M_S = 0.01
INLET_ALPHA = 0.5
MAX_LIQUID_DRIFT = 0.03
ALPHA_BOUNDS = (-0.001, 1.001)
REGION_Z_M = (0.15, 0.40)


class AirliftCase:
    name = "Spec 478 two-part CAD airlift"
    blocks = "20 8 48"

    @staticmethod
    def geometry(blocks: list[int], height_mm: float = BAFFLE_HEIGHT_MM) -> dict:
        gap_mm = COLUMN_MM[1] / blocks[1]
        return {
            "spec_version": "bluecad_geometry_spec_v0_1", "name": "two_part_airlift",
            "parts": [
                {"part_id": "column", "kind": "draft_body", "label": "column",
                 "params": {"shape": "box", "size_x": COLUMN_MM[0], "size_y": COLUMN_MM[1],
                            "size_z": COLUMN_MM[2]},
                 "frame": {"origin": [0.0, 0.0, COLUMN_MM[2] / 2], "direction": [1.0, 0.0, 0.0]}},
                {"part_id": "baffle", "kind": "draft_body", "label": "baffle",
                 "params": {"shape": "box", "size_x": BAFFLE_X_MM,
                            "size_y": COLUMN_MM[1] - 2 * gap_mm, "size_z": height_mm},
                 "frame": {"origin": [0.0, 0.0, BAFFLE_BOTTOM_MM + height_mm / 2],
                           "direction": [1.0, 0.0, 0.0]}},
            ], "connections": [],
        }

    @staticmethod
    def mapping(faces: dict) -> dict:
        by_part = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
        top = max(by_part["column"], key=lambda f: f["center"][2])
        inlet = max(by_part["baffle"], key=lambda f: f["center"][0])
        return {
            "candidate_digest": faces["candidate_digest"], "enclosure_id": "column", "solid_id": "baffle",
            "inlet": {"name": "inlet", "faces": [inlet["id"]]},
            "outlet": {"name": "outlet", "faces": [top["id"]]},
            "enclosure_wall": {"name": "walls", "faces": sorted(f["id"] for f in by_part["column"] if f is not top)},
            "solid_wall": {"name": "sparger_wall", "faces": sorted(f["id"] for f in by_part["baffle"] if f is not inlet)},
        }

    @staticmethod
    def inlet_velocity(blocks: list[int]) -> float:
        inlet_area = (COLUMN_MM[1] - 2 * COLUMN_MM[1] / blocks[1]) * BAFFLE_HEIGHT_MM / 1e6
        riser_area = (COLUMN_MM[0] / 2 - BAFFLE_X_MM / 2) * COLUMN_MM[1] / 1e6
        return RISER_SUPERFICIAL_GAS_M_S * riser_area / (INLET_ALPHA * inlet_area)

    def notes(self, blocks: list[int]) -> list[str]:
        inlet_area = (COLUMN_MM[1] - 2 * COLUMN_MM[1] / blocks[1]) * BAFFLE_HEIGHT_MM / 1e6
        riser_area = (COLUMN_MM[0] / 2 - BAFFLE_X_MM / 2) * COLUMN_MM[1] / 1e6
        return [
            "Baffle is fully internal; each y gap is one background cell. Whole baffle +x face is the gas inlet.",
            (f"U_g,in = U_g,superficial × A_riser / (alpha_in × A_inlet) = "
             f"{RISER_SUPERFICIAL_GAS_M_S} × {riser_area:.8g} / ({INLET_ALPHA} × {inlet_area:.8g}) "
             f"= {self.inlet_velocity(blocks):.8g} m/s; A_riser spans x 0.01..0.10 m and full y."),
        ]

    def settings(self, args, blocks: list[int]) -> dict:
        window = args.end_time - args.averaging_start
        return {
            "inlet_gas_velocity_m_s": round(self.inlet_velocity(blocks), 8),
            "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / 0.60, 6),
            # Keep enough samples inside the window even when adaptive steps straddle both ends.
            "write_interval_s": min(1.0, window / 16.0),
        }

    @staticmethod
    def _circulation(case_dir: Path, start: float, end: float, interval: float) -> dict:
        from app.modules.bluecad.cfd_pipe.euler_euler_execution import _window_mean
        from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
        from app.modules.bluecad.cfd_pipe.mesh_reading import (
            cell_geometry,
            face_geometry,
            read_polymesh,
        )

        mesh = read_polymesh(case_dir / "constant" / "polyMesh")
        face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
        centres, volumes = cell_geometry(mesh, face_centres, face_areas)
        region = (centres[:, 2] >= REGION_Z_M[0]) & (centres[:, 2] <= REGION_Z_M[1])
        masks = {"riser": region & (centres[:, 0] > 0.01),
                 "downcomer": region & (centres[:, 0] < -0.01)}
        if any(not mask.any() for mask in masks.values()):
            raise ValueError("circulation region contains no cells on one side of the baffle")
        samples = []
        for directory in case_dir.iterdir():
            try:
                t = float(directory.name)
            except ValueError:
                continue
            if not directory.is_dir() or not math.isfinite(t) or not start <= t <= end:
                continue
            field_path = directory / "U.water"
            if not field_path.is_file():
                continue
            kind, data = parse_foam_field(field_path.read_text(), vector=True)["internalField"]
            water = np.asarray(data, dtype=float)
            if kind == "uniform":
                water = np.broadcast_to(water, (len(volumes), 3))
            if water.shape != (len(volumes), 3) or not np.isfinite(water).all():
                raise ValueError(f"invalid U.water field at {t}")
            samples.append((t, water[:, 2]))
        samples.sort(key=lambda item: item[0])
        mean = _window_mean(samples, start, end, interval)
        if mean is None:
            raise ValueError("U.water fields lack averaging-window coverage")
        return {name: {"mean_vertical_m_s": float(np.average(mean[mask], weights=volumes[mask])),
                       "cells": int(mask.sum()), "volume_m3": float(volumes[mask].sum())}
                for name, mask in masks.items()}

    def assess(self, *, args, data_root, data_ws, project_id, version_id, component, mesh, mesh_id,
               run_id, detail, obs, alpha_min, log_alpha_max, log_time, log_complete,
               end_tol, build_candidate, record) -> dict:
        from app.modules.bluecad.cfd_pipe.case_runs import _run_dir
        from app.modules.workspaces.design_components import (
            GeometryAttachment,
            attach_component_geometry,
            list_design_components,
        )
        from app.modules.workspaces.design_generic_cfd import (
            get_component_generic_cfd_run,
            get_component_generic_cfd_setup,
            start_component_generic_cfd_run,
        )
        from app.modules.workspaces.design_mesh import (
            get_component_mesh_run,
            get_component_mesh_setup,
        )

        del data_root
        case_dir = verified_run_case_dir(_run_dir(data_ws, component["id"], run_id),
                                         Path(args.evidence) / "archive_reads", "airlift")
        circulation = None
        circulation_error = None
        try:
            circulation = self._circulation(case_dir, args.averaging_start, args.end_time,
                                            float(detail["settings"]["values"]["write_interval_s"])
                                            + float(detail["settings"]["values"]["max_delta_t_s"]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            circulation_error = f"{type(exc).__name__}: {exc}"
        record("circulation", values=circulation, error=circulation_error)

        changed_id = build_candidate(data_ws, self.geometry([int(v) for v in args.blocks.split()], 360.0),
                                     "Spec 502 changed-height baffle")
        current = next(item for item in list_design_components(project_id, version_id)
                       if item.id == component["id"])
        attached = attach_component_geometry(project_id, version_id, component["id"], GeometryAttachment(
            candidate_id=changed_id, expected_revision=current.revision,
            expected_active_version_id=version_id)).model_dump()
        mesh_after = get_component_mesh_run(project_id, version_id, component["id"], mesh_id)
        mesh_setup_after = get_component_mesh_setup(project_id, version_id, component["id"])
        cfd_after = get_component_generic_cfd_setup(project_id, version_id, component["id"])
        run_after = get_component_generic_cfd_run(project_id, version_id, component["id"], run_id)
        refused = False
        refusal = None
        try:
            start_component_generic_cfd_run(project_id, version_id, component["id"])
        except HTTPException as exc:
            refused = exc.status_code == 409
            refusal = exc.detail
        stale = {
            "changed_candidate_id": changed_id, "attached_revision": attached["revision"],
            "mesh_run": {"stale": mesh_after["stale"], "reasons": mesh_after["stale_reasons"]},
            "mesh_setup": {"stale": mesh_setup_after["stale"], "reason": mesh_setup_after.get("stale_reason")},
            "euler_setup": {"stale": cfd_after["stale"], "reasons": cfd_after["stale_reasons"]},
            "euler_run": {"stale": run_after["stale"], "reasons": run_after["stale_reasons"]},
            "new_run_refused": refused, "refusal": refusal,
        }
        record("stale_mesh_invalidation", **stale)

        tool_runs = detail.get("tool_runs") or []
        mesh_tool_runs = (mesh.get("mesh") or {}).get("tool_runs") or []
        errors = detail.get("observable_errors") or []
        reasons = detail.get("reasons") or []
        final_time = obs.get("final_time_s")
        holdup = obs.get("dispersion_gas_holdup")
        drift = obs.get("liquid_volume_drift_rel")
        coverage = detail.get("coverage") or {}
        checks = {
            "completed": detail["state"] == "finished" and log_complete and final_time is not None
                         and final_time >= args.end_time - end_tol and log_time is not None
                         and log_time >= args.end_time - end_tol,
            "all_tools_exit_zero": bool(mesh_tool_runs) and bool(tool_runs)
                                   and all(item.get("returncode") == 0 for item in (*mesh_tool_runs, *tool_runs)),
            "no_observable_errors": not errors and not reasons,
            "alpha_bounds": alpha_min is not None and alpha_min >= ALPHA_BOUNDS[0]
                            and log_alpha_max is not None and log_alpha_max <= ALPHA_BOUNDS[1]
                            and obs.get("max_gas_holdup") is not None
                            and obs["max_gas_holdup"] <= ALPHA_BOUNDS[1],
            "liquid_volume_drift": drift is not None and math.isfinite(drift) and abs(drift) <= MAX_LIQUID_DRIFT,
            "positive_gas_holdup": holdup is not None and math.isfinite(holdup) and holdup > 0,
            "circulation": circulation is not None and circulation["riser"]["mean_vertical_m_s"] > 0
                           and circulation["downcomer"]["mean_vertical_m_s"] < 0,
            "stale_mesh_invalidation": mesh_after["stale"] and mesh_setup_after["stale"]
                                       and cfd_after["stale"] and run_after["stale"] and refused,
            "coverage_manifest": isinstance(coverage.get("entries"), list) and bool(coverage["entries"]),
        }
        return {"bands": {"alpha": ALPHA_BOUNDS, "max_liquid_drift": MAX_LIQUID_DRIFT,
                          "min_gas_holdup": 0, "riser_vertical_m_s": "> 0",
                          "downcomer_vertical_m_s": "< 0", "region_z_m": REGION_Z_M,
                          "end_time_tol_s": end_tol},
                "values": {"alpha_min": alpha_min, "alpha_max": log_alpha_max,
                           "final_time_s": final_time, "gas_holdup": holdup,
                           "liquid_drift": drift, "circulation": circulation,
                           "circulation_error": circulation_error, "staleness": stale,
                           "coverage_entries": len(coverage.get("entries") or [])},
                "checks": checks, "bands_met": all(checks.values())}


if __name__ == "__main__":
    raise SystemExit(main(AirliftCase()))
