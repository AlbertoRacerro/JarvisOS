// Spec 504: Pure state, validation, payload, and formatting helpers for particle tracks, light rays, and exposure.
import type {
  GenericCfdRun,
  LightBeam,
  LightHistoryRun,
  LightHistorySchema,
  LightHistorySetup,
  MeshSetup,
  Sourced,
} from "../api/designProject";
import { valueText, type DraftValue } from "./cfdMeshSetup";

export const SINGLE_PHASE_SOLVERS = new Set(["simpleFoam", "buoyantBoussinesqSimpleFoam"]);

export const LIGHT_STALE_REASON_TEXT: Readonly<Record<string, string>> = {
  geometry_missing: "no geometry is attached now",
  geometry_unreadable: "the attached geometry cannot be read now",
  geometry_changed: "the attached geometry changed",
  mesh_setup_missing: "no mesh setup is saved now",
  mesh_setup_changed: "the mesh setup was saved again",
  mesh_run_missing: "the referenced mesh run is missing",
  mesh_run_not_meshed: "the referenced mesh run is not finished",
  mesh_run_stale: "the referenced mesh run is stale",
  flow_setup_missing: "no generic CFD flow setup is saved now",
  flow_setup_changed: "the generic CFD flow setup changed",
  flow_run_missing: "the referenced flow run is missing",
  flow_run_stale: "the referenced flow run is stale",
  flow_run_changed: "light history setup now references a different flow run",
  mesh_run_changed: "light history setup now references a different mesh run",
  velocity_changed: "the flow velocity field U changed",
  setup_missing: "no light history setup is saved now",
  tracks_setup_changed: "tracker settings changed",
  light_setup_changed: "light settings changed",
  exposure_setup_changed: "dark threshold changed",
  algorithm_changed: "algorithm version changed",
};

export type LightBeamDraft = {
  directionText: string;
  fluxText: string;
};

export const LIGHT_LIMIT_KEYS = ["cell_limit", "wall_seconds", "memory_bytes", "disk_bytes", "output_bytes"] as const;

export type LightHistoryDraft = {
  flowRunId: string;
  seedsText: string;
  seedsSource: string;
  nSubCycle: DraftValue;
  lifeTime: DraftValue;
  interpolationScheme: DraftValue;
  windowPatches: string[];
  windowPatchesSource: string;
  beams: LightBeamDraft[];
  beamsSource: string;
  absorptionK: DraftValue;
  darkThreshold: DraftValue;
  limits: Record<string, DraftValue>;
};

/** Finished, converged, non-stale single-phase Spec 491 flow runs with an authenticated U digest. */
export function eligibleFlowRunsForLight(runs: readonly GenericCfdRun[]): GenericCfdRun[] {
  return runs.filter(
    (run) =>
      run.state === "finished" &&
      run.status === "finished" &&
      run.residual_converged === true &&
      SINGLE_PHASE_SOLVERS.has(run.solver_mode) &&
      !run.stale &&
      !!run.velocity?.sha256,
  );
}

/** Patch options mapped by the current mesh setup or selected flow run, flagging solid_wall as opaque. */
export function mappedPatchesForLight(
  flowRun: GenericCfdRun | undefined,
  meshSetup: MeshSetup | null,
  savedSetup: LightHistorySetup | null,
): { role: string; name: string; opaque: boolean }[] {
  if (flowRun?.patches && Object.keys(flowRun.patches).length) {
    return Object.entries(flowRun.patches).map(([role, name]) => ({
      role,
      name,
      opaque: role === "solid_wall",
    }));
  }
  if (savedSetup?.patches && Object.keys(savedSetup.patches).length) {
    return Object.entries(savedSetup.patches).map(([role, name]) => ({
      role,
      name,
      opaque: role === "solid_wall",
    }));
  }
  if (meshSetup?.mapping) {
    const out: { role: string; name: string; opaque: boolean }[] = [];
    for (const role of ["inlet", "outlet", "enclosure_wall", "solid_wall"] as const) {
      const entry = meshSetup.mapping[role];
      if (entry?.name) out.push({ role, name: entry.name, opaque: role === "solid_wall" });
    }
    return out;
  }
  return [];
}

