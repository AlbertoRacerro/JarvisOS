"""What the Design page shows of the open component, for the chat beside it: its name and its latest flow results."""

import sqlite3
from typing import Any

from app.modules.bluecad.cfd_pipe import case_runs

RUNS_SHOWN = 4
VARIANT_PLANT = "variant-plant"
# How the page itself calls its sections.
SECTIONS = {"cad": "Geometria", "materials": "Materiali", "cfd": "Fluido", "mechanics": "Strutture e moto", "optics": "Luce",
            "reduced-model": "Modello ridotto", "costs": "Costi", "dynamic": "Nel tempo", "plant": "Impianto"}


def _run_line(record: dict[str, Any], contract: Any) -> str:
    inlet, solver = (contract.inlet, contract.solver) if contract else (None, None)
    setup = ""
    if contract and inlet and solver:
        speed = (f"mean velocity {inlet.mean_velocity_m_s:g} m/s" if inlet.mean_velocity_m_s is not None
                 else f"flow rate {inlet.flow_rate_m3_s:g} m3/s")
        setup = (f"{speed}, {contract.fluid.name}, inner diameter {contract.domain.inner_diameter_m:g} m, "
                 f"length {contract.domain.length_m:g} m, {contract.regime}, mesh level {contract.mesh_level}, "
                 f"tolerance {solver.residual_target:g}")
    line = f"- run {record['run_id']} ({record.get('finished_at') or record.get('queued_at')}): {record['state']}; {setup}"
    measured = record.get("measurement") or {}
    if measured.get("status") != "measured":
        return line + f"; no measured result ({measured.get('reason') or record.get('solver_reason') or 'not finished'})"
    against = measured.get("comparison") or {}
    values = [f"pressure gradient {measured['pressure_gradient_pa_m']:.4g} Pa/m", f"Reynolds {measured['reynolds']:.5g}"]
    if measured.get("wall_shear_pa") is not None:
        values.append(f"wall shear {measured['wall_shear_pa']:.4g} Pa")
    if measured.get("cells") is not None:
        values.append(f"{measured['cells']} cells")
    for key, name in (("colebrook", "Colebrook smooth"), ("blasius", "Blasius")):
        if isinstance(against.get(f"signed_error_vs_{key}"), (int, float)):
            values.append(f"{against[f'signed_error_vs_{key}']:+.1%} vs {name}")
    if against.get("hagen_poiseuille_pa_m"):
        exact = against["hagen_poiseuille_pa_m"]
        values.append(f"{measured['pressure_gradient_pa_m'] / exact - 1:+.1%} vs Hagen-Poiseuille ({exact:.4g} Pa/m)")
    return f"{line}; {', '.join(values)}; residuals converged: {'yes' if record.get('residual_converged') else 'no'}"


def open_component(connection: sqlite3.Connection, project_id: str, component_id: str | None, stage: str | None,
                   ) -> tuple[str, str] | None:
    """(name, text) of the component open on the page, or None when it is not one of this project's."""
    if not component_id:
        return None
    row = connection.execute("SELECT c.id, c.name, c.version_id, v.data_workspace_id FROM design_components c "
                             "JOIN design_project_versions v ON v.id = c.version_id WHERE c.project_id = ? AND c.id = ?",
                             (project_id, component_id)).fetchone()
    if row is None:
        return None
    from .service import _safe_surface_label

    name = _safe_surface_label(row["name"], "component")
    lines = [f"On screen now: component \"{name}\" (component_id {row['id']}, version_id {row['version_id']})"
             + (f", section {SECTIONS.get(stage, stage)}." if stage else ".")]
    runs = case_runs.list_runs(row["data_workspace_id"], row["id"], limit=RUNS_SHOWN)
    if runs:
        lines.append("Its latest flow runs, newest first (the page shows the newest finished one unless another is chosen):")
    for record in runs:
        try:
            contract = case_runs.read_run_contract(row["data_workspace_id"], row["id"], record["run_id"])
        except case_runs.CaseRunError:
            contract = None
        try:
            lines.append(_run_line(record, contract))
        except (AttributeError, KeyError, TypeError, ValueError):  # a damaged record must not stop the question
            lines.append(f"- run {record.get('run_id')}: result unreadable")
    return name, "\n".join(lines) + "\n"
