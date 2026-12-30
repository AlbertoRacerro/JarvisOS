"""Spec 502 Case 3: Diaz et al. (2008) partially aerated flat bubble column on real OpenFOAM v2412.

Second independent public case for the Case 1 closure set, which it takes unchanged through the Deen driver.
Everything below was declared and committed before any run of this case.

Source: M.E. Diaz et al. (2008), Chem. Eng. J. 139:363-379 (original not read). Data as reused by arXiv 1906.01189
(test case A.1): column 0.2 m wide, 0.04 m deep, 1.8 m high, tap water to 0.45 m, sparger of eight centred 1 mm holes
at 6 mm pitch; at a superficial gas velocity of 0.0024 m/s: total gas holdup 0.0069, plume oscillation period 11.38 s,
bubble diameter 5.05 mm. The diameter is the published one and is never adjusted.

Bands. No measurement uncertainty for these two values was found, so neither band is an uncertainty: each is a
DECLARED ENGINEERING BAND, the measured value plus or minus the largest relative error of the three published
simulations of this case (arXiv 1906.01189, Table 5): holdup -11 %, -6 %, +8 % gives +-11 %; period -17 %, -22 %,
-21 % gives +-22 %. The period band is wide because published k-epsilon simulations under-predict the period.

Window. The period is the mean spacing of upward crossings of the horizontal liquid velocity through its mean, in a
fixed 20 x 40 x 20 mm box on the column axis 0.225 m above the inlet (hysteresis 0.25 rms; at least 5 periods and an
rms of at least 0.02 m/s, else there is no oscillation). The holdup is averaged from the first to the last of those
crossings, so over whole periods, after the start-up before --averaging-start (30 s; --end-time 150).

Holdup definition. The measurement is the total holdup of the dispersion. The model value is the mean gas fraction
between the inlet and 0.40 m above it: a fixed region below the free surface, because an average that includes the
surface cells counts their smearing as gas, and on cells of 8 to 10 mm that alone is comparable with the measured 0.0069.

Mesh pair, same geometry: coarse 25 x 5 x 75 cells (about 8.2 mm), fine 35 x 7 x 106 (about 5.8 mm), ratio 1.4. The
finer mesh is limited by the bubble diameter: Euler-Euler needs cells no smaller than the 5.05 mm bubble. The coarse
one is limited by the 40 mm depth: the mesher drops cells with every point on a boundary, so two cells are needed
between the sparger box and each wall. Declared agreement: holdup and period of the two meshes within 10 % of the fine
value, less than either band half-width.

Two earlier declarations failed at meshing in probes, before any registered run: with one cell between the box and a
wall the independent mesh reading refused the box wall area (25 to 35 % off). The check was kept and the geometry
changed; the bands and the window did not change. The only solver runs before registration were 1 s probes, too short
to give a holdup or a period.

    PYTHONPATH=backend backend/.venv/bin/python e2e/euler_diaz_validation.py <evidence-dir> \
        --registry <operator registry yaml> --end-time 150 --averaging-start 30 --processors 4 \
        --timeout-s 43200 --log-mb 256 --disk-mb 8192 [--blocks "35 7 106"]
    ... e2e/euler_diaz_validation.py --compare <coarse-evidence-dir> <fine-evidence-dir>
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
from euler_deen_validation import ALPHA_MIN_ROUNDOFF_TOL, main, temperature_telemetry_clean, verified_run_case_dir

COLUMN_WIDTH_MM, COLUMN_DEPTH_MM = 200.0, 40.0
LIQUID_ABOVE_INLET_M = 0.45
# Headspace: the measured level rise is about 3 mm; the 0.15 m left above the water keeps the open top well away.
COLUMN_HEIGHT_MM = 620.0
MESHES = {"coarse": "25 5 75", "fine": "35 7 106"}
PADDING_FRACTION = 0.001
# The background block is the column grown by this much on every side (snappy_settings.background_vertices).
PADDING_MM = PADDING_FRACTION * math.hypot(COLUMN_WIDTH_MM, COLUMN_DEPTH_MM, COLUMN_HEIGHT_MM)
# 4 x 2 holes at 6 mm pitch with half a pitch around them, as Fleck & Rzehak (2019) model such a perforated plate.
SPARGER_X_MM, SPARGER_Y_MM = 24.0, 12.0
# The inlet is the top face of a box floating above the floor (Spec 478 containment). The mesher drops cells that have
# every point on a boundary, so the gap below the box and beside it must hold at least two cells of the coarse mesh.
SPARGER_HEIGHT_MM, FLOOR_GAP_MM = 10.0, 20.0
INLET_Z_M = (FLOOR_GAP_MM + SPARGER_HEIGHT_MM) / 1000.0
SUPERFICIAL_GAS_M_S = 0.0024
BUBBLE_DIAMETER_M = 0.00505
INLET_ALPHA = 0.5
GAS_FLOW_M3_S = SUPERFICIAL_GAS_M_S * COLUMN_WIDTH_MM * COLUMN_DEPTH_MM / 1e6
INLET_GAS_VELOCITY_M_S = GAS_FLOW_M3_S / (INLET_ALPHA * SPARGER_X_MM * SPARGER_Y_MM / 1e6)

MEASURED_HOLDUP, MEASURED_PERIOD_S = 0.0069, 11.38
HOLDUP_REL, PERIOD_REL = 0.11, 0.22
HOLDUP_BAND = (MEASURED_HOLDUP * (1 - HOLDUP_REL), MEASURED_HOLDUP * (1 + HOLDUP_REL))
PERIOD_BAND_S = (MEASURED_PERIOD_S * (1 - PERIOD_REL), MEASURED_PERIOD_S * (1 + PERIOD_REL))
MESH_AGREEMENT_REL = 0.10
MAX_LIQUID_DRIFT = 0.03
GAS_FLOW_TOL = 0.05
ALPHA_MAX = 1.001
HOLDUP_REGION_M = (INLET_Z_M, INLET_Z_M + 0.40)
PROBE_Z_M, PROBE_HALF_M = INLET_Z_M + 0.225, 0.01
HYSTERESIS_RMS, MIN_PERIODS, MIN_RMS_M_S = 0.25, 5, 0.02


def plume_period(samples: list[tuple[float, float]]) -> dict | None:
    """Mean spacing of the upward mean-crossings of the probe velocity, or None without a clear oscillation."""
    if len(samples) < 3:
        return None
    times = np.array([t for t, _ in samples])
    signal = np.array([u for _, u in samples])
    signal = signal - signal.mean()
    rms = float(signal.std())
    if not rms >= MIN_RMS_M_S:
        return None
    crossings: list[float] = []
    armed = False
    for i, value in enumerate(signal):
        if value < -HYSTERESIS_RMS * rms:
            armed = True
        elif armed and value > HYSTERESIS_RMS * rms:
            j = int(np.flatnonzero(signal[:i] <= 0)[-1])
            fraction = -signal[j] / (signal[j + 1] - signal[j])
            crossings.append(float(times[j] + fraction * (times[j + 1] - times[j])))
            armed = False
    if len(crossings) <= MIN_PERIODS:
        return None
    spacing = np.diff(crossings)
    return {"period_s": float(spacing.mean()), "periods": len(spacing), "shortest_s": float(spacing.min()),
            "longest_s": float(spacing.max()), "start_s": crossings[0], "end_s": crossings[-1], "rms_m_s": rms}


def in_band(value: float | None, band: tuple[float, float]) -> bool:
    return value is not None and band[0] <= value <= band[1]


def compare_meshes(coarse: dict, fine: dict) -> dict:
    """Judge the declared mesh pair from the two runs' ``summary.json`` contents."""
    values = {name: (coarse["acceptance"]["values"][name], fine["acceptance"]["values"][name])
              for name in ("holdup", "plume_period_s")}
    relative = {name: None if None in pair or not pair[1] else abs(pair[0] - pair[1]) / pair[1]
                for name, pair in values.items()}
    checks = {
        "same_geometry_and_head": coarse["geometry"] == fine["geometry"] and coarse["head"] == fine["head"],
        "declared_meshes": [coarse["blocks"], fine["blocks"]] == [MESHES["coarse"], MESHES["fine"]],
        "fine_mesh_bands_met": bool(fine["acceptance"]["bands_met"]),
        **{f"{name}_mesh_agreement": value is not None and value <= MESH_AGREEMENT_REL
           for name, value in relative.items()},
    }
    return {"values_coarse_fine": values, "relative_difference": relative, "tolerance": MESH_AGREEMENT_REL,
            "checks": checks, "case_3_proven": all(checks.values())}


