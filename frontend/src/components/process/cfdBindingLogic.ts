// Spec 505: texts and units of a CFD value linked to a Process parameter. The server decides; this only words it.
import type { CfdBinding, DraftProjection } from "../../api/processDraft";

/** (unit type, parameter) -> unit mode that uses it; mirrors the backend observable registry. */
const BINDABLE: Record<string, string> = { "Valve.pressure_drop": "pressure_drop" };
export const cfdBindableMode = (unitType: string, paramKey: string): string | undefined => BINDABLE[`${unitType}.${paramKey}`];

export const CFD_STATUS_TEXT: Record<CfdBinding["status"], string> = {
  current: "aggiornato",
  stale: "non aggiornato",
  inactive: "inattivo",
};

/** A linked value repeated outside the inspector; `unread` marks a status whose read is not the one on screen. */
export type CfdNoteLink = CfdBinding & { unread?: "pending" | "failed" };
const UNREAD_TEXT = { pending: "stato in lettura", failed: "stato non letto" } as const;

/** One line for places that repeat a linked value outside the Process inspector. */
export const cfdNote = (link: CfdNoteLink) =>
  `Risultato CFD, simulazione ${link.run_id.slice(0, 8)} · ${link.label} · ${link.unread ? UNREAD_TEXT[link.unread] : CFD_STATUS_TEXT[link.status]}`;

export const cfdLinksFor = <T extends CfdBinding>(links: readonly T[], unitId: string | undefined, paramKey: string): T[] =>
  links.filter((link) => link.unit_id === unitId && link.param_key === paramKey);

/** Why the server would refuse to link this parameter again, or undefined when it would not. */
export const cfdRebindBlock = (unitType: string, paramKey: string, unitMode: string | null | undefined): string | undefined => {
  const mode = cfdBindableMode(unitType, paramKey);
  return mode && unitMode !== mode ? `Per ricollegare imposta Unit mode su ${mode} e premi Apply inputs.` : undefined;
};

const NOT_READ: [string, string][] = [
  ["CFD_BINDING_DIGEST_INVALID", "il collegamento non supera il controllo di integrità"],
  ["CFD_BINDING_VERSION_MISMATCH", "il collegamento è di un'altra versione di Design"],
  ["CFD_BINDING_NO_DESIGN_VERSION", "questa bozza non appartiene a una versione di Design"],
];

export const cfdRunErrorsText = (binding: CfdBinding): string => {
  if (binding.run) return (binding.run.observable_errors ?? []).join("; ") || "nessuno";
  const skipped = NOT_READ.find(([code]) => binding.reasons.some((reason) => reason.code === code));
  return skipped ? `non letti: ${skipped[1]}, quindi la simulazione non è stata riletta`
    : "non disponibili, la simulazione non si legge";
};

/** A re-read of the same revision keeps the objects: their identity is what keeps unsaved inspector input. */
export const keepObjectsOnSameRevision = (current: DraftProjection | null, next: DraftProjection): DraftProjection =>
  current && current.draft_id === next.draft_id && current.revision === next.revision ? { ...next, objects: current.objects } : next;

export const operatingPointText = (point: CfdBinding["operating_point"]): string => {
  const flow = (value: number | null) => (value == null ? "non nota" : `${value.toPrecision(4)} m³/s`);
  const both = `Portata CFD ${flow(point.cfd_volumetric_flow_m3_s)}, portata Process ${flow(point.process_volumetric_flow_m3_s)}`;
  if (point.status === "mismatch") return `Attenzione: punto di lavoro diverso di oltre il 10%. ${both}.`;
  if (point.status === "within_range") return `Punto di lavoro entro il 10%. ${both}.`;
  return `Punto di lavoro non controllato (not checked). ${both}.`;
};

