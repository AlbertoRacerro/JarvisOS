// Spec 518: Pure helpers for the coordinated freeform Fluid journey:
// idempotent start identity, residual_target policy, transient ETA, truthful stage/stop state,
// and honest two-run generic CFD comparison without interpolation.
import type {
  FluidStartRequest,
  FluidStartState,
  GenericCfdField3d,
  GenericCfdFieldSchema,
  GenericCfdPostprocessSetup,
  GenericCfdRun,
  GenericCfdSchema,
  MeshFaces,
  MeshRole,
  MeshRun,
  MeshRunDetail,
  MeshSchema,
  MeshSetup,
  Sourced,
} from "../api/designProject";
import { convertGenericFieldValue, type GenericFieldKey } from "./cfdField3d";
import {
  draftFromRun as flowDraftFromRun,
  meshDomain,
  observableRows,
  postprocessDraftFrom,
  setupPayload as flowSetupPayload,
  type GenericFlowDraft,
  type MeshDomain,
  type PostprocessDraft,
} from "./cfdGenericFlowSetup";
import {
  draftFrom as meshDraftFrom,
  setupPayload as meshSetupPayload,
  valueText,
  type DraftValue,
  type MeshDraft,
} from "./cfdMeshSetup";
import { GENERIC_FIELD_LABELS, GENERIC_FIELD_ORDER, genericFieldRange, type AvailableGenericField } from "../components/space3d/space3dLogic";

export const RESIDUAL_TARGET_KEY = "residual_target";
export const RESIDUAL_TARGET_INAPPLICABLE_REASON =
  "Non applicabile a twoPhaseEulerFoam: solutore transitorio senza tolleranza sui residui stazionari.";

export function isResidualTargetApplicable(solverMode: unknown): boolean {
  return solverMode !== "twoPhaseEulerFoam";
}

/**
 * Derive the wall-setting domain from the current validated mesh draft and geometry faces.
 * Allows new or stale two-solid parts to edit native solid_wall settings before saving mesh,
 * keeps single-solid parts non-applicable, and returns "unknown" for invalid or ambiguous mappings.
 */
export function fluidMeshDomain(
  faces: Pick<MeshFaces, "solids"> | null,
  draft: Pick<MeshDraft, "enclosureId" | "solidId" | "roles"> | null,
  savedMesh: { stale: boolean; mapping: { solid_id: string | null } } | null,
): MeshDomain {
  if (!faces || !draft) return meshDomain(savedMesh);
  const partIds = new Set(faces.solids.map((solid) => solid.part_id));
  if (partIds.size !== faces.solids.length) return "unknown";
  if (faces.solids.length === 1) {
    if (
      draft.solidId === null
      && partIds.has(draft.enclosureId)
      && !Object.values(draft.roles ?? {}).includes("solid_wall")
    ) {
      return "no_body";
    }
    return "unknown";
  }
  if (faces.solids.length === 2) {
    if (
      draft.solidId !== null
      && draft.solidId !== draft.enclosureId
      && partIds.has(draft.enclosureId)
      && partIds.has(draft.solidId)
    ) {
      return "body";
    }
    return "unknown";
  }
  return "unknown";
}

export const RESAMPLE_SUPPORTED_SOLVERS: ReadonlySet<string> = new Set([
  "simpleFoam",
  "buoyantBoussinesqSimpleFoam",
]);

export function resampleIneligibilityReason(run: GenericCfdRun | null | undefined): string | null {
  if (!run) return "prova non presente";
  if (run.state !== "finished") return `stato ${run.state} (serve finished)`;
  if (!RESAMPLE_SUPPORTED_SOLVERS.has(run.solver_mode)) {
    return `solutore ${run.solver_mode} non supportato per il ricampionamento 3D`;
  }
  if (!run.final_time) return "final_time mancante";
  return null;
}

export function isResampleEligible(run: GenericCfdRun): boolean {
  return resampleIneligibilityReason(run) === null;
}

export function eligibleResampleRuns(runs: readonly GenericCfdRun[]): GenericCfdRun[] {
  return [...runs]
    .filter(isResampleEligible)
    .sort((a, b) => {
      const timeCmp = (b.queued_at ?? "").localeCompare(a.queued_at ?? "");
      return timeCmp !== 0 ? timeCmp : b.run_id.localeCompare(a.run_id);
    });
}