class DiazCase:
    name = "Diaz et al. (2008) partially aerated flat bubble column"
    classification = "case_3_near_floor_sparger"
    slug, workspace_name, component_name = "diaz", "Spec 502 Diaz", "Diaz column"
    blocks = MESHES["coarse"]
    # Unrefined, unpadded background hexahedra, so that the block counts are the cell sizes.
    mesh_values = {"surfaceLevel": [0, 0], "padding_fraction": PADDING_FRACTION}

    @staticmethod
    def geometry(blocks: list[int]) -> dict:
        del blocks  # the geometry is the same on both meshes
        return {
            "spec_version": "bluecad_geometry_spec_v0_1", "name": "diaz_2008_flat_bubble_column",
            "parts": [
                {"part_id": "column", "kind": "draft_body", "label": "column",
                 "params": {"shape": "box", "size_x": COLUMN_WIDTH_MM, "size_y": COLUMN_DEPTH_MM,
                            "size_z": COLUMN_HEIGHT_MM},
                 "frame": {"origin": [0.0, 0.0, COLUMN_HEIGHT_MM / 2], "direction": [1.0, 0.0, 0.0]}},
                {"part_id": "sparger", "kind": "draft_body", "label": "sparger",
                 "params": {"shape": "box", "size_x": SPARGER_X_MM, "size_y": SPARGER_Y_MM,
                            "size_z": SPARGER_HEIGHT_MM},
                 "frame": {"origin": [0.0, 0.0, FLOOR_GAP_MM + SPARGER_HEIGHT_MM / 2],
                           "direction": [1.0, 0.0, 0.0]}},
            ], "connections": [],
        }

    @staticmethod
    def mapping(faces: dict) -> dict:
        by_part = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
        top = max(by_part["column"], key=lambda f: f["center"][2])
        inlet = max(by_part["sparger"], key=lambda f: f["center"][2])
        return {
            "candidate_digest": faces["candidate_digest"], "enclosure_id": "column", "solid_id": "sparger",
            "inlet": {"name": "inlet", "faces": [inlet["id"]]},
            "outlet": {"name": "outlet", "faces": [top["id"]]},
            "enclosure_wall": {"name": "walls", "faces": sorted(f["id"] for f in by_part["column"] if f is not top)},
            "solid_wall": {"name": "sparger_wall",
                           "faces": sorted(f["id"] for f in by_part["sparger"] if f is not inlet)},
        }

    @staticmethod
    def notes(blocks: list[int]) -> list[str]:
        return [
            (f"Domain: {COLUMN_HEIGHT_MM:.0f} mm of the 1.8 m column. The inlet is the top face of a "
             f"{SPARGER_X_MM:.1f} x {SPARGER_Y_MM:.1f} mm box {INLET_Z_M * 1000:.1f} mm above the model floor; water "
             f"stands {LIQUID_ABOVE_INLET_M * 1000:.0f} mm above the inlet, so there is extra liquid below it, and "
             f"{COLUMN_HEIGHT_MM - (INLET_Z_M + LIQUID_ABOVE_INLET_M) * 1000:.0f} mm of headspace."),
            (f"U_g,in = {SUPERFICIAL_GAS_M_S} m/s x column section / (alpha {INLET_ALPHA} x inlet area) = "
             f"{INLET_GAS_VELOCITY_M_S:.6g} m/s; bubble diameter {BUBBLE_DIAMETER_M * 1000} mm as published."),
            f"Background blocks {' '.join(map(str, blocks))}, no refinement; declared pair {MESHES}.",
        ]

    @staticmethod
    def settings(args, blocks: list[int]) -> dict:
        del args, blocks
        return {
            "inlet_gas_velocity_m_s": round(INLET_GAS_VELOCITY_M_S, 6),
            "bubble_diameter_m": BUBBLE_DIAMETER_M,
            "initial_liquid_fill_fraction": round((INLET_Z_M + LIQUID_ABOVE_INLET_M) / (COLUMN_HEIGHT_MM / 1000), 6),
            "write_interval_s": 0.5,
            # The corrector counts of Case 1.
            "n_outer_correctors": 1, "n_correctors": 3,
        }

    @staticmethod
    def _samples(case_dir: Path, start: float, end: float) -> tuple[list, list]:
        """(time, probe u_x) and (time, region gas fraction) from the written fields."""
        from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
        from app.modules.bluecad.cfd_pipe.mesh_reading import (
            cell_geometry,
            face_geometry,
            read_polymesh,
        )

        mesh = read_polymesh(case_dir / "constant" / "polyMesh")
        centres, volumes = cell_geometry(mesh, *face_geometry(mesh["points"], mesh["faces"]))
        probe = (np.abs(centres[:, 0]) <= PROBE_HALF_M) & (np.abs(centres[:, 2] - PROBE_Z_M) <= PROBE_HALF_M)
        region = (centres[:, 2] >= HOLDUP_REGION_M[0]) & (centres[:, 2] <= HOLDUP_REGION_M[1])
        if not probe.any() or not region.any():
            raise ValueError("probe or holdup region contains no cells")

        def field(path: Path, *, vector: bool = False) -> np.ndarray:
            kind, data = parse_foam_field(path.read_text(), vector=vector)["internalField"]
            values = np.asarray(data, dtype=float)
            shape = (len(volumes), 3) if vector else (len(volumes),)
            if kind == "uniform":
                values = np.broadcast_to(values, shape)
            if values.shape != shape or not np.isfinite(values).all():
                raise ValueError(f"invalid field {path.name} at {path.parent.name}")
            return values

        times = []
        for directory in case_dir.iterdir():
            try:
                t = float(directory.name)
            except ValueError:
                continue
            if directory.is_dir() and start <= t <= end and (directory / "U.water").is_file():
                times.append((t, directory))
        velocity, holdup = [], []
        for t, directory in sorted(times):
            water = field(directory / "U.water", vector=True)
            alpha = field(directory / "alpha.air")
            velocity.append((t, float(np.average(water[probe, 0], weights=volumes[probe]))))
            holdup.append((t, float(np.average(alpha[region], weights=volumes[region]))))
        return velocity, holdup

    def assess(self, *, args, data_root, data_ws, project_id, version_id, component, mesh, mesh_id,
               run_id, detail, obs, alpha_min, log_alpha_max, log_time, log_complete,
               end_tol, build_candidate, record) -> dict:
        from app.modules.bluecad.cfd_pipe.case_runs import _run_dir
        from app.modules.bluecad.cfd_pipe.euler_euler_execution import _window_mean

        del data_root, project_id, version_id, mesh, mesh_id, build_candidate
        values = detail["settings"]["values"]
        interval = float(values["write_interval_s"]) + float(values["max_delta_t_s"])
        holdup = period = None
        oscillation = None
        error = None
        try:
            case_dir = verified_run_case_dir(_run_dir(data_ws, component["id"], run_id),
                                             Path(args.evidence) / "archive_reads", "diaz")
            velocity, region = self._samples(case_dir, args.averaging_start, args.end_time)
            Path(args.evidence, "probe_series.csv").write_text(
                "time_s,probe_u_x_m_s,region_gas_fraction\n"
                + "".join(f"{t},{u},{a}\n" for (t, u), (_t, a) in zip(velocity, region, strict=True)))
            if _window_mean(velocity, args.averaging_start, args.end_time, interval) is None:
                raise ValueError("written fields lack averaging-window coverage")
            oscillation = plume_period(velocity)
            if oscillation:
                period = oscillation["period_s"]
                start, end = oscillation["start_s"], oscillation["end_s"]
                holdup = _window_mean([item for item in region if start <= item[0] <= end], start, end, interval)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        record("plume", oscillation=oscillation, holdup=holdup, error=error)

        tool_runs = detail.get("tool_runs") or []
        errors, reasons = detail.get("observable_errors") or [], detail.get("reasons") or []
        final_time, drift = obs.get("final_time_s"), obs.get("liquid_volume_drift_rel")
        inlet_pressure = values["outlet_pressure_pa"] + values["liquid_rho0_kg_m3"] * 9.81 * LIQUID_ABOVE_INLET_M
        published_flow = (inlet_pressure * values["gas_mol_weight_g_mol"] / (8314.46261815324 * values["operating_temp_k"])
                          * GAS_FLOW_M3_S)
        mass_in = obs.get("gas_mass_flow_in_kg_s")
        checks = {
            "completed": detail["state"] == "finished" and log_complete and final_time is not None
                         and final_time >= args.end_time - end_tol and log_time is not None
                         and log_time >= args.end_time - end_tol,
            "no_divergence": not errors and not reasons and bool(tool_runs)
                             and all(item.get("returncode") == 0 for item in tool_runs)
                             and temperature_telemetry_clean(obs),
            "alpha_bounds": alpha_min is not None and alpha_min >= -ALPHA_MIN_ROUNDOFF_TOL
                            and log_alpha_max is not None and log_alpha_max <= ALPHA_MAX,
            "liquid_volume_drift": drift is not None and math.isfinite(drift) and abs(drift) <= MAX_LIQUID_DRIFT,
            "published_gas_flow": mass_in is not None and abs(mass_in / published_flow - 1) <= GAS_FLOW_TOL,
            "plume_oscillates": period is not None,
            "holdup_in_band": in_band(holdup, HOLDUP_BAND),
            "plume_period_in_band": in_band(period, PERIOD_BAND_S),
        }
        return {"bands": {"holdup": HOLDUP_BAND, "plume_period_s": PERIOD_BAND_S,
                          "kind": "declared engineering bands from the errors of published simulations, "
                                  "not measurement uncertainties",
                          "max_liquid_drift": MAX_LIQUID_DRIFT, "gas_flow_tol": GAS_FLOW_TOL,
                          "mesh_agreement_rel": MESH_AGREEMENT_REL},
                "values": {"holdup": holdup, "plume_period_s": period, "oscillation": oscillation,
                           "holdup_error_rel": None if holdup is None else holdup / MEASURED_HOLDUP - 1,
                           "period_error_rel": None if period is None else period / MEASURED_PERIOD_S - 1,
                           "product_dispersion_gas_holdup": obs.get("dispersion_gas_holdup"),
                           "gas_mass_flow_in_kg_s": mass_in, "published_gas_mass_flow_kg_s": published_flow,
                           "liquid_drift": drift, "alpha_min": alpha_min, "alpha_max": log_alpha_max,
                           "final_time_s": final_time, "series_error": error},
                "checks": checks, "bands_met": all(checks.values())}


if __name__ == "__main__":
    if sys.argv[1:2] == ["--compare"]:
        coarse, fine = (json.loads(Path(path, "summary.json").read_text()) for path in sys.argv[2:4])
        verdict = compare_meshes(coarse, fine)
        print(json.dumps(verdict, indent=2))
        raise SystemExit(0 if verdict["case_3_proven"] else 1)
    raise SystemExit(main(DiazCase()))