const GATE_TEXT: Record<string, string> = {
  run_state: "Stato della simulazione",
  execution_status: "Esito dell'esecuzione",
  solver_mode: "Solver",
  pressure_drop_kind: "Tipo di caduta di pressione",
  residual_converged: "Residui convergenti",
  observable_present: "Valore presente",
  observable_finite: "Valore finito",
  observable_errors: "Errori sull'osservabile",
  mass_imbalance_rel: "Sbilancio di massa relativo (adimensionale, limite 0.01)",
  coverage_present: "Manifesto di copertura presente",
  non_negative: "Valore non negativo",
};
const VALUE_GATES = new Set(["observable_present", "observable_finite", "non_negative"]);

export const gateLabel = (gate: string) => GATE_TEXT[gate] ?? gate;
export const gateValueText = (value: unknown, gate: string, unit: string): string => {
  if (value === null || value === undefined) return "mancante";
  if (Array.isArray(value)) return value.length ? value.join("; ") : "nessuno";
  return VALUE_GATES.has(gate) ? `${String(value)} ${unit}` : String(value);
};

export type CfdSettingRow = { name: string; value: string; unit: string; source: string };

/** Every setting the run used, with the schema's unit and the source the run recorded. */
export const cfdSettingRows = (
  settings: CfdBinding["settings"],
  units: Record<string, { unit: string }> | null,
  unread = "non disponibile",
): CfdSettingRow[] =>
  Object.keys(settings.values).sort().map((name) => ({
    name,
    value: Array.isArray(settings.values[name]) ? (settings.values[name] as unknown[]).join(", ") : String(settings.values[name] ?? "none"),
    unit: units ? units[name]?.unit ?? "non dichiarata" : unread,
    source: settings.sources[name] ?? "default",
  }));

/** The recorded run fields beside the settings, each with its unit and where it comes from. */
export const cfdRecordRows = (binding: CfdBinding): [string, string][] => {
  const inlet = binding.inlet as Record<string, unknown>;
  const measured = (value: unknown, unit: string) => (value == null ? "mancante" : `${String(value)} ${unit}`);
  return [
    ["Portata massica in ingresso (misurata dal run)", measured(inlet.mass_flow_in_kg_s, "kg/s")],
    ["Portata volumetrica in ingresso (dal run)", measured(inlet.volumetric_flow_m3_s, "m³/s")],
    ["Densità di riferimento rho_ref (impostazione)", measured(binding.rho_ref, "kg/m³")],
    ["Viscosità cinematica nu (impostazione)", measured(binding.nu, "m²/s")],
    ["Tempo finale del solver (final_time, iterazione OpenFOAM)", binding.final_time ?? "mancante"],
    ["Osservabile", `${binding.observable} (${binding.observable_kind}) = ${binding.value_si} ${binding.unit}`],
    ["Parametro", `${binding.unit_tag} (${binding.unit_id}) · ${binding.param_key}`],
    ["Progetto · versione", `${binding.project_id} · ${binding.version_id}`],
    ["Componente", binding.component_id],
    ["Simulazione", binding.run_id],
    ["Mesh", binding.mesh_run_id],
    ["Digest geometria", binding.candidate_digest],
    ["Digest setup mesh", binding.mesh_setup_digest],
    ["Digest setup flusso", binding.setup_digest],
    ["Versioni degli strumenti", Object.entries(binding.tool_versions ?? {}).map(([name, version]) => `${name} ${String(version)}`).join(", ") || "mancanti"],
    ["Digest copertura", binding.coverage_sha256],
    ["Eventi di log registrati", `${binding.events.count ?? "mancante"}${binding.events.truncated ? " (troncati)" : ""}`],
    ["Creato", `${binding.created_at} da ${binding.created_by}`],
    ["Sostituisce (supersedes)", binding.supersedes ?? "nessun collegamento precedente"],
    ["Collegamento", `${binding.schema_version} · ${binding.binding_id}`],
    ["Digest del collegamento", binding.binding_digest],
  ];
};