export function formatResampleRunLabel(run: GenericCfdRun): string {
  const parts = [run.run_id.slice(0, 8), run.solver_mode];
  if (run.final_time) parts.push(`t=${run.final_time}`);
  if (run.user_stopped_kept) parts.push("fermata (ultimo stato)");
  if (run.stale) parts.push("obsoleta");
  return parts.join(" · ");
}

/** Read the primary inspected generic run ID from Results URL search params (`compare=primary,secondary`). */
export function readInspectedGenericRunIdFromSearch(search: string): string | null {
  const params = new URLSearchParams(search);
  const node = params.get("node");
  if (node && node !== "results" && node !== "studies") return null;
  const compareRaw = params.get("compare");
  if (!compareRaw) return null;
  const first = compareRaw.split(",").map((part) => part.trim()).find((id) => id.length > 0 && id.length <= 200);
  return first ?? null;
}

export type ResampleTargetState = Readonly<{
  eligibleRuns: GenericCfdRun[];
  inspectedRunId: string | null;
  targetRun: GenericCfdRun | null;
  ineligibleReason: string | null;
  source: "explicit" | "origin" | "selected" | "default_single" | "none";
}>;

/**
 * Resolve which run 3D post-process resampling targets, with no silent fallback when an inspected
 * run is ineligible or missing, and no silent default when multiple eligible runs exist unselected.
 */
export function resolveResampleTarget(args: {
  runs: readonly GenericCfdRun[];
  explicitTargetId?: string | null;
  sourceRunId?: string | null;
  selectedRunId?: string | null;
}): ResampleTargetState {
  const eligibleRuns = eligibleResampleRuns(args.runs);
  const byId = new Map(args.runs.map((r) => [r.run_id, r]));

  const checkId = (id: string, source: "explicit" | "origin" | "selected"): ResampleTargetState => {
    const run = byId.get(id) ?? null;
    const reason = resampleIneligibilityReason(run);
    if (reason) {
      return {
        eligibleRuns,
        inspectedRunId: id,
        targetRun: null,
        ineligibleReason: reason,
        source,
      };
    }
    return {
      eligibleRuns,
      inspectedRunId: id,
      targetRun: run,
      ineligibleReason: null,
      source,
    };
  };

  if (args.explicitTargetId === "") {
    return {
      eligibleRuns,
      inspectedRunId: null,
      targetRun: null,
      ineligibleReason: null,
      source: "none",
    };
  }
  if (typeof args.explicitTargetId === "string" && args.explicitTargetId.length > 0) {
    return checkId(args.explicitTargetId, "explicit");
  }
  if (args.sourceRunId) {
    return checkId(args.sourceRunId, "origin");
  }
  if (args.selectedRunId) {
    return checkId(args.selectedRunId, "selected");
  }
  if (eligibleRuns.length === 1) {
    return {
      eligibleRuns,
      inspectedRunId: null,
      targetRun: eligibleRuns[0]!,
      ineligibleReason: null,
      source: "default_single",
    };
  }
  return {
    eligibleRuns,
    inspectedRunId: null,
    targetRun: null,
    ineligibleReason: args.runs.length > 0 && eligibleRuns.length === 0
      ? "nessuna prova completata idonea al ricampionamento 3D"
      : null,
    source: "none",
  };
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

/** Matches backend request_digest scope (mesh_setup, flow, postprocess, source_run_id; ignores expected_revision). */
export function fluidPayloadFingerprint(payload: Omit<FluidStartRequest, "request_id"> | FluidStartRequest): string {
  return canonicalJson({
    mesh_setup: payload.mesh_setup,
    flow: payload.flow,
    postprocess: payload.postprocess ?? null,
    source_run_id: payload.source_run_id ?? null,
  });
}

export type PendingFluidStart = Readonly<{
  requestId: string;
  fingerprint: string;
  payload: FluidStartRequest;
  createdAt: string;
}>;

export type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export function fluidPendingStorageKey(projectId: string, versionId: string, componentId: string): string {
  return `jarvisos:fluid-pending-start:${projectId}:${versionId}:${componentId}`;
}

export function readPendingFluidStart(storage: StorageLike | null | undefined, key: string): PendingFluidStart | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<PendingFluidStart> | null;
    if (
      !parsed
      || typeof parsed.requestId !== "string"
      || !/^[A-Za-z0-9_-]{8,64}$/.test(parsed.requestId)
      || typeof parsed.fingerprint !== "string"
      || !parsed.fingerprint
      || !parsed.payload
      || typeof parsed.payload !== "object"
      || parsed.payload.request_id !== parsed.requestId
      || typeof parsed.payload.mesh_setup !== "object"
      || parsed.payload.mesh_setup === null
      || typeof parsed.payload.flow !== "object"
      || parsed.payload.flow === null
    ) {
      return null;
    }
    return {
      requestId: parsed.requestId,
      fingerprint: parsed.fingerprint,
      payload: parsed.payload as FluidStartRequest,
      createdAt: typeof parsed.createdAt === "string" ? parsed.createdAt : "",
    };
  } catch {
    return null;
  }
}

