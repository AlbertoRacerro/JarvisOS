// Spec 518: Pure helpers for the coordinated freeform Fluid journey:
// idempotent start identity, residual_target policy, transient ETA, truthful stage/stop state,
// and honest two-run generic CFD comparison without interpolation.
import type {
  FluidStartRequest,
  FluidStartState,
  GenericCfdField3d,
  GenericCfdFieldSchema,
  GenericCfdRun,
  GenericCfdSchema,
  MeshFaces,
  MeshRun,
  MeshSchema,
  Sourced,
} from "../api/designProject";
import { convertGenericFieldValue, type GenericFieldKey } from "./cfdField3d";
import { observableRows, setupPayload as flowSetupPayload, type GenericFlowDraft } from "./cfdGenericFlowSetup";
import { setupPayload as meshSetupPayload, valueText, type DraftValue, type MeshDraft } from "./cfdMeshSetup";
import { GENERIC_FIELD_LABELS, GENERIC_FIELD_ORDER, genericFieldRange, type AvailableGenericField } from "../components/space3d/space3dLogic";

export const RESIDUAL_TARGET_KEY = "residual_target";
export const RESIDUAL_TARGET_INAPPLICABLE_REASON =
  "Non applicabile a twoPhaseEulerFoam: solutore transitorio senza tolleranza sui residui stazionari.";

export function isResidualTargetApplicable(solverMode: unknown): boolean {
  return solverMode !== "twoPhaseEulerFoam";
}

export function residualTargetDisplay(
  field: GenericCfdFieldSchema,
  entry: DraftValue | undefined,
): { value: string; source: string; isSuggested: boolean } {
  const source = entry?.source ?? "default";
  const hasExplicit = source !== "default" && (entry?.text ?? "").trim() !== "";
  if (hasExplicit) {
    return { value: entry!.text, source, isSuggested: false };
  }
  return { value: valueText(field.default), source: "default", isSuggested: true };
}

