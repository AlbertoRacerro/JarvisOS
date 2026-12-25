"""Static correlation and property cards exposed by the engineering bench."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.engineering import bench, bench_runs_view
from app.modules.engineering.evaluator_contracts import EvaluationRequest, NamedQuantity, OptionValue
from app.modules.engineering.refs import EvaluationRequestRef, MaterialStateRef, Quantity


class CardNumericField(BaseModel):
    name: str
    label: str
    unit: str
    default: float


class CardOption(BaseModel):
    name: str
    label: str
    choices: tuple[str, ...]
    default: str


class BenchCard(BaseModel):
    card_id: str
    evaluator_id: str
    title: str
    formula: str
    validity: str
    source: str
    fields: tuple[CardNumericField, ...]
    options: tuple[CardOption, ...] = ()


class CreateBenchRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: str
    inputs: dict[str, float] = Field(default_factory=dict)
    options: dict[str, str] = Field(default_factory=dict)

    @field_validator("inputs", mode="before")
    @classmethod
    def strict_numeric_inputs(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("inputs must be an object")
        for name, item in value.items():
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"input {name} must be a finite number")
            if not math.isfinite(float(item)):
                raise ValueError(f"input {name} must be a finite number")
        return value

    @field_validator("options", mode="before")
    @classmethod
    def strict_options(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            raise ValueError("options must be an object")
        if any(not isinstance(name, str) or not isinstance(item, str) for name, item in value.items()):
            raise ValueError("option names and values must be strings")
        return value


class BenchCardCatalog(BaseModel):
    cards: tuple[BenchCard, ...]


class BenchRunDetail(BaseModel):
    model_config = ConfigDict(extra="allow")

    run_id: str
    evaluator_id: str
    status: str
    verdict: str


CARDS: tuple[BenchCard, ...] = (
    BenchCard(
        card_id="fluids.pipe_pressure_drop",
        evaluator_id="fluids.pipe_pressure_drop",
        title="Perdita di carico in tubo",
        formula="Δp = f · (L/D) · (ρv²/2), con fattore di attrito Darcy",
        validity="Re < 2100 laminare oppure Re >= 4000 turbolento; rugosità relativa ε/D <= 0,05",
        source="fluids, soluzione di Clamond/Colebrook",
        fields=(
            CardNumericField(name="density", label="Densità", unit="kg/m3", default=997.0),
            CardNumericField(name="dynamic_viscosity", label="Viscosità dinamica", unit="Pa*s", default=0.00089),
            CardNumericField(name="velocity", label="Velocità", unit="m/s", default=1.0),
            CardNumericField(name="diameter", label="Diametro", unit="m", default=0.05),
            CardNumericField(name="length", label="Lunghezza", unit="m", default=10.0),
            CardNumericField(name="roughness", label="Rugosità", unit="m", default=0.000045),
        ),
    ),
    BenchCard(
        card_id="ht.internal_convection",
        evaluator_id="ht.internal_convection",
        title="Convezione interna turbolenta",
        formula="Nu = correlazione del metodo scelto; h = Nu·k/D",
        validity="Gnielinski: 3000 <= Re <= 5e6, 0,5 <= Pr <= 2000; Dittus-Boelter: Re >= 1e4, 0,6 <= Pr <= 160",
        source="Incropera & DeWitt / ht",
        fields=(
            CardNumericField(name="reynolds_number", label="Numero di Reynolds", unit="1", default=5000.0),
            CardNumericField(name="prandtl_number", label="Numero di Prandtl", unit="1", default=7.0),
            CardNumericField(name="thermal_conductivity", label="Conducibilità termica", unit="W/(m*K)", default=0.6),
            CardNumericField(name="diameter", label="Diametro", unit="m", default=0.05),
        ),
        options=(
            CardOption(
                name="method",
                label="Metodo",
                choices=("gnielinski", "dittus_boelter_heating", "dittus_boelter_cooling"),
                default="gnielinski",
            ),
        ),
    ),
    BenchCard(
        card_id="coolprop.pure_fluid_properties",
        evaluator_id="coolprop.pure_fluid_properties",
        title="Proprietà termofisiche di fluido puro",
        formula="ρ, μ, k e cp = PropsSI(T, p) da CoolProp",
        validity="Stato monofase entro i limiti EOS del fluido selezionato",
        source="CoolProp",
        fields=(
            CardNumericField(name="temperature", label="Temperatura", unit="K", default=298.15),
            CardNumericField(name="pressure", label="Pressione", unit="Pa", default=101325.0),
        ),
        options=(
            CardOption(
                name="fluid",
                label="Fluido",
                choices=("Water", "CO2", "Nitrogen", "Oxygen", "Air"),
                default="Water",
            ),
        ),
    ),
    BenchCard(
        card_id="marine.rigid_body_waves",
        evaluator_id="marine.rigid_body_waves",
        title="Moto rigido in onde e ormeggio",
        formula="X = ((K - ω²M) + iωB)^-1 F, con 3 DOF surge-heave-pitch disaccoppiati",
        validity="Risposta lineare di frequenza in onde regolari; ormeggio quasi-statico",
        source="Rigid-body frequency-domain / marine_motion",
        fields=(
            CardNumericField(name="mass_kg", label="Massa", unit="kg", default=500000.0),
            CardNumericField(name="added_mass_surge_kg", label="Massa aggiunta surge", unit="kg", default=50000.0),
            CardNumericField(name="added_mass_heave_kg", label="Massa aggiunta heave", unit="kg", default=150000.0),
            CardNumericField(name="pitch_inertia_kg_m2", label="Inerzia di pitch", unit="kg*m**2", default=5e8),
            CardNumericField(name="waterplane_area_m2", label="Area di galleggiamento", unit="m2", default=400.0),
            CardNumericField(name="gm_pitch_m", label="Metacentro GM pitch", unit="m", default=2.0),
            CardNumericField(name="damping_surge_n_s_m", label="Smorzamento surge", unit="N*s/m", default=500000.0),
            CardNumericField(name="damping_heave_n_s_m", label="Smorzamento heave", unit="N*s/m", default=800000.0),
            CardNumericField(name="damping_pitch_n_m_s_rad", label="Smorzamento pitch", unit="N*m*s/rad", default=2e8),
            CardNumericField(name="mooring_kx_n_m", label="Rigidezza ormeggio surge", unit="N/m", default=500000.0),
            CardNumericField(name="mooring_kz_n_m", label="Rigidezza ormeggio heave", unit="N/m", default=0.0),
            CardNumericField(name="wave_amplitude_m", label="Ampiezza d'onda", unit="m", default=1.0),
            CardNumericField(name="wave_period_s", label="Periodo d'onda", unit="s", default=8.0),
            CardNumericField(name="water_density_kg_m3", label="Densità dell'acqua", unit="kg/m3", default=1025.0),
            CardNumericField(name="gravity_m_s2", label="Accelerazione gravitazionale", unit="m/s2", default=9.80665),
        ),
    ),
    BenchCard(
        card_id="bioprocess.tube_oxygen_buildup",
        evaluator_id="bioprocess.tube_oxygen_buildup",
        title="Accumulo di ossigeno in tubo",
        formula="C_out = C_in + R·L/u; L_max = u·(C_max − C_in)/R, con C = f·C_sat",
        validity="Flusso a pistone, produzione di ossigeno costante, nessuno scambio gassoso nel tubo",
        source="Molina Grima et al. 2001 / oxygen_tube",
        fields=(
            CardNumericField(name="velocity", label="Velocità", unit="m/s", default=0.5),
            CardNumericField(name="oxygen_production_rate", label="Produzione di ossigeno", unit="mol/(m**3*s)", default=0.003),
            CardNumericField(name="saturation_concentration", label="Concentrazione di saturazione", unit="mol/m**3", default=0.25),
            CardNumericField(name="inlet_saturation_fraction", label="Frazione di saturazione in ingresso", unit="1", default=1.0),
            CardNumericField(name="max_saturation_fraction", label="Frazione di saturazione massima", unit="1", default=3.0),
            CardNumericField(name="length", label="Lunghezza", unit="m", default=50.0),
        ),
    ),
    BenchCard(
        card_id="fluids.standard_pipe_size",
        evaluator_id="fluids.standard_pipe_size",
        title="Diametro commerciale più vicino",
        formula="D_std = nearest_pipe(D_req, schedula); Δp = f · (L/D) · (ρv²/2) per diametro richiesto e commerciale",
        validity="Tabella della schedula scelta; Re < 2040 laminare o Re >= 4000 turbolento; ε/D <= 0,05",
        source="fluids.piping.nearest_pipe / Darcy-Weisbach",
        fields=(
            CardNumericField(name="inner_diameter", label="Diametro interno richiesto", unit="m", default=0.05),
            CardNumericField(name="flow_rate", label="Portata volumetrica", unit="m**3/s", default=0.002),
            CardNumericField(name="density", label="Densità", unit="kg/m3", default=998.2),
            CardNumericField(name="dynamic_viscosity", label="Viscosità dinamica", unit="Pa*s", default=0.001002),
            CardNumericField(name="length", label="Lunghezza", unit="m", default=10.0),
            CardNumericField(name="roughness", label="Rugosità", unit="m", default=0.000045),
        ),
        options=(
            CardOption(
                name="schedule",
                label="Schedula",
                choices=("40", "80", "10S", "40S", "PVCD2665", "S40F441SI", "DR21D2241"),
                default="40",
            ),
        ),
    ),
    BenchCard(
        card_id="pumps.operating_point",
        evaluator_id="pumps.operating_point",
        title="Punto di lavoro della pompa",
        formula="H_pompa(Q) = aQ² + bQ + c; H_imp(Q) = H_stat + (f·L/D + K)·v²/(2g)",
        validity="0 <= Q1 < Q2 < Q3, H_pompa non crescente su [Q1, Q3], intersezione in [Q1, Q3], Re < 2040 o Re >= 4000",
        source="Curva pompa quadratica (3 punti) / Darcy-Weisbach (fluids)",
        fields=(
            CardNumericField(name="pump_flow_1", label="Portata pompa 1", unit="m**3/s", default=0.0),
            CardNumericField(name="pump_head_1", label="Prevalenza pompa 1", unit="m", default=22.0),
            CardNumericField(name="pump_flow_2", label="Portata pompa 2", unit="m**3/s", default=0.003),
            CardNumericField(name="pump_head_2", label="Prevalenza pompa 2", unit="m", default=18.0),
            CardNumericField(name="pump_flow_3", label="Portata pompa 3", unit="m**3/s", default=0.006),
            CardNumericField(name="pump_head_3", label="Prevalenza pompa 3", unit="m", default=10.0),
            CardNumericField(name="static_head", label="Prevalenza statica", unit="m", default=10.0),
            CardNumericField(name="minor_loss_coefficient", label="Coefficiente perdite localizzate", unit="1", default=2.5),
            CardNumericField(name="diameter", label="Diametro", unit="m", default=0.05),
            CardNumericField(name="length", label="Lunghezza", unit="m", default=20.0),
            CardNumericField(name="roughness", label="Rugosità", unit="m", default=0.000045),
            CardNumericField(name="density", label="Densità", unit="kg/m3", default=998.2),
            CardNumericField(name="dynamic_viscosity", label="Viscosità dinamica", unit="Pa*s", default=0.001002),
            CardNumericField(name="pump_efficiency", label="Rendimento pompa", unit="percent", default=70.0),
        ),
    ),
    BenchCard(
        card_id="separation.crossflow_ultrafiltration",
        evaluator_id="separation.crossflow_ultrafiltration",
        title="Ultrafiltrazione tangenziale (bilancio massa-energia)",
        formula="V_p = V_i·(1 − R/r); t = V_p/(J·A_f); E_tot = P_ric·t + V_bf·TMP_bf/η",
        validity="Flusso medio J costante, nessuna dinamica di fouling; Re < 2040 laminare o Re >= 4000 turbolento; ε/D <= 0,05",
        source="Bilancio massa-energia UF tangenziale / Darcy-Weisbach (fluids)",
        fields=(
            CardNumericField(name="feed_volume", label="Volume iniziale alimentazione", unit="m**3", default=0.45),
            CardNumericField(name="feed_concentration", label="Concentrazione iniziale solidi", unit="kg/m**3", default=0.50),
            CardNumericField(name="concentration_factor", label="Fattore di concentrazione", unit="1", default=20.0),
            CardNumericField(name="biomass_recovery", label="Frazione di recupero biomassa", unit="1", default=1.0),
            CardNumericField(name="membrane_area", label="Area attiva membrana", unit="m**2", default=1.0),
            CardNumericField(name="permeate_flux", label="Flusso medio permeato", unit="L/(m**2*h)", default=16.0),
            CardNumericField(name="crossflow_velocity", label="Velocità tangenziale", unit="m/s", default=1.2),
            CardNumericField(name="crossflow_area", label="Sezione di passaggio modulo", unit="m**2", default=0.0003),
            CardNumericField(name="loop_pipe_diameter", label="Diametro interno tubo ricircolo", unit="m", default=0.015),
            CardNumericField(name="loop_equivalent_length", label="Lunghezza equivalente circuito", unit="m", default=3.5),
            CardNumericField(name="pipe_roughness", label="Rugosità interna tubo", unit="m", default=0.000015),
            CardNumericField(name="elevation_head", label="Prevalenza statica", unit="m", default=1.0),
            CardNumericField(name="fluid_density", label="Densità fluido", unit="kg/m**3", default=1000.0),
            CardNumericField(name="fluid_viscosity", label="Viscosità dinamica fluido", unit="Pa*s", default=0.001),
            CardNumericField(name="pump_efficiency", label="Rendimento idraulico pompa", unit="1", default=0.60),
            CardNumericField(name="backflush_volume", label="Volume controlavaggio", unit="m**3", default=0.09),
            CardNumericField(name="backflush_pressure", label="Pressione controlavaggio", unit="Pa", default=121000.0),
        ),
    ),
    BenchCard(
        card_id="bioprocess.wall_oxygen_transfer",
        evaluator_id="bioprocess.wall_oxygen_transfer",
        title="Rimozione di ossigeno attraverso parete permeabile",
        formula="kLa_wall = K_L·(A_wall/V); C_ss = C* + R_O2/kLa_wall; a_req = R_O2/(K_L·(f_max − 1)·C*)",
        validity="Fase liquida ben miscelata, bilancio O2 stazionario, K_L e R_O2 costanti, C* uniforme",
        source="Bilancio stazionario parete permeabile / axial_oxygen",
        fields=(
            CardNumericField(
                name="wall_mass_transfer_coeff",
                label="Coefficiente di trasferimento di parete (K_L)",
                unit="m/s",
                default=0.000025,
            ),
            CardNumericField(name="wall_area", label="Area parete permeabile", unit="m**2", default=0.27),
            CardNumericField(name="reactor_volume", label="Volume liquido reattore", unit="m**3", default=0.0054),
            CardNumericField(name="control_kla", label="kLa di riferimento (controllo)", unit="1/s", default=0.000055),
            CardNumericField(
                name="oxygen_production_rate",
                label="Produzione volumetrica di ossigeno (R_O2)",
                unit="mol/(m**3*s)",
                default=0.0007125,
            ),
            CardNumericField(
                name="saturation_concentration",
                label="Concentrazione di saturazione (C*)",
                unit="mol/m**3",
                default=0.258,
            ),
            CardNumericField(name="max_saturation_fraction", label="Frazione di saturazione massima", unit="1", default=2.0),
        ),
    ),
    BenchCard(
        card_id="bioprocess.sidestream_co2_balance",
        evaluator_id="bioprocess.sidestream_co2_balance",
        title="Bilancio CO₂ e colonna di scambio laterale",
        formula="DTR = (kLa_CO2·(C* − C_bulk))/R_C; SF = (R_CO2,cont·V_cont)/(R_C·V_tot); C* = K0(T,S)·y_CO2·P_gas",
        validity="Contattore e circuito ben miscelati, kLa_CO2 e f_bulk costanti, solubilità Henry Weiss 1974, domanda diurna media",
        source="Bilancio idraulico e di trasferimento CO₂ in colonna laterale / carbonate.co2_saturation_mol_m3",
        fields=(
            CardNumericField(name="reactor_volume", label="Volume liquido totale (V_tot)", unit="m**3", default=0.100),
            CardNumericField(name="contactor_volume", label="Volume liquido contattore (V_cont)", unit="m**3", default=0.008),
            CardNumericField(name="tube_inner_diameter", label="Diametro interno tubo (D)", unit="m", default=0.10),
            CardNumericField(name="main_loop_flow", label="Portata circuito principale (Q_main)", unit="m**3/s", default=0.0015),
            CardNumericField(name="sidestream_flow", label="Portata derivazione laterale (Q_side)", unit="m**3/s", default=0.00008),
            CardNumericField(name="illuminated_area", label="Area illuminata proiettata (A_illum)", unit="m**2", default=0.65),
            CardNumericField(
                name="target_areal_productivity",
                label="Produttività areale target (P_algae)",
                unit="g/(m**2*d)",
                default=18.0,
            ),
            CardNumericField(name="biomass_carbon_fraction", label="Frazione di carbonio biomassa (f_C)", unit="1", default=0.50),
            CardNumericField(name="solar_day_hours", label="Durata giorno solare attivo (D_solar)", unit="h", default=10.0),
            CardNumericField(name="contactor_kla", label="kLa CO₂ contattore (kLa_CO2)", unit="1/s", default=0.0030),
            CardNumericField(name="co2_gas_mole_fraction", label="Frazione molare CO₂ gas (y_CO2)", unit="1", default=0.08),
            CardNumericField(name="contactor_pressure", label="Pressione totale contattore (P_gas)", unit="Pa", default=101325.0),
            CardNumericField(name="temperature", label="Temperatura liquido (T)", unit="K", default=293.15),
            CardNumericField(name="salinity", label="Salinità liquido (S)", unit="g/kg", default=0.0),
            CardNumericField(
                name="bulk_co2_saturation_fraction",
                label="Frazione di saturazione CO₂ bulk (f_bulk)",
                unit="1",
                default=0.75,
            ),
        ),
    ),
    BenchCard(
        card_id="optics.wall_transmittance_fouling",
        evaluator_id="optics.wall_transmittance_fouling",
        title="Trasmissione ottica parete, sporcamento e pulizia",
        formula="T_fouled = T_0·(f_min + (1 − f_min)·exp(−k_f·t)); T_clean = T_fouled + r_clean·(T_0 − T_fouled); I_del = I_0·T",
        validity="PAR normale uniforme, sporcamento esponenziale singolo verso f_min, frazione di recupero pulizia r_clean costante",
        source="bio_models.slab.wall_transmission_factor + bilancio di recupero ottico post-pulizia",
        fields=(
            CardNumericField(name="incident_par", label="Irradianza PAR incidente (I_0)", unit="umol/(m**2*s)", default=500.0),
            CardNumericField(name="virgin_transmittance", label="Trasmittanza parete vergine (T_0)", unit="1", default=0.92),
            CardNumericField(name="exposure_days", label="Durata esposizione (t)", unit="d", default=70.0),
            CardNumericField(name="fouling_rate", label="Costante cinetica sporcamento (k_f)", unit="1/d", default=0.037),
            CardNumericField(name="fouling_floor", label="Frazione asintotica sporcamento (f_min)", unit="1", default=0.50),
            CardNumericField(
                name="cleaning_recovery_fraction",
                label="Frazione di recupero pulizia (r_clean)",
                unit="1",
                default=0.97,
            ),
            CardNumericField(
                name="min_acceptable_transmittance",
                label="Trasmittanza minima accettabile (T_min)",
                unit="1",
                default=0.80,
            ),
        ),
    ),
)

CARD_BY_ID = {card.card_id: card for card in CARDS}
CARD_ALIASES: dict[str, str] = {
    "photobioreactor.tube_oxygen": "bioprocess.tube_oxygen_buildup",
}


def list_cards(workspace_id: str) -> dict[str, Any]:
    from app.modules.workspaces.service import get_workspace

    if not workspace_id or get_workspace(workspace_id) is None:
        raise LookupError("workspace_not_found")
    return {"cards": [card.model_dump(mode="json") for card in CARDS]}


def _validation_error(code: str, message: str) -> ValueError:
    return ValueError(code + ": " + message)


def run_card(workspace_id: str, payload: CreateBenchRunRequest) -> dict[str, Any]:
    from app.modules.workspaces.service import get_workspace

    if not workspace_id or get_workspace(workspace_id) is None:
        raise LookupError("workspace_not_found")

    resolved_id = CARD_ALIASES.get(payload.card_id, payload.card_id)
    card = CARD_BY_ID.get(resolved_id)
    if card is None:
        raise _validation_error("unknown_card", "Scheda sconosciuta")

    field_names = {field.name for field in card.fields}
    if set(payload.inputs) != field_names:
        missing = sorted(field_names - set(payload.inputs))
        unknown = sorted(set(payload.inputs) - field_names)
        raise _validation_error("invalid_inputs", f"Campi mancanti={missing}; campi sconosciuti={unknown}")

    for name, value in payload.inputs.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise _validation_error("invalid_input", f"Il valore {name} deve essere numerico")
        number = float(value)
        if not math.isfinite(number):
            raise _validation_error("invalid_input", f"Il valore {name} deve essere finito")

    option_names = {option.name: option for option in card.options}
    unknown_options = sorted(set(payload.options) - set(option_names))
    if unknown_options:
        raise _validation_error("unknown_option", f"Opzioni sconosciute: {unknown_options}")
    for name, option in option_names.items():
        opt_value = payload.options.get(name, option.default)
        if opt_value not in option.choices:
            raise _validation_error("unknown_option", f"Valore non valido per {name}")

    now = datetime.now(UTC)
    run_id = f"run_{uuid4().hex}"
    fields_by_name = {field.name: field for field in card.fields}
    inputs = tuple(
        NamedQuantity(
            name=name,
            value=Quantity(value=float(payload.inputs[name]), unit=fields_by_name[name].unit),
        )
        for name in sorted(field_names)
    )
    backend_options: dict[str, OptionValue] = dict(payload.options)
    subject = MaterialStateRef(
        authority_owner="correlation_cards",
        object_type="material_state",
        object_id="card-state",
        workspace_id=workspace_id,
        revision="1",
    )
    request = EvaluationRequest(
        request_ref=EvaluationRequestRef(
            authority_owner="correlation_cards",
            object_type="evaluation_request",
            object_id=f"req-{run_id}",
            workspace_id=workspace_id,
            revision="1",
        ),
        evaluator_id=card.evaluator_id,
        subject_ref=subject,
        inputs=inputs,
        backend_options=backend_options,
        requested_at=now,
        deadline_at=now + timedelta(minutes=5),
    )
    root = bench_runs_view.bench_root(workspace_id)
    out_dir = root / run_id
    bench.run_evaluation(card.evaluator_id, request.model_dump(mode="json"), out_dir=out_dir, root=root)
    # The result does not carry its inputs; without them a saved run could be neither repeated nor compared.
    (out_dir / bench_runs_view.INPUTS_FILE).write_text(
        json.dumps({item.name: item.value.value for item in inputs}, sort_keys=True) + "\n", encoding="utf-8")
    return bench_runs_view.show(workspace_id, run_id)