export function writePendingFluidStart(
  storage: StorageLike | null | undefined,
  key: string,
  pending: PendingFluidStart,
): void {
  if (!storage) return;
  try {
    storage.setItem(key, JSON.stringify(pending));
  } catch {
    // best-effort persistence (in-memory ref still protects this mount)
  }
}

export function clearPendingFluidStart(storage: StorageLike | null | undefined, key: string): void {
  if (!storage) return;
  try {
    storage.removeItem(key);
  } catch {
    // best-effort cleanup
  }
}

/** True when the server definitively rejected the request (HTTP 4xx); false for lost response / network / 5xx. */
export function isDefinitiveStartRefusal(cause: unknown): boolean {
  if (!cause || typeof cause !== "object" || !("status" in cause)) return false;
  const status = (cause as { status?: unknown }).status;
  return typeof status === "number" && status >= 400 && status < 500;
}

function isSourcedRecord(value: unknown): value is Sourced {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const obj = value as Record<string, unknown>;
  return Boolean(
    obj.values && typeof obj.values === "object" && !Array.isArray(obj.values)
    && obj.sources && typeof obj.sources === "object" && !Array.isArray(obj.sources),
  );
}

/** Rehydrate editable drafts from a preserved pending payload after a reload/remount. */
export function restoreDraftsFromPendingPayload(args: {
  payload: FluidStartRequest;
  faces: MeshFaces;
  meshSchema: MeshSchema;
  flowSchema: GenericCfdSchema;
  meshRuns: readonly MeshRun[];
}): {
  meshDraft: MeshDraft;
  flowDraft: GenericFlowDraft;
  ppDraft: PostprocessDraft | null;
  sourceRunId: string | null;
} {
  const { payload, faces, meshSchema, flowSchema, meshRuns } = args;
  const pseudoMeshSetup: MeshSetup = {
    mapping: payload.mesh_setup.mapping,
    settings: payload.mesh_setup.settings,
    limits: payload.mesh_setup.limits,
    bands: payload.mesh_setup.bands,
    location: {
      point: Array.isArray(payload.mesh_setup.location?.point)
        ? (payload.mesh_setup.location.point as number[])
        : null,
      source: typeof payload.mesh_setup.location?.source === "string"
        ? payload.mesh_setup.location.source
        : "default",
    },
    candidate_digest: payload.mesh_setup.mapping.candidate_digest,
    setup_digest: "",
    updated_at: "",
    source: "user",
    stale: false,
    stale_reason: null,
  };
  const meshDraft = meshDraftFrom(faces, meshSchema, pseudoMeshSetup);
  const flowDraft = flowDraftFromRun(
    flowSchema,
    {
      run_id: "",
      component_id: "",
      kind: "generic_flow",
      state: "finished",
      live: false,
      solver_mode: String(payload.flow.values?.solver_mode ?? "simpleFoam"),
      settings: payload.flow,
      setup_digest: "",
      mesh_run_id: "",
      candidate_digest: payload.mesh_setup.mapping.candidate_digest,
      mesh_setup_digest: "",
      source: "user",
      queued_at: "",
      stale: false,
      stale_reasons: [],
      qualifies_publication: false,
      authority: "",
    },
    meshRuns,
  );
  const ppDraft = payload.postprocess && isSourcedRecord(payload.postprocess)
    ? postprocessDraftFrom({
        component_id: "",
        settings: {
          values: {
            surfaces_enabled: typeof payload.postprocess.values.surfaces_enabled === "boolean"
              ? payload.postprocess.values.surfaces_enabled
              : true,
            cutting_planes: Array.isArray(payload.postprocess.values.cutting_planes)
              ? (payload.postprocess.values.cutting_planes as GenericCfdPostprocessSetup["settings"]["values"]["cutting_planes"])
              : [],
          },
          sources: payload.postprocess.sources,
        },
        postprocess_setup_digest: "",
        updated_at: null,
        source: "user",
        saved: false,
      })
    : null;
  return {
    meshDraft,
    flowDraft,
    ppDraft,
    sourceRunId: payload.source_run_id ?? null,
  };
}