function formatSeedsText(seeds: unknown): string {
  if (!Array.isArray(seeds) || !seeds.length) return "";
  return seeds
    .map((pt) => (Array.isArray(pt) ? pt.map((v) => String(v)).join(", ") : String(pt)))
    .join("\n");
}

export function parseSeedsText(text: string): number[][] | null {
  const lines = text
    .split(/\n|;/)
    .map((line) => line.trim())
    .filter(Boolean);
  if (!lines.length) return [];
  const out: number[][] = [];
  for (const line of lines) {
    const parts = line.split(/[\s,]+/).filter(Boolean);
    if (parts.length !== 3) return null;
    const nums = parts.map((p) => Number(p));
    if (nums.some((n) => !Number.isFinite(n))) return null;
    out.push(nums);
  }
  return out;
}

export function parseVector3Text(text: string): [number, number, number] | null {
  const parts = text.split(/[\s,]+/).map((p) => p.trim()).filter(Boolean);
  if (parts.length !== 3) return null;
  const nums = parts.map((p) => Number(p));
  if (nums.some((n) => !Number.isFinite(n))) return null;
  return [nums[0], nums[1], nums[2]];
}

function sourcedEntry(part: Sourced | null | undefined, name: string): DraftValue {
  const source = part?.sources?.[name] ?? "default";
  const explicit = part !== null && part !== undefined && name in part.values && source !== "default";
  return {
    text: explicit ? valueText(part.values[name]) : "",
    source: explicit ? source : "default",
  };
}

export function lightDraftFrom(
  saved: LightHistorySetup | null,
  flowRuns: readonly GenericCfdRun[],
): LightHistoryDraft {
  const eligible = eligibleFlowRunsForLight(flowRuns);
  const flowRunId = saved?.flow_run_id ?? eligible[0]?.run_id ?? "";
  const tracks = saved?.settings.tracks;
  const light = saved?.settings.light;
  const exposure = saved?.settings.exposure;
  const limits = saved?.settings.limits;

  const rawBeams = Array.isArray(light?.values?.beams) ? (light?.values?.beams as LightBeam[]) : [];
  const beams: LightBeamDraft[] = rawBeams.length
    ? rawBeams.map((b) => ({
        directionText: Array.isArray(b.direction) ? b.direction.join(", ") : "",
        fluxText: b.flux_w_m2 != null ? String(b.flux_w_m2) : "",
      }))
    : [{ directionText: "1, 0, 0", fluxText: "" }];

  const windowPatches = Array.isArray(light?.values?.window_patches)
    ? (light?.values?.window_patches as string[])
    : [];

  const limitKeys = new Set<string>(LIGHT_LIMIT_KEYS);
  if (limits?.values) {
    for (const k of Object.keys(limits.values)) limitKeys.add(k);
  }
  const draftLimits: Record<string, DraftValue> = {};
  for (const k of limitKeys) {
    draftLimits[k] = sourcedEntry(limits, k);
  }

  return {
    flowRunId,
    seedsText: formatSeedsText(tracks?.values?.seeds),
    seedsSource: tracks?.sources?.seeds ?? "default",
    nSubCycle: sourcedEntry(tracks, "nSubCycle"),
    lifeTime: sourcedEntry(tracks, "lifeTime"),
    interpolationScheme: sourcedEntry(tracks, "interpolationScheme"),
    windowPatches,
    windowPatchesSource: light?.sources?.window_patches ?? "default",
    beams,
    beamsSource: light?.sources?.beams ?? "default",
    absorptionK: sourcedEntry(light, "absorption_coefficient_1_m"),
    darkThreshold: sourcedEntry(exposure, "dark_threshold_w_m2"),
    limits: draftLimits,
  };
}