/** Matches backend pattern ^[A-Za-z0-9_-]{8,64}$. */
export function generateFluidRequestId(): string {
  const uuid =
    typeof globalThis.crypto?.randomUUID === "function"
      ? globalThis.crypto.randomUUID().replace(/[^A-Za-z0-9_-]/g, "")
      : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 14)}`;
  return `fl_${uuid}`.slice(0, 64);
}

/** Keeps the same request_id across double clicks / retries / lost responses with equal payload; mints new otherwise. */
export function resolveFluidRequestId(
  pending: { requestId: string; fingerprint: string } | null,
  fingerprint: string,
  mint: () => string = generateFluidRequestId,
): { requestId: string; fingerprint: string } {
  if (pending && pending.fingerprint === fingerprint) {
    return pending;
  }
  return { requestId: mint(), fingerprint };
}

export function canonicalJson(value: unknown): string {
  const sort = (node: unknown): unknown => {
    if (Array.isArray(node)) return node.map(sort);
    if (node && typeof node === "object") {
      return Object.fromEntries(
        Object.entries(node as Record<string, unknown>)
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([k, v]) => [k, sort(v)]),
      );
    }
    return node;
  };
  return JSON.stringify(sort(value));
}

export function buildFluidStartPayload(args: {
  requestId: string;
  meshDraft: MeshDraft;
  faces: MeshFaces;
  meshSchema: MeshSchema;
  flowDraft: GenericFlowDraft;
  flowSchema: GenericCfdSchema;
  postprocess?: Sourced | null;
  sourceRunId?: string | null;
  expectedRevision: number;
  expectedActiveVersionId: string;
}): FluidStartRequest {
  const meshBuilt = meshSetupPayload(args.meshDraft, args.faces, args.meshSchema);
  const flowBuilt = flowSetupPayload(args.flowDraft, args.flowSchema);
  return {
    request_id: args.requestId,
    mesh_setup: {
      mapping: meshBuilt.mapping as FluidStartRequest["mesh_setup"]["mapping"],
      settings: meshBuilt.settings,
      limits: meshBuilt.limits,
      bands: meshBuilt.bands,
      location: meshBuilt.location,
    },
    flow: flowBuilt.settings,
    ...(args.postprocess !== undefined ? { postprocess: args.postprocess } : {}),
    source_run_id: args.sourceRunId ?? null,
    expected_revision: args.expectedRevision,
    expected_active_version_id: args.expectedActiveVersionId,
  };
}

export type TransientProgressPoint = Readonly<{ atMs: number; timeS: number }>;
export type TransientEstimate = Readonly<{ seconds: number; rateSPerS: number; remainingSimS: number }>;

/**
 * Spec 518 transient ETA: remaining simulated time divided by the measured rate of the last writes.
 * Returns null until at least two writes show positive simulated and wall time advance.
 */
export function transientTimeLeft(
  points: readonly TransientProgressPoint[],
  endTimeS: number | null | undefined,
): TransientEstimate | null {
  if (typeof endTimeS !== "number" || !Number.isFinite(endTimeS) || endTimeS <= 0) return null;
  const valid = points.filter((p) => Number.isFinite(p.atMs) && Number.isFinite(p.timeS));
  if (valid.length < 2) return null;
  const windowSize = Math.max(2, Math.min(valid.length, Math.max(6, Math.floor(valid.length * 0.4))));
  const recent = valid.slice(-windowSize);
  const first = recent[0]!;
  const last = recent[recent.length - 1]!;
  const simDelta = last.timeS - first.timeS;
  const wallDeltaS = (last.atMs - first.atMs) / 1000;
  if (!(simDelta > 0) || !(wallDeltaS > 0)) return null;
  const rateSPerS = simDelta / wallDeltaS;
  const remainingSimS = Math.max(0, endTimeS - last.timeS);
  const seconds = remainingSimS / rateSPerS;
  if (!Number.isFinite(seconds) || seconds < 0) return null;
  return { seconds, rateSPerS, remainingSimS };
}

export const STEP_LABELS: Readonly<Record<string, string>> = {
  mesh_setup: "Salvataggio impostazioni mesh",
  mesh: "Generazione e controllo mesh",
  flow_setup: "Salvataggio impostazioni flusso",
  postprocess: "Salvataggio post-processo 3D",
  flow: "Calcolo flusso",
};

export function fluidStageLabel(
  state: FluidStartState,
  meshRun?: MeshRun | null,
  flowRun?: GenericCfdRun | null,
): string {
  if (state.holder_pids.length > 0) {
    return `Ancora in esecuzione (processi attivi: ${state.holder_pids.join(", ")})`;
  }
  if (state.active) {
    if (state.stop_requested) return "Arresto in corso";
    if (state.step === "mesh") {
      return meshRun?.state === "queued" ? "Mesh in coda" : "Generazione e controllo mesh";
    }
    if (state.step === "flow") {
      return flowRun?.state === "queued" ? "Flusso in coda" : "Calcolo flusso";
    }
    return STEP_LABELS[state.step] ?? state.step;
  }
  if (state.failed_step) {
    const where = STEP_LABELS[state.failed_step] ?? state.failed_step;
    return `Fermato a: ${where}`;
  }
  if (state.flow_state === "finished") {
    return flowRun?.user_stopped_kept
      ? "Fermata (ultimo stato tenuto, non a convergenza)"
      : "Prova completata";
  }
  if (state.flow_state === "stopped" || state.mesh_state === "stopped") {
    return "Fermata da te";
  }
  if (state.continue_possible && !state.flow_run_id) {
    return state.mesh_reusable
      ? "Mesh pronta, flusso non ancora avviato"
      : "Flusso non ancora avviato";
  }
  return state.flow_state ?? state.mesh_state ?? (STEP_LABELS[state.step] ?? state.step);
}

export function fluidStopCapabilities(
  state: FluidStartState | null,
  meshRun?: MeshRun | null,
  flowRun?: GenericCfdRun | null,
): { canHardStop: boolean; canKeepLast: boolean; keepLastReason: string | null } {
  if (!state || !state.active || state.owned_elsewhere) {
    return { canHardStop: false, canKeepLast: false, keepLastReason: null };
  }
  const hasFlow = Boolean(state.flow_run_id);
  const flowRunning = hasFlow && (flowRun?.state ?? state.flow_state) === "running";
  const isTwoPhase = flowRun?.solver_mode === "twoPhaseEulerFoam";
  const stoppingHard = state.stop_requested && flowRun?.stop_mode !== "keep_last_state" && meshRun?.stop_mode !== "keep_last_state";
  const canHardStop = !stoppingHard;
  if (!hasFlow) {
    return { canHardStop, canKeepLast: false, keepLastReason: "Solo arresto completo disponibile durante la mesh." };
  }
  if (isTwoPhase) {
    return { canHardStop, canKeepLast: false, keepLastReason: "twoPhaseEulerFoam supporta solo l'arresto completo." };
  }
  if (!flowRunning) {
    return { canHardStop, canKeepLast: false, keepLastReason: "Disponibile solo mentre il solutore è in esecuzione." };
  }
  return { canHardStop, canKeepLast: !state.stop_requested, keepLastReason: null };
}

/** Choose the default two generic runs to show side by side (origin beside rerun when available). */
export function defaultGenericComparePair(
  runs: readonly GenericCfdRun[],
  requestedIds?: readonly string[] | null,
): string[] {
  const byId = new Map(runs.map((r) => [r.run_id, r]));
  if (requestedIds && requestedIds.length > 0) {
    const valid = requestedIds.filter((id, idx) => byId.has(id) && requestedIds.indexOf(id) === idx).slice(0, 2);
    if (valid.length > 0) return valid;
  }
  const finished = [...runs]
    .filter((r) => r.state === "finished")
    .sort((a, b) => (b.queued_at ?? "").localeCompare(a.queued_at ?? ""));
  if (!finished.length) {
    return runs[0] ? [runs[0].run_id] : [];
  }
  const newest = finished[0]!;
  if (newest.started_from_run_id && newest.started_from_run_id !== newest.run_id) {
    const origin = byId.get(newest.started_from_run_id);
    if (origin && origin.state === "finished") {
      return [newest.run_id, origin.run_id];
    }
  }
  return finished.length > 1 ? [newest.run_id, finished[1]!.run_id] : [newest.run_id];
}

export type CompatibilityItem = Readonly<{
  id: "geometry" | "mesh" | "solver" | "postprocess";
  label: string;
  status: "match" | "differs" | "unknown";
  detail: string;
}>;

export type FieldCompareStatus =
  | Readonly<{
      compatible: true;
      field: GenericFieldKey;
      label: string;
      unit: string;
      min: number;
      max: number;
      rhoA: number | null;
      rhoB: number | null;
      rhoNoteA: string | null;
      rhoNoteB: string | null;
      note: string | null;
    }>
  | Readonly<{
      compatible: false;
      field: GenericFieldKey;
      label: string;
      reason: string;
    }>;

export type ObservableCompareRow = Readonly<{
  key: string;
  label: string;
  valueA: string;
  valueB: string;
  unit: string;
}>;

export type IncompatibleObservableRow = Readonly<{
  key: string;
  label: string;
  valueA: string | null;
  valueB: string | null;
  reason: string;
}>;

export type GenericRunsComparison = Readonly<{
  items: CompatibilityItem[];
  allGeometryMeshMatch: boolean;
  fieldStatuses: Record<GenericFieldKey, FieldCompareStatus>;
  compatibleObservables: ObservableCompareRow[];
  incompatibleObservables: IncompatibleObservableRow[];
}>;

const short = (digest: string | null | undefined) =>
  digest ? digest.replace(/^sha256:/, "").slice(0, 8) : "n/d";

const rhoOf = (run: GenericCfdRun, field: GenericCfdField3d | null): number | null => {
  const raw = (field && "rho_ref_kg_m3" in field ? field.rho_ref_kg_m3 : undefined) ?? run.settings?.values?.rho_ref;
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? raw : null;
};

const hasField = (field: AvailableGenericField, key: GenericFieldKey): boolean => {
  if (field.exported_fields?.includes(key)) return true;
  return field.surfaces.some((s) => Boolean((s.fields as Record<string, unknown>)[key]));
};

export function compareGenericRuns(
  runA: GenericCfdRun,
  fieldA: GenericCfdField3d | null,
  runB: GenericCfdRun,
  fieldB: GenericCfdField3d | null,
): GenericRunsComparison {
  const sameGeometry = Boolean(runA.candidate_digest && runA.candidate_digest === runB.candidate_digest);
  const sameMesh = Boolean(
    runA.mesh_run_id &&
      runA.mesh_run_id === runB.mesh_run_id &&
      runA.mesh_setup_digest === runB.mesh_setup_digest,
  );
  const cellsA = runA.coverage?.scope?.domain?.cells ?? null;
  const cellsB = runB.coverage?.scope?.domain?.cells ?? null;
  const sameSolver = runA.solver_mode === runB.solver_mode;
  const ppA = runA.postprocess_setup_digest ?? (fieldA?.postprocess_setup_digest ?? null);
  const ppB = runB.postprocess_setup_digest ?? (fieldB?.postprocess_setup_digest ?? null);
  const samePp = ppA !== null && ppA === ppB;

  const items: CompatibilityItem[] = [
    {
      id: "geometry",
      label: "Geometria",
      status: !runA.candidate_digest || !runB.candidate_digest ? "unknown" : sameGeometry ? "match" : "differs",
      detail: sameGeometry
        ? `Stessa geometria (${short(runA.candidate_digest)})`
        : `Geometria diversa (${short(runA.candidate_digest)} vs ${short(runB.candidate_digest)})`,
    },
    {
      id: "mesh",
      label: "Mesh / griglia",
      status: !runA.mesh_run_id || !runB.mesh_run_id ? "unknown" : sameMesh ? "match" : "differs",
      detail: sameMesh
        ? `Stessa mesh ${runA.mesh_run_id.slice(0, 8)}${cellsA ? ` (${cellsA} celle)` : ""}`
        : `Griglie diverse (${runA.mesh_run_id.slice(0, 8)}${cellsA ? ` · ${cellsA}` : ""} vs ${runB.mesh_run_id.slice(0, 8)}${cellsB ? ` · ${cellsB}` : ""}): nessuna interpolazione`,
    },
    {
      id: "solver",
      label: "Modalità solutore",
      status: sameSolver ? "match" : "differs",
      detail: sameSolver ? runA.solver_mode : `${runA.solver_mode} vs ${runB.solver_mode}`,
    },
    {
      id: "postprocess",
      label: "Post-processo 3D",
      status: !ppA || !ppB ? "unknown" : samePp ? "match" : "differs",
      detail:
        !ppA || !ppB
          ? "Copertura post-processo non confrontabile"
          : samePp
            ? `Stesse impostazioni (${short(ppA)})`
            : `Impostazioni diverse (${short(ppA)} vs ${short(ppB)}): campionamenti indipendenti`,
    },
  ];

  const rhoA = rhoOf(runA, fieldA);
  const rhoB = rhoOf(runB, fieldB);
  const availA = fieldA?.status === "available" ? fieldA : null;
  const availB = fieldB?.status === "available" ? fieldB : null;

  const fieldStatuses = {} as Record<GenericFieldKey, FieldCompareStatus>;
  for (const key of GENERIC_FIELD_ORDER) {
    const label = GENERIC_FIELD_LABELS[key];
    if (!availA || !availB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: "Campo 3D non disponibile su entrambe le prove (nessuna interpolazione).",
      };
      continue;
    }
    const inA = hasField(availA, key);
    const inB = hasField(availB, key);
    if (!inA || !inB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: !inA && !inB ? "Assente in entrambe le prove." : `Presente solo nella prova ${inA ? "A" : "B"}.`,
      };
      continue;
    }
    const convA = convertGenericFieldValue(key, 0, rhoA);
    const convB = convertGenericFieldValue(key, 0, rhoB);
    if (convA.unit !== convB.unit) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: `Unità incompatibili (${convA.unit || "n/d"} vs ${convB.unit || "n/d"}): verificare rho_ref.`,
      };
      continue;
    }
    const rangeA = genericFieldRange(availA, key, rhoA);
    const rangeB = genericFieldRange(availB, key, rhoB);
    if (!rangeA || !rangeB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: "Intervallo numerico non disponibile per una delle due prove.",
      };
      continue;
    }
    const notes: string[] = [];
    if (!sameMesh) notes.push("griglie diverse: nessuna differenza puntuale né interpolazione");
    if (!sameSolver) notes.push("modalità solutore diverse");
    if (convA.rhoAttribution && rhoA !== rhoB) {
      notes.push(`ρ_ref diversi (${rhoA} vs ${rhoB} kg/m³)`);
    }
    fieldStatuses[key] = {
      compatible: true,
      field: key,
      label,
      unit: convA.unit,
      min: Math.min(rangeA.min, rangeB.min),
      max: Math.max(rangeA.max, rangeB.max),
      rhoA,
      rhoB,
      rhoNoteA: convA.rhoAttribution,
      rhoNoteB: convB.rhoAttribution,
      note: notes.length ? notes.join(" · ") : null,
    };
  }

  // Scalar observables: align strictly when key, unit, and operating basis match.
  const hasBodyA = runA.coverage?.scope?.domain?.internal_body !== false;
  const hasBodyB = runB.coverage?.scope?.domain?.internal_body !== false;
  const rowsA = new Map(observableRows(runA.observables, runA.solver_mode, hasBodyA).map((r) => [r.key, r]));
  const rowsB = new Map(observableRows(runB.observables, runB.solver_mode, hasBodyB).map((r) => [r.key, r]));
  const allKeys = [...new Set([...rowsA.keys(), ...rowsB.keys()])];
  const compatibleObservables: ObservableCompareRow[] = [];
  const incompatibleObservables: IncompatibleObservableRow[] = [];
  const pressureBasisDiff =
    (runA.observables?.pressure_drop_kind ?? null) !== (runB.observables?.pressure_drop_kind ?? null);
  const dragBasisDiff =
    (runA.observables?.solid_drag_basis ?? null) !== (runB.observables?.solid_drag_basis ?? null);

  for (const key of allKeys) {
    const a = rowsA.get(key);
    const b = rowsB.get(key);
    if (!a || !b) {
      incompatibleObservables.push({
        key,
        label: (a ?? b)!.label,
        valueA: a?.value ?? null,
        valueB: b?.value ?? null,
        reason: `Presente solo in ${a ? "A" : "B"} (${a ? runA.solver_mode : runB.solver_mode}).`,
      });
      continue;
    }
    if (a.unit !== b.unit) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value,
        valueB: b.value,
        reason: `Unità o applicabilità diverse (${a.unit || "n/a"} vs ${b.unit || "n/a"}).`,
      });
      continue;
    }
    if (key === "pressure_drop_pa" && pressureBasisDiff) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value,
        valueB: b.value,
        reason: `Base pressione diversa (${runA.observables?.pressure_drop_kind ?? "n/d"} vs ${runB.observables?.pressure_drop_kind ?? "n/d"}).`,
      });
      continue;
    }
    if (key === "solid_drag_force_n" && dragBasisDiff) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value,
        valueB: b.value,
        reason: `Base forza diversa (${runA.observables?.solid_drag_basis ?? "n/d"} vs ${runB.observables?.solid_drag_basis ?? "n/d"}).`,
      });
      continue;
    }
    if (!a.value && !b.value) continue;
    compatibleObservables.push({
      key,
      label: a.label,
      valueA: a.value || "–",
      valueB: b.value || "–",
      unit: a.unit,
    });
  }

  return {
    items,
    allGeometryMeshMatch: sameGeometry && sameMesh,
    fieldStatuses,
    compatibleObservables,
    incompatibleObservables,
  };
}