/** Build a continuation request preserving the interrupted sequence's exact flow and post-process payloads. */
export function buildContinueFluidStartPayload(args: {
  requestId: string;
  fluidState: FluidStartState;
  savedMesh: MeshSetup | null;
  meshDraft: MeshDraft;
  faces: MeshFaces;
  meshSchema: MeshSchema;
  expectedRevision: number;
  expectedActiveVersionId: string;
}): { ok: true; payload: FluidStartRequest } | { ok: false; error: string } {
  const { fluidState, savedMesh, meshDraft, faces, meshSchema } = args;
  if (!isSourcedRecord(fluidState.requested?.flow)) {
    return {
      ok: false,
      error: "Impossibile continuare: mancano i parametri di flusso richiesti (requested.flow) nel record backend della sequenza interrotta.",
    };
  }
  const rawPp = fluidState.requested?.postprocess;
  if (rawPp !== null && rawPp !== undefined && !isSourcedRecord(rawPp)) {
    return {
      ok: false,
      error: "Impossibile continuare: i parametri di post-processo salvati (requested.postprocess) sono incompleti o illeggibili.",
    };
  }
  const effectiveMeshDraft = savedMesh && !savedMesh.stale
    ? meshDraftFrom(faces, meshSchema, savedMesh)
    : meshDraft;
  const meshBuilt = meshSetupPayload(effectiveMeshDraft, faces, meshSchema);
  return {
    ok: true,
    payload: {
      request_id: args.requestId,
      mesh_setup: {
        mapping: meshBuilt.mapping as FluidStartRequest["mesh_setup"]["mapping"],
        settings: meshBuilt.settings,
        limits: meshBuilt.limits,
        bands: meshBuilt.bands,
        location: meshBuilt.location,
      },
      flow: fluidState.requested.flow,
      ...(rawPp ? { postprocess: rawPp } : {}),
      source_run_id: fluidState.source_run_id ?? null,
      expected_revision: args.expectedRevision,
      expected_active_version_id: args.expectedActiveVersionId,
    },
  };
}

export type OriginSettingsSnapshot = Readonly<{
  runId: string;
  meshRunId: string | null;
  flow: Sourced | null;
  mesh: MeshRunDetail["setup"] | null;
  postprocess: Sourced | null;
  mappingDigestMismatch: boolean;
  blockingErrors: string[];
  warnings: string[];
  flowDraft: GenericFlowDraft | null;
  meshDraft: MeshDraft | null;
  ppDraft: PostprocessDraft | null;
}>;

/**
 * Restore all three setting groups (flow, mesh, post-process) from a selected run for Edit & Rerun.
 * Reports missing or mismatched backend data explicitly instead of silently falling back to current saved setups.
 */