export function lightDraftFromRun(
  run: LightHistoryRun,
  flowRuns: readonly GenericCfdRun[],
): LightHistoryDraft {
  const eligible = eligibleFlowRunsForLight(flowRuns);
  const flowRunId = eligible.some((r) => r.run_id === run.flow_run_id)
    ? run.flow_run_id
    : eligible[0]?.run_id ?? run.flow_run_id;
  const fakeSetup: LightHistorySetup = {
    component_id: run.component_id,
    flow_run_id: flowRunId,
    mesh_run_id: run.mesh_run_id,
    patches: run.patches ?? {},
    settings: run.settings,
    setup_digest: run.setup_digest,
    tracks_digest: run.tracks_digest,
    light_digest: run.light_digest,
    exposure_digest: run.exposure_digest,
    candidate_digest: run.candidate_digest,
    mesh_setup_digest: run.mesh_setup_digest,
    flow_setup_digest: run.flow_setup_digest,
    velocity: { ...run.velocity, polymesh_sha256: {} },
    updated_at: run.queued_at,
    source: run.source,
    stale: run.stale,
    stale_reasons: run.stale_reasons,
  };
  return lightDraftFrom(fakeSetup, flowRuns);
}

export function lightDraftProblems(draft: LightHistoryDraft): string[] {
  const problems: string[] = [];
  if (!draft.flowRunId.trim()) {
    problems.push("Select a finished, converged single-phase flow run first.");
  }
  const seeds = parseSeedsText(draft.seedsText);
  if (seeds === null) {
    problems.push("Each seed line must have 3 finite coordinates (x, y, z in m).");
  } else if (seeds.length === 0) {
    problems.push("Enter at least 1 seed point inside the fluid.");
  }
  const hasLightInput =
    draft.windowPatches.length > 0 ||
    draft.absorptionK.text.trim() !== "" ||
    draft.beams.some((b) => b.fluxText.trim() !== "");
  if (hasLightInput) {
    if (!draft.windowPatches.length) problems.push("Select at least one window patch for light.");
    if (draft.absorptionK.text.trim() === "") problems.push("Enter absorption_coefficient_1_m (0 to 10000 1/m).");
    for (let i = 0; i < draft.beams.length; i++) {
      const b = draft.beams[i];
      if (!parseVector3Text(b.directionText)) problems.push(`Beam ${i + 1}: direction must be 3 finite numbers.`);
      const flux = Number(b.fluxText);
      if (b.fluxText.trim() === "" || !Number.isFinite(flux) || flux <= 0) {
        problems.push(`Beam ${i + 1}: flux_w_m2 must be > 0.`);
      }
    }
  }
  return problems;
}