export function buildOriginSettingsSnapshot(args: {
  run: GenericCfdRun;
  meshDetail: MeshRunDetail | null;
  meshLoadError?: string | null;
  faces: MeshFaces;
  meshSchema: MeshSchema;
  flowSchema: GenericCfdSchema;
  meshRuns: readonly MeshRun[];
}): OriginSettingsSnapshot {
  const { run, meshDetail, meshLoadError, faces, meshSchema, flowSchema, meshRuns } = args;
  const blockingErrors: string[] = [];
  const warnings: string[] = [];

  // 1. Flow settings & sources
  let flow: Sourced | null = null;
  let flowDraft: GenericFlowDraft | null = null;
  if (!isSourcedRecord(run.settings)) {
    blockingErrors.push(
      `Dati backend mancanti: impostazioni di flusso (settings/sources) assenti o illeggibili nella prova ${run.run_id.slice(0, 8)}.`,
    );
  } else {
    flow = run.settings;
    flowDraft = flowDraftFromRun(flowSchema, run, meshRuns);
    const promotedDefaults: string[] = [];
    for (const [name, entry] of Object.entries(flowDraft.settings)) {
      if (
        run.settings.sources?.[name] === "default"
        && name in run.settings.values
        && entry.source !== "default"
      ) {
        promotedDefaults.push(`${name}=${valueText(run.settings.values[name])}`);
      }
    }
    if (promotedDefaults.length > 0) {
      warnings.push(
        `Origine convertita da default a user per preservare i valori storici (il backend corrente rifiuta source="default" con un valore esplicito e non legge i default dal run di origine): ${promotedDefaults.join(", ")}.`,
      );
    }
  }

  // 2. Mesh mapping, settings, limits, bands, location & sources
  let mesh: MeshRunDetail["setup"] | null = null;
  let meshDraft: MeshDraft | null = null;
  let mappingDigestMismatch = false;
  if (!run.mesh_run_id) {
    blockingErrors.push(
      `Dati backend mancanti: riferimento mesh (mesh_run_id) assente nella prova ${run.run_id.slice(0, 8)}.`,
    );
  } else if (meshLoadError || !meshDetail || !meshDetail.setup) {
    blockingErrors.push(
      `Dati backend mancanti: configurazione esatta della mesh (setup.json) non disponibile per la mesh ${run.mesh_run_id.slice(0, 8)}${meshLoadError ? ` (${meshLoadError})` : ""}.`,
    );
  } else {
    const setup = meshDetail.setup;
    if (!setup.mapping || !isSourcedRecord(setup.settings) || !isSourcedRecord(setup.limits) || !isSourcedRecord(setup.bands)) {
      blockingErrors.push(
        `Dati backend incompleti: setup.json della mesh ${run.mesh_run_id.slice(0, 8)} non contiene mappatura, impostazioni, limiti e bande completi.`,
      );
    } else {
      mesh = setup;
      mappingDigestMismatch = setup.mapping.candidate_digest !== faces.candidate_digest;
      const pseudoMeshSetup: MeshSetup = {
        mapping: setup.mapping,
        settings: setup.settings,
        limits: setup.limits,
        bands: setup.bands,
        location: setup.location ?? { point: null, source: "default" },
        candidate_digest: setup.mapping.candidate_digest,
        setup_digest: meshDetail.setup_digest ?? "",
        updated_at: "",
        source: meshDetail.source ?? "unknown",
        stale: false,
        stale_reason: null,
      };
      meshDraft = meshDraftFrom(faces, meshSchema, pseudoMeshSetup);
      if (mappingDigestMismatch) {
        warnings.push(
          `La geometria attuale (${short(faces.candidate_digest)}) è diversa da quella della prova ${run.run_id.slice(0, 8)} (${short(setup.mapping.candidate_digest)}): impostazioni, limiti, bande, punto interno e nomi patch sono stati caricati; verifica e rimappa le facce sulla geometria attuale prima di avviare.`,
        );
      }
      const rawDisabled = setup.settings.disabled_checks;
      if (Array.isArray(rawDisabled) && rawDisabled.length > 0) {
        warnings.push(`Controlli mesh disabilitati nella prova di origine: ${rawDisabled.join(", ")}.`);
      }
    }
  }

  // 3. Post-process 3D settings & sources
  let postprocess: Sourced | null = null;
  let ppDraft: PostprocessDraft | null = null;
  if (!isSourcedRecord(run.postprocess_settings)) {
    blockingErrors.push(
      `Dati backend mancanti: impostazioni esatte di post-processo 3D (postprocess_settings) assenti nella prova ${run.run_id.slice(0, 8)}.`,
    );
  } else {
    postprocess = run.postprocess_settings;
    ppDraft = postprocessDraftFrom({
      component_id: run.component_id,
      settings: {
        values: {
          surfaces_enabled: typeof postprocess.values.surfaces_enabled === "boolean"
            ? postprocess.values.surfaces_enabled
            : true,
          cutting_planes: Array.isArray(postprocess.values.cutting_planes)
            ? (postprocess.values.cutting_planes as GenericCfdPostprocessSetup["settings"]["values"]["cutting_planes"])
            : [],
        },
        sources: postprocess.sources,
      },
      postprocess_setup_digest: run.postprocess_setup_digest ?? "",
      updated_at: null,
      source: run.source ?? "unknown",
      saved: true,
    });
  }

  return {
    runId: run.run_id,
    meshRunId: run.mesh_run_id ?? null,
    flow,
    mesh,
    postprocess,
    mappingDigestMismatch,
    blockingErrors,
    warnings,
    flowDraft,
    meshDraft,
    ppDraft,
  };
}

/** Whether DesignPartView should show generic CFD 3D results (honors explicit compare IDs even when pipe runs exist). */
export function shouldShowGenericResults(args: {
  pipeRunCount: number;
  genericRuns: readonly GenericCfdRun[];
  resultsKind: "pipe" | "generic" | null;
  compareGenericIds?: readonly string[] | null;
}): boolean {
  if (args.genericRuns.length === 0) return false;
  if (args.resultsKind === "generic") return true;
  if (args.resultsKind === "pipe") return false;
  if (args.pipeRunCount === 0) return true;
  if (args.compareGenericIds && args.compareGenericIds.length > 0) {
    const ids = new Set(args.genericRuns.map((r) => r.run_id));
    if (args.compareGenericIds.some((id) => ids.has(id))) return true;
  }
  return false;
}

export function formatMeshMappingSummary(mapping: MeshSetup["mapping"] | null | undefined): string[] {
  if (!mapping) return [];
  const roles: MeshRole[] = ["inlet", "outlet", "enclosure_wall", "solid_wall"];
  const lines = [
    `enclosure_id: ${mapping.enclosure_id}`,
    `solid_id: ${mapping.solid_id ?? "nessuno"}`,
  ];
  for (const role of roles) {
    const entry = mapping[role];
    if (entry) {
      lines.push(`${role} (${entry.name}): ${entry.faces.join(", ") || "nessuna faccia"}`);
    }
  }
  return lines;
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

export type IncompatibleFieldRange = Readonly<{ min: number; max: number; unit: string }>;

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
      rangeA?: IncompatibleFieldRange | null;
      rangeB?: IncompatibleFieldRange | null;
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
  unitA: string | null;
  valueB: string | null;
  unitB: string | null;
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
  const surfacesKey = (field: AvailableGenericField) =>
    field.surfaces.map((s) => `${s.kind}:${s.name}`).sort().join(",");
  const sameSurfaceCoverage = Boolean(availA && availB && surfacesKey(availA) === surfacesKey(availB));
  const pressureDropKindA = runA.observables?.pressure_drop_kind ?? null;
  const pressureDropKindB = runB.observables?.pressure_drop_kind ?? null;
  const pressureBasisDiff = pressureDropKindA !== pressureDropKindB;

  const rangeOf = (avail: AvailableGenericField | null, key: GenericFieldKey, rho: number | null): IncompatibleFieldRange | null => {
    if (!avail || !hasField(avail, key)) return null;
    const range = genericFieldRange(avail, key, rho);
    if (!range) return null;
    const conv = convertGenericFieldValue(key, 0, rho);
    return { min: range.min, max: range.max, unit: conv.unit };
  };

  const fieldStatuses = {} as Record<GenericFieldKey, FieldCompareStatus>;
  for (const key of GENERIC_FIELD_ORDER) {
    const label = GENERIC_FIELD_LABELS[key];
    const rangeA = rangeOf(availA, key, rhoA);
    const rangeB = rangeOf(availB, key, rhoB);
    if (!availA || !availB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: "Campo 3D non disponibile su entrambe le prove (nessuna interpolazione).",
        rangeA,
        rangeB,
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
        rangeA,
        rangeB,
      };
      continue;
    }
    const convA = convertGenericFieldValue(key, 0, rhoA);
    const convB = convertGenericFieldValue(key, 0, rhoB);
    if (!sameGeometry) {
      const why = !runA.candidate_digest || !runB.candidate_digest
        ? "Geometria non disponibile per entrambe le prove: scala comune rifiutata."
        : `Geometrie diverse (${short(runA.candidate_digest)} vs ${short(runB.candidate_digest)}): scala comune rifiutata senza interpolazione.`;
      fieldStatuses[key] = { compatible: false, field: key, label, reason: why, rangeA, rangeB };
      continue;
    }
    if (!sameSolver) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: `Modalità solutore diverse (${runA.solver_mode} vs ${runB.solver_mode}): significato fisico del campo non garantito equivalente.`,
        rangeA,
        rangeB,
      };
      continue;
    }
    if (!samePp) {
      const why = !ppA || !ppB
        ? "Copertura post-processo 3D sconosciuta su una o entrambe le prove: scala comune rifiutata."
        : `Copertura post-processo 3D diversa (${short(ppA)} vs ${short(ppB)}): campionamenti indipendenti non confrontabili su scala comune.`;
      fieldStatuses[key] = { compatible: false, field: key, label, reason: why, rangeA, rangeB };
      continue;
    }
    if (!sameSurfaceCoverage) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: "Superfici o piani di taglio esportati diversi tra le due prove: scala comune rifiutata.",
        rangeA,
        rangeB,
      };
      continue;
    }
    if ((key === "p" || key === "p_rgh") && pressureBasisDiff && pressureDropKindA && pressureDropKindB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: `Significato pressione diverso (${pressureDropKindA} vs ${pressureDropKindB}): scala comune rifiutata.`,
        rangeA,
        rangeB,
      };
      continue;
    }
    if (convA.unit !== convB.unit) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: `Unità incompatibili (${convA.unit || "n/d"} vs ${convB.unit || "n/d"}): verificare rho_ref.`,
        rangeA,
        rangeB,
      };
      continue;
    }
    if (!rangeA || !rangeB) {
      fieldStatuses[key] = {
        compatible: false,
        field: key,
        label,
        reason: "Intervallo numerico non disponibile per una delle due prove.",
        rangeA,
        rangeB,
      };
      continue;
    }
    const notes: string[] = [];
    if (!sameMesh) notes.push("griglie diverse: nessuna differenza puntuale né interpolazione");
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

  // Scalar observables: align strictly when key, solver meaning, unit, and operating basis match.
  const hasBodyA = runA.coverage?.scope?.domain?.internal_body !== false;
  const hasBodyB = runB.coverage?.scope?.domain?.internal_body !== false;
  const rowsA = new Map(observableRows(runA.observables, runA.solver_mode, hasBodyA).map((r) => [r.key, r]));
  const rowsB = new Map(observableRows(runB.observables, runB.solver_mode, hasBodyB).map((r) => [r.key, r]));
  const allKeys = [...new Set([...rowsA.keys(), ...rowsB.keys()])];
  const compatibleObservables: ObservableCompareRow[] = [];
  const incompatibleObservables: IncompatibleObservableRow[] = [];
  const dragBasisDiff =
    (runA.observables?.solid_drag_basis ?? null) !== (runB.observables?.solid_drag_basis ?? null);

  for (const key of allKeys) {
    const a = rowsA.get(key);
    const b = rowsB.get(key);
    if (!a || !b) {
      incompatibleObservables.push({
        key,
        label: (a ?? b)!.label,
        valueA: a?.value || null,
        unitA: a?.unit || null,
        valueB: b?.value || null,
        unitB: b?.unit || null,
        reason: `Presente solo in ${a ? "A" : "B"} (${a ? runA.solver_mode : runB.solver_mode}).`,
      });
      continue;
    }
    if (!a.value && !b.value) continue;
    if (!sameSolver) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value || null,
        unitA: a.unit || null,
        valueB: b.value || null,
        unitB: b.unit || null,
        reason: `Modalità solutore diverse (${runA.solver_mode} vs ${runB.solver_mode}).`,
      });
      continue;
    }
    if (a.unit !== b.unit) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value || null,
        unitA: a.unit || null,
        valueB: b.value || null,
        unitB: b.unit || null,
        reason: `Unità o applicabilità diverse (${a.unit || "n/a"} vs ${b.unit || "n/a"}).`,
      });
      continue;
    }
    if (key === "pressure_drop_pa" && pressureBasisDiff) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value || null,
        unitA: a.unit || null,
        valueB: b.value || null,
        unitB: b.unit || null,
        reason: `Base pressione diversa (${pressureDropKindA ?? "n/d"} vs ${pressureDropKindB ?? "n/d"}).`,
      });
      continue;
    }
    if (key === "solid_drag_force_n" && dragBasisDiff) {
      incompatibleObservables.push({
        key,
        label: a.label,
        valueA: a.value || null,
        unitA: a.unit || null,
        valueB: b.value || null,
        unitB: b.unit || null,
        reason: `Base forza diversa (${runA.observables?.solid_drag_basis ?? "n/d"} vs ${runB.observables?.solid_drag_basis ?? "n/d"}).`,
      });
      continue;
    }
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