export function lightSetupPayload(
  draft: LightHistoryDraft,
  schema: LightHistorySchema,
): { flow_run_id: string; tracks: Sourced; light: Sourced; exposure: Sourced; limits: Sourced } {
  const tVals: Record<string, unknown> = {};
  const tSrcs: Record<string, string> = {};
  const seeds = parseSeedsText(draft.seedsText);
  if (seeds && seeds.length) {
    tVals.seeds = seeds;
    tSrcs.seeds = draft.seedsSource === "default" ? "user" : draft.seedsSource;
  }
  if (draft.nSubCycle.source !== "default" && draft.nSubCycle.text.trim() !== "") {
    const n = Number(draft.nSubCycle.text);
    tVals.nSubCycle = Number.isInteger(n) ? n : draft.nSubCycle.text;
    tSrcs.nSubCycle = draft.nSubCycle.source;
  }
  if (draft.lifeTime.source !== "default" && draft.lifeTime.text.trim() !== "") {
    const n = Number(draft.lifeTime.text);
    tVals.lifeTime = Number.isInteger(n) ? n : draft.lifeTime.text;
    tSrcs.lifeTime = draft.lifeTime.source;
  }
  if (draft.interpolationScheme.source !== "default" && draft.interpolationScheme.text.trim() !== "") {
    tVals.interpolationScheme = draft.interpolationScheme.text.trim();
    tSrcs.interpolationScheme = draft.interpolationScheme.source;
  }

  const lVals: Record<string, unknown> = {};
  const lSrcs: Record<string, string> = {};
  const hasLightInput =
    draft.windowPatches.length > 0 ||
    draft.absorptionK.text.trim() !== "" ||
    draft.beams.some((b) => b.fluxText.trim() !== "");
  if (hasLightInput) {
    lVals.window_patches = [...draft.windowPatches];
    lSrcs.window_patches = draft.windowPatchesSource === "default" ? "user" : draft.windowPatchesSource;
    lVals.beams = draft.beams.map((b) => ({
      direction: parseVector3Text(b.directionText) ?? [0, 0, 0],
      flux_w_m2: Number(b.fluxText),
    }));
    lSrcs.beams = draft.beamsSource === "default" ? "user" : draft.beamsSource;
    if (draft.absorptionK.text.trim() !== "") {
      lVals.absorption_coefficient_1_m = Number(draft.absorptionK.text);
      lSrcs.absorption_coefficient_1_m =
        draft.absorptionK.source === "default" ? "user" : draft.absorptionK.source;
    }
  }

  const eVals: Record<string, unknown> = {};
  const eSrcs: Record<string, string> = {};
  if (draft.darkThreshold.text.trim() !== "") {
    eVals.dark_threshold_w_m2 = Number(draft.darkThreshold.text);
    eSrcs.dark_threshold_w_m2 = draft.darkThreshold.source === "default" ? "user" : draft.darkThreshold.source;
  }

  const limVals: Record<string, unknown> = {};
  const limSrcs: Record<string, string> = {};
  for (const [key, entry] of Object.entries(draft.limits)) {
    if (entry.source !== "default" && entry.text.trim() !== "") {
      const n = Number(entry.text);
      limVals[key] = Number.isFinite(n) ? n : entry.text.trim();
      limSrcs[key] = entry.source;
    }
  }

  void schema;
  return {
    flow_run_id: draft.flowRunId.trim(),
    tracks: { values: tVals, sources: tSrcs },
    light: { values: lVals, sources: lSrcs },
    exposure: { values: eVals, sources: eSrcs },
    limits: { values: limVals, sources: limSrcs },
  };
}

export function lightDraftDiffers(
  draft: LightHistoryDraft,
  savedDraft: LightHistoryDraft,
  schema: LightHistorySchema,
): boolean {
  return (
    JSON.stringify(lightSetupPayload(draft, schema)) !==
    JSON.stringify(lightSetupPayload(savedDraft, schema))
  );
}

export function lightRunBlocked(saved: LightHistorySetup | null, dirty: boolean, live: boolean): string | null {
  if (!saved) return "Save a light history setup first.";
  if (saved.stale) return "The saved light history setup is stale; select a current flow run and save.";
  if (dirty) return "Unsaved changes: save or discard edits before running.";
  if (live) return "A CFD or light history run is already active.";
  return null;
}

export function hasLightChatAttribution(saved: LightHistorySetup | null): boolean {
  if (!saved) return false;
  if (saved.source === "agent") return true;
  for (const part of [saved.settings.tracks, saved.settings.light, saved.settings.exposure, saved.settings.limits]) {
    if (part && Object.values(part.sources ?? {}).some((src) => src === "chat")) return true;
  }
  return false;
}

export function formatLightStaleReasons(reasons: readonly string[] | undefined): string {
  if (!reasons?.length) return "stale";
  return reasons.map((reason) => LIGHT_STALE_REASON_TEXT[reason] ?? reason).join("; ");
}
