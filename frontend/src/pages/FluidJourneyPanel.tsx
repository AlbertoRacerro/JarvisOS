import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  getComponentCfdRunEvents,
  getComponentFluidStart,
  getComponentGenericCfdPostprocessSchema,
  getComponentGenericCfdPostprocessSetup,
  getComponentGenericCfdRunEvents,
  getComponentGenericCfdSchema,
  getComponentGenericCfdSetup,
  getComponentMeshFaces,
  getComponentMeshRun,
  getComponentMeshSchema,
  getComponentMeshSetup,
  listComponentGenericCfdRuns,
  listComponentMeshRuns,
  repostprocessComponentGenericCfdRun,
  setComponentGenericCfdPostprocessSetup,
  startComponentFluid,
  stopComponentFluid,
  type DesignComponent,
  type FluidStartRequest,
  type FluidStartState,
  type GenericCfdPostprocessSchema,
  type GenericCfdPostprocessSetup,
  type GenericCfdRun,
  type GenericCfdSchema,
  type GenericCfdSetup,
  type MeshFaces,
  type MeshRole,
  type MeshRun,
  type MeshRunDetail,
  type MeshSchema,
  type MeshSetup,
  type Sourced,
} from "../api/designProject";
import { Empty } from "../components/design/DesignStatus";
import { readableProse } from "../components/design/designText";
import NumericInput from "../components/ui/NumericInput";
import { duration, follow as foldFollow, noFollow, progress as steadyProgress, timeLeft as steadyTimeLeft, type Follow } from "../components/space3d/fluidRunLogic";
import { SettingSectionTable } from "./CfdGenericFlowPanel";
import {
  DOMAIN_UNKNOWN_REASON,
  NO_INTERNAL_BODY_REASON,
  SOLID_WALL_SECTION,
  draftFrom as flowDraftFrom,
  draftFromRun as flowDraftFromRun,
  editSetting,
  effectiveValues,
  formatObservableValue,
  isothermalWallConflict,
  postprocessDraftDiffers,
  postprocessDraftFrom,
  postprocessDraftProblems,
  postprocessPayload,
  resetSetting,
  schemaForSetup,
  sectionsForSolver,
  type GenericFlowDraft,
  type PostprocessDraft,
} from "./cfdGenericFlowSetup";
import {
  NO_INTERNAL_BODY_LABEL,
  ROLE_LABELS,
  activeRoles,
  draftFrom as meshDraftFrom,
  draftProblems as meshDraftProblems,
  faceLabel,
  refusalOf,
  rolesFor,
  swapParts,
  valueText,
  type MeshDraft,
  type Refusal,
} from "./cfdMeshSetup";
import { applyEvents, emptyConsole, type ConsoleState } from "./cfdRunConsole";
import {
  RESIDUAL_TARGET_INAPPLICABLE_REASON,
  buildContinueFluidStartPayload,
  buildFluidStartPayload,
  buildOriginSettingsSnapshot,
  clearPendingFluidStart,
  fluidPayloadFingerprint,
  fluidMeshDomain,
  fluidPendingStorageKey,
  fluidStageLabel,
  fluidStopCapabilities,
  formatMeshMappingSummary,
  formatResampleRunLabel,
  isDefinitiveStartRefusal,
  isResidualTargetApplicable,
  readPendingFluidStart,
  resolveFluidRequestId,
  resolveResampleTarget,
  restoreDraftsFromPendingPayload,
  transientTimeLeft,
  writePendingFluidStart,
  type OriginSettingsSnapshot,
  type PendingFluidStart,
  type StorageLike,
  type TransientProgressPoint,
} from "./fluidJourney";
import { shortDigest } from "./studyTemplateForm";
import "./fluidJourney.css";

type Props = Readonly<{
  projectId: string;
  versionId: string;
  component: DesignComponent;
  runs: readonly GenericCfdRun[];
  selectedRunId?: string | null;
  editRun: GenericCfdRun | null;
  onEditRunConsumed(): void;
  onSaved(): Promise<void>;
  onGenericRunsChange(runs: GenericCfdRun[]): void;
  onCompareGeneric(ids: string[]): void;
  onOpenNode(node: "Geometry" | "Mesh" | "Physics"): void;
}>;

const POLL_MS = 1500;
const TABLE_SCROLL = { overflowX: "auto", overflowWrap: "normal" } as const;
const getSessionStorage = (): StorageLike | null => {
  try {
    return typeof window !== "undefined" && window.sessionStorage ? window.sessionStorage : null;
  } catch {
    return null;
  }
};
const formatSourcedValue = (value: unknown): string => {
  if (Array.isArray(value) && value.some((item) => item && typeof item === "object")) {
    return value
      .map((item) => {
        if (item && typeof item === "object" && "name" in item && "point_m" in item && "normal" in item) {
          const plane = item as { name: unknown; point_m: unknown; normal: unknown };
          return `${String(plane.name)} (p=${valueText(plane.point_m)}, n=${valueText(plane.normal)})`;
        }
        return JSON.stringify(item);
      })
      .join("; ");
  }
  return value && typeof value === "object" && !Array.isArray(value)
    ? JSON.stringify(value)
    : valueText(value);
};
const formatSourcedList = (part: Sourced | null | undefined): string => {
  if (!part || !part.values || typeof part.values !== "object") return "";
  return Object.entries(part.values)
    .map(([k, v]) => `${k}=${formatSourcedValue(v)} (${part.sources?.[k] ?? "default"})`)
    .join(", ");
};
const nextPlaneName = (planes: readonly { name: string }[]): string => {
  const used = new Set(planes.map((plane) => plane.name.trim()));
  let idx = 1;
  while (used.has(`slice_${idx}`)) idx += 1;
  return `slice_${idx}`;
};

export default function FluidJourneyPanel({
  projectId,
  versionId,
  component,
  runs,
  selectedRunId,
  editRun,
  onEditRunConsumed,
  onSaved,
  onGenericRunsChange,
  onCompareGeneric,
  onOpenNode,
}: Props) {
  const componentId = component.id;
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const onEditRunConsumedRef = useRef(onEditRunConsumed);
  onEditRunConsumedRef.current = onEditRunConsumed;
  const onSavedRef = useRef(onSaved);
  onSavedRef.current = onSaved;
  const onGenericRunsChangeRef = useRef(onGenericRunsChange);
  onGenericRunsChangeRef.current = onGenericRunsChange;
  const onCompareGenericRef = useRef(onCompareGeneric);
  onCompareGenericRef.current = onCompareGeneric;

  // Loaded schemas & setups
  const [faces, setFaces] = useState<MeshFaces | null>(null);
  const [meshSchema, setMeshSchema] = useState<MeshSchema | null>(null);
  const [savedMesh, setSavedMesh] = useState<MeshSetup | null>(null);
  const [meshDraft, setMeshDraft] = useState<MeshDraft | null>(null);
  const [meshRuns, setMeshRuns] = useState<MeshRun[]>([]);
  const meshRunsRef = useRef<MeshRun[]>(meshRuns);
  meshRunsRef.current = meshRuns;

  const [rawFlowSchema, setRawFlowSchema] = useState<GenericCfdSchema | null>(null);
  const [savedFlow, setSavedFlow] = useState<GenericCfdSetup | null>(null);
  const [flowDraft, setFlowDraft] = useState<GenericFlowDraft | null>(null);
  // Backend recorded_defaults applies only when the target solver_mode matches the saved setup's solver_mode.
  const draftSolverMode = flowDraft?.settings?.solver_mode;
  const flowSchema = useMemo(() => {
    if (!rawFlowSchema) return null;
    if (!savedFlow) return rawFlowSchema;
    const savedMode = savedFlow.settings?.values?.solver_mode;
    const activeMode = draftSolverMode && draftSolverMode.source !== "default" && draftSolverMode.text.trim()
      ? draftSolverMode.text.trim()
      : rawFlowSchema.settings?.solver_mode?.default;
    return activeMode === savedMode ? schemaForSetup(rawFlowSchema, savedFlow) : rawFlowSchema;
  }, [rawFlowSchema, savedFlow, draftSolverMode]);

  const [ppSchema, setPpSchema] = useState<GenericCfdPostprocessSchema | null>(null);
  const [savedPp, setSavedPp] = useState<GenericCfdPostprocessSetup | null>(null);
  const [ppDraft, setPpDraft] = useState<PostprocessDraft | null>(null);

  const [sourceRunId, setSourceRunId] = useState<string | null>(null);
  const [originSnapshot, setOriginSnapshot] = useState<OriginSettingsSnapshot | null>(null);
  const [originLoading, setOriginLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<Refusal | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ppBusy, setPpBusy] = useState(false);
  const [resampleOriginId, setResampleOriginId] = useState<string | null>(null);
  const [explicitResampleTargetId, setExplicitResampleTargetId] = useState<string | undefined>(undefined);
  const selectedRunIdRef = useRef<string | null>(selectedRunId ?? null);
  selectedRunIdRef.current = selectedRunId ?? null;
  const prevSelectedRunIdRef = useRef<string | null>(selectedRunId ?? null);
  useEffect(() => {
    const next = selectedRunId ?? null;
    if (prevSelectedRunIdRef.current !== next) {
      prevSelectedRunIdRef.current = next;
      setResampleOriginId(null);
      setExplicitResampleTargetId(undefined);
    }
  }, [selectedRunId]);

  // Coordinated start state + idempotent request tracking (persisted across reloads/remounts)
  const storageKey = useMemo(
    () => fluidPendingStorageKey(projectId, versionId, componentId),
    [projectId, versionId, componentId],
  );
  const [fluidState, setFluidState] = useState<FluidStartState | null>(null);
  const [pendingStart, setPendingStart] = useState<PendingFluidStart | null>(null);
  const pendingRequestRef = useRef<{ requestId: string; fingerprint: string } | null>(null);
  const completedRequestRef = useRef<string | null>(null);
  const inFlightRef = useRef(false);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const savePending = useCallback((next: PendingFluidStart) => {
    pendingRequestRef.current = { requestId: next.requestId, fingerprint: next.fingerprint };
    setPendingStart(next);
    writePendingFluidStart(getSessionStorage(), storageKey, next);
  }, [storageKey]);

  const clearPending = useCallback(() => {
    pendingRequestRef.current = null;
    setPendingStart(null);
    clearPendingFluidStart(getSessionStorage(), storageKey);
  }, [storageKey]);

  // Live telemetry (steady residual history + transient progress points + logs)
  const [flowFollow, setFlowFollow] = useState<Follow>(() => noFollow(null));
  const [flowConsole, setFlowConsole] = useState<ConsoleState>(() => emptyConsole(null));
  const [transientPts, setTransientPts] = useState<TransientProgressPoint[]>([]);
  const [meshLines, setMeshLines] = useState<string[]>([]);
  const flowCursorRef = useRef(0);
  const meshCursorRef = useRef(0);

  // Initial load
  const loadAll = useCallback(async () => {
    setLoadError(null);
    const storedPending = readPendingFluidStart(getSessionStorage(), storageKey);
    try {
      const [
        loadedFaces,
        loadedMeshSchema,
        loadedMeshSetup,
        loadedMeshRuns,
        loadedFlowSchema,
        loadedFlowSetup,
        loadedPpSchema,
        loadedPpSetup,
        pendingFluidCheck,
        loadedFluidState,
        loadedGenericRuns,
      ] = await Promise.all([
        getComponentMeshFaces(projectId, versionId, componentId),
        getComponentMeshSchema(projectId, versionId, componentId),
        getComponentMeshSetup(projectId, versionId, componentId),
        listComponentMeshRuns(projectId, versionId, componentId),
        getComponentGenericCfdSchema(projectId, versionId, componentId),
        getComponentGenericCfdSetup(projectId, versionId, componentId),
        getComponentGenericCfdPostprocessSchema(projectId, versionId, componentId).catch(() => null),
        getComponentGenericCfdPostprocessSetup(projectId, versionId, componentId).catch(() => null),
        storedPending
          ? getComponentFluidStart(projectId, versionId, componentId, storedPending.requestId)
              .then((state) => ({ ok: true as const, state }))
              .catch(() => ({ ok: false as const, state: null }))
          : Promise.resolve({ ok: true as const, state: null }),
        getComponentFluidStart(projectId, versionId, componentId).catch(() => null),
        listComponentGenericCfdRuns(projectId, versionId, componentId).catch(() => [] as GenericCfdRun[]),
      ]);
      if (!alive.current) return;
      setFaces(loadedFaces);
      setMeshSchema(loadedMeshSchema);
      setSavedMesh(loadedMeshSetup);
      setMeshRuns(loadedMeshRuns);
      setRawFlowSchema(loadedFlowSchema);
      setSavedFlow(loadedFlowSetup);
      const effectiveSchema = schemaForSetup(loadedFlowSchema, loadedFlowSetup);
      setPpSchema(loadedPpSchema);
      setSavedPp(loadedPpSetup);

      let nextMeshDraft = meshDraftFrom(loadedFaces, loadedMeshSchema, loadedMeshSetup);
      let nextFlowDraft = flowDraftFrom(effectiveSchema, loadedFlowSetup, loadedMeshRuns);
      let nextPpDraft = loadedPpSetup ? postprocessDraftFrom(loadedPpSetup) : null;
      let resolvedFluidState = loadedFluidState;

      if (storedPending) {
        if (pendingFluidCheck.ok && pendingFluidCheck.state) {
          resolvedFluidState = pendingFluidCheck.state;
          if (pendingFluidCheck.state.active) {
            pendingRequestRef.current = {
              requestId: storedPending.requestId,
              fingerprint: storedPending.fingerprint,
            };
            setPendingStart(storedPending);
          } else {
            clearPending();
            const terminalState = pendingFluidCheck.state;
            setNotice(
              `Richiesta precedente ${terminalState.request_id.slice(0, 12)} già ricevuta dal backend (${fluidStageLabel(terminalState)}).`,
            );
            if (
              terminalState.flow_run_id
              && terminalState.flow_state === "finished"
              && completedRequestRef.current !== terminalState.request_id
            ) {
              completedRequestRef.current = terminalState.request_id;
              onCompareGenericRef.current(
                terminalState.source_run_id
                  ? [terminalState.flow_run_id, terminalState.source_run_id]
                  : [terminalState.flow_run_id],
              );
            }
          }
        } else {
          // Response was lost and backend has not confirmed receipt yet: preserve exact pending payload & drafts.
          pendingRequestRef.current = {
            requestId: storedPending.requestId,
            fingerprint: storedPending.fingerprint,
          };
          setPendingStart(storedPending);
          const restored = restoreDraftsFromPendingPayload({
            payload: storedPending.payload,
            faces: loadedFaces,
            meshSchema: loadedMeshSchema,
            flowSchema: effectiveSchema,
            meshRuns: loadedMeshRuns,
          });
          nextMeshDraft = restored.meshDraft;
          nextFlowDraft = restored.flowDraft;
          if (restored.ppDraft) nextPpDraft = restored.ppDraft;
          if (restored.sourceRunId) setSourceRunId(restored.sourceRunId);
          setNotice(
            pendingFluidCheck.ok
              ? `Richiesta precedente ${storedPending.requestId.slice(0, 12)} non ancora confermata dal backend: i parametri inviati sono stati mantenuti. Riprova per evitare duplicati.`
              : `Impossibile verificare la richiesta precedente ${storedPending.requestId.slice(0, 12)}: i parametri inviati sono stati mantenuti per un nuovo tentativo sicuro.`,
          );
        }
      } else {
        pendingRequestRef.current = null;
        setPendingStart(null);
      }

      setMeshDraft(nextMeshDraft);
      setFlowDraft(nextFlowDraft);
      if (nextPpDraft) setPpDraft(nextPpDraft);
      setFluidState(resolvedFluidState);
      onGenericRunsChangeRef.current(loadedGenericRuns);
    } catch (cause) {
      if (alive.current) {
        setLoadError(refusalOf(cause, "Impossibile caricare i parametri della prova di flusso.").text);
      }
    }
  }, [projectId, versionId, componentId, storageKey, clearPending]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  // Apply Edit & Rerun requested from either side-by-side result card: load flow, mesh AND post-process settings.
  useEffect(() => {
    if (!editRun || !faces || !meshSchema || !rawFlowSchema) return;
    let cancelled = false;
    setOriginLoading(true);
    setActionError(null);
    const runToLoad = editRun;
    const selectedAtStart = selectedRunIdRef.current;
    const savedMode = savedFlow?.settings?.values?.solver_mode;
    const originMode = runToLoad.settings?.values?.solver_mode ?? runToLoad.solver_mode;
    // Match backend recorded_defaults: only shift defaults from savedFlow when solver_mode matches.
    const originFlowSchema = savedFlow && savedMode === originMode
      ? schemaForSetup(rawFlowSchema, savedFlow)
      : rawFlowSchema;
    const loadOrigin = async () => {
      let meshDetail: MeshRunDetail | null = null;
      let meshLoadError: string | null = null;
      if (runToLoad.mesh_run_id) {
        try {
          meshDetail = await getComponentMeshRun(projectId, versionId, componentId, runToLoad.mesh_run_id);
        } catch (cause) {
          meshLoadError = refusalOf(cause, "Lettura setup.json mesh fallita.").text;
        }
      }
      if (cancelled || !alive.current) return;
      const snapshot = buildOriginSettingsSnapshot({
        run: runToLoad,
        meshDetail,
        meshLoadError,
        faces,
        meshSchema,
        flowSchema: originFlowSchema,
        meshRuns: meshRunsRef.current,
      });
      if (snapshot.flowDraft) setFlowDraft(snapshot.flowDraft);
      if (snapshot.meshDraft) setMeshDraft(snapshot.meshDraft);
      if (snapshot.ppDraft) setPpDraft(snapshot.ppDraft);
      setSourceRunId(runToLoad.run_id);
      if (selectedRunIdRef.current === selectedAtStart) {
        setResampleOriginId(runToLoad.run_id);
        setExplicitResampleTargetId(undefined);
      }
      setOriginSnapshot(snapshot);
      if (snapshot.blockingErrors.length > 0) {
        setNotice(null);
        setActionError({
          text: `Impostazioni esatte incomplete per la prova ${runToLoad.run_id.slice(0, 8)}: ${snapshot.blockingErrors.join(" ")}`,
          faces: [],
          roles: [],
        });
      } else {
        setNotice(
          snapshot.warnings.length > 0
            ? `Impostazioni esatte caricate dalla prova ${runToLoad.run_id.slice(0, 8)} con avvisi: verifica prima di avviare.`
            : `Impostazioni esatte (flusso, mesh e post-processo 3D) caricate dalla prova ${runToLoad.run_id.slice(0, 8)}. Modifica i valori e avvia una nuova prova.`,
        );
      }
      setOriginLoading(false);
      onEditRunConsumedRef.current();
    };
    void loadOrigin();
    return () => {
      cancelled = true;
    };
  }, [editRun, faces, meshSchema, rawFlowSchema, savedFlow, projectId, versionId, componentId]);

  const refreshSavedSetups = useCallback(async () => {
    const [meshRes, flowRes, ppRes] = await Promise.allSettled([
      getComponentMeshSetup(projectId, versionId, componentId),
      getComponentGenericCfdSetup(projectId, versionId, componentId),
      getComponentGenericCfdPostprocessSetup(projectId, versionId, componentId),
    ]);
    if (!alive.current) return;
    if (meshRes.status === "fulfilled") setSavedMesh(meshRes.value);
    if (flowRes.status === "fulfilled") setSavedFlow(flowRes.value);
    if (ppRes.status === "fulfilled") setSavedPp(ppRes.value);
  }, [projectId, versionId, componentId]);

  // Poll active sequence state
  useEffect(() => {
    if (!fluidState?.active) return;
    const clock = window.setInterval(() => setNowMs(Date.now()), 1000);
    const timer = window.setInterval(async () => {
      try {
        const [nextState, nextMeshes, nextFlows] = await Promise.all([
          getComponentFluidStart(projectId, versionId, componentId, fluidState.request_id),
          listComponentMeshRuns(projectId, versionId, componentId),
          listComponentGenericCfdRuns(projectId, versionId, componentId),
        ]);
        if (!alive.current) return;
        setMeshRuns(nextMeshes);
        onGenericRunsChangeRef.current(nextFlows);
        if (nextState) {
          setFluidState(nextState);
          if (!nextState.active) {
            clearPending();
            if (completedRequestRef.current !== nextState.request_id) {
              completedRequestRef.current = nextState.request_id;
              if (nextState.flow_run_id && nextState.flow_state === "finished") {
                const pair = nextState.source_run_id
                  ? [nextState.flow_run_id, nextState.source_run_id]
                  : [nextState.flow_run_id];
                onCompareGenericRef.current(pair);
              }
              await refreshSavedSetups();
              void onSavedRef.current();
            }
          }
        }
      } catch {
        // transient poll error: keep polling while active
      }
    }, POLL_MS);
    return () => {
      window.clearInterval(clock);
      window.clearInterval(timer);
    };
  }, [fluidState?.active, fluidState?.request_id, projectId, versionId, componentId, clearPending, refreshSavedSetups]);

  // Poll mesh run events while running/inspecting
  const activeMeshRunId = fluidState?.mesh_run_id ?? null;
  useEffect(() => {
    meshCursorRef.current = 0;
    setMeshLines([]);
    if (!activeMeshRunId || !fluidState?.active || fluidState.flow_run_id) return;
    let live = true;
    const poll = async () => {
      try {
        const page = await getComponentCfdRunEvents(projectId, versionId, componentId, activeMeshRunId, meshCursorRef.current);
        if (!live) return;
        meshCursorRef.current = Math.max(meshCursorRef.current, page.cursor);
        const lines = page.events.filter((e) => e.kind === "log").map((e) => `${e.stream}: ${e.line.replace(/\r?\n$/, "")}`);
        if (lines.length) setMeshLines((prev) => [...prev, ...lines].slice(-200));
      } catch {
        // ignore transient read failure
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => { live = false; window.clearInterval(timer); };
  }, [projectId, versionId, componentId, activeMeshRunId, fluidState?.active, fluidState?.flow_run_id]);

  // Poll flow run events for residuals, transient progress, and logs
  const activeFlowRunId = fluidState?.flow_run_id ?? null;
  useEffect(() => {
    flowCursorRef.current = 0;
    setFlowFollow(noFollow(activeFlowRunId));
    setFlowConsole(emptyConsole(activeFlowRunId));
    setTransientPts([]);
    if (!activeFlowRunId) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const page = await getComponentGenericCfdRunEvents(projectId, versionId, componentId, activeFlowRunId, flowCursorRef.current);
        if (!live) return;
        flowCursorRef.current = Math.max(flowCursorRef.current, page.cursor);
        setFlowFollow((cur) => foldFollow(cur, page));
        setFlowConsole((cur) => applyEvents(cur, page));
        const newProgress = page.events
          .filter((e): e is Extract<typeof e, { kind: "progress" }> => e.kind === "progress")
          .map((e) => ({ atMs: Date.parse(e.emitted_at), timeS: e.time_s }));
        if (newProgress.length) {
          setTransientPts((prev) => [...prev, ...newProgress].slice(-200));
        }
        if (page.live && live) {
          timer = setTimeout(() => void poll(), POLL_MS);
        }
      } catch {
        // stop polling on permanent error
      }
    };
    void poll();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [projectId, versionId, componentId, activeFlowRunId]);

  const activeMeshRun = meshRuns.find((r) => r.run_id === fluidState?.mesh_run_id) ?? null;
  const activeFlowRun = runs.find((r) => r.run_id === fluidState?.flow_run_id) ?? null;
  const ownedElsewhere = fluidState?.owned_elsewhere ?? null;

  const meshProblems = useMemo(() => (meshDraft ? meshDraftProblems(meshDraft) : []), [meshDraft]);
  const effectiveFlow = useMemo(() => (flowSchema && flowDraft ? effectiveValues(flowSchema, flowDraft) : {}), [flowSchema, flowDraft]);
  const flowSections = useMemo(() => (flowSchema ? sectionsForSolver(flowSchema, effectiveFlow.solver_mode) : []), [flowSchema, effectiveFlow.solver_mode]);
  const domain = useMemo(() => fluidMeshDomain(faces, meshDraft, savedMesh), [faces, meshDraft, savedMesh]);
  const ppSavedDraft = useMemo(() => (savedPp ? postprocessDraftFrom(savedPp) : null), [savedPp]);
  const ppDirty = !!(
    ppDraft && ppSavedDraft && (
      postprocessDraftDiffers(ppDraft, ppSavedDraft)
      || ppDraft.surfacesSource !== ppSavedDraft.surfacesSource
      || ppDraft.planesSource !== ppSavedDraft.planesSource
    )
  );
  const ppProblems = useMemo(
    () => (ppDraft ? postprocessDraftProblems(ppDraft, ppSchema?.settings?.cutting_planes?.max_items ?? 6) : []),
    [ppDraft, ppSchema],
  );
  const originBlocked = Boolean(originSnapshot && originSnapshot.blockingErrors.length > 0);
  const wallConflict = !!(flowSchema && flowDraft && isothermalWallConflict(flowSchema, flowDraft, domain === "body"));

  const editMeshPart = (part: "settings" | "limits" | "bands") => (name: string, text: string) =>
    setMeshDraft((cur) => cur && ({ ...cur, [part]: { ...cur[part], [name]: { text, source: text.trim() ? "user" : "default" } } }));
  const setMeshRole = (faceId: string, role: MeshRole) =>
    setMeshDraft((cur) => cur && ({ ...cur, roles: { ...cur.roles, [faceId]: role } }));

  const submitFluidPayload = async (payload: FluidStartRequest, fingerprint: string) => {
    const pending: PendingFluidStart = {
      requestId: payload.request_id,
      fingerprint,
      payload,
      createdAt: new Date().toISOString(),
    };
    savePending(pending);
    const nextState = await startComponentFluid(projectId, versionId, componentId, payload);
    if (!alive.current) return;
    setFluidState(nextState);
    if (!nextState.active) {
      clearPending();
      if (nextState.failed_step) {
        setActionError({ text: `${nextState.failed_step}: ${nextState.reason ?? "rifiutato"}`, code: nextState.code ?? undefined, faces: [], roles: [] });
      } else if (nextState.flow_run_id && nextState.flow_state === "finished") {
        onCompareGeneric(nextState.source_run_id ? [nextState.flow_run_id, nextState.source_run_id] : [nextState.flow_run_id]);
      }
    } else if (nextState.request_id !== payload.request_id) {
      // Backend returned a pre-existing active sequence instead of accepting this new request_id.
      clearPending();
    }
    await refreshSavedSetups();
    await onSaved();
  };

  const retryPendingStart = async () => {
    if (!pendingStart || inFlightRef.current) return;
    inFlightRef.current = true;
    setActionError(null);
    setNotice(null);
    setBusy(true);
    try {
      await submitFluidPayload(pendingStart.payload, pendingStart.fingerprint);
    } catch (cause) {
      if (isDefinitiveStartRefusal(cause)) {
        clearPending();
      }
      if (alive.current) {
        setActionError(refusalOf(cause, "Ripetizione della richiesta di avvio rifiutata."));
      }
    } finally {
      inFlightRef.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const startFluid = async (options?: { useRequestedFlow?: boolean }) => {
    if (!faces || !meshSchema || !meshDraft || !flowSchema || !flowDraft) return;
    if (inFlightRef.current) return;
    if (!options?.useRequestedFlow && (meshProblems.length || ppProblems.length || originBlocked)) return;
    inFlightRef.current = true;
    setActionError(null);
    setNotice(null);
    setBusy(true);
    try {
      let draftPayload: FluidStartRequest;
      if (options?.useRequestedFlow && fluidState) {
        const cont = buildContinueFluidStartPayload({
          requestId: "placeholder_id",
          fluidState,
          savedMesh,
          meshDraft,
          faces,
          meshSchema,
          expectedRevision: component.revision,
          expectedActiveVersionId: versionId,
        });
        if (!cont.ok) {
          setActionError({ text: cont.error, faces: [], roles: [] });
          return;
        }
        draftPayload = cont.payload;
      } else {
        const ppPayload = ppDirty && ppDraft ? postprocessPayload(ppDraft).settings : undefined;
        draftPayload = buildFluidStartPayload({
          requestId: "placeholder_id",
          meshDraft,
          faces,
          meshSchema,
          flowDraft,
          flowSchema,
          postprocess: ppPayload,
          sourceRunId,
          expectedRevision: component.revision,
          expectedActiveVersionId: versionId,
        });
      }
      const fingerprint = fluidPayloadFingerprint(draftPayload);
      const req = resolveFluidRequestId(pendingRequestRef.current, fingerprint);
      const payload: FluidStartRequest = { ...draftPayload, request_id: req.requestId };
      await submitFluidPayload(payload, req.fingerprint);
    } catch (cause) {
      if (isDefinitiveStartRefusal(cause)) {
        clearPending();
      }
      if (alive.current) {
        setActionError(refusalOf(cause, "Avvio della prova di flusso rifiutato."));
      }
    } finally {
      inFlightRef.current = false;
      if (alive.current) setBusy(false);
    }
  };

  const stopSequence = async (keepLastState = false) => {
    if (!fluidState) return;
    setActionError(null);
    try {
      const next = await stopComponentFluid(projectId, versionId, componentId, fluidState.request_id, {
        keep_last_state: keepLastState,
      });
      if (alive.current) setFluidState(next);
    } catch (cause) {
      if (alive.current) setActionError(refusalOf(cause, "Impossibile fermare la prova."));
    }
  };

  const savePostprocessOnly = async () => {
    if (!ppDraft || ppProblems.length) return;
    setPpBusy(true);
    setActionError(null);
    setNotice(null);
    try {
      const updated = await setComponentGenericCfdPostprocessSetup(projectId, versionId, component, postprocessPayload(ppDraft));
      if (!alive.current) return;
      setSavedPp(updated);
      setPpDraft(postprocessDraftFrom(updated));
      setNotice("Impostazioni di post-processo 3D salvate: il calcolo esistente non diventa obsoleto.");
      await onSaved();
    } catch (cause) {
      if (alive.current) setActionError(refusalOf(cause, "Salvataggio post-processo 3D rifiutato."));
    } finally {
      if (alive.current) setPpBusy(false);
    }
  };

  const resampleRun = async (runId: string) => {
    setPpBusy(true);
    setActionError(null);
    try {
      await repostprocessComponentGenericCfdRun(projectId, versionId, componentId, runId);
      if (!alive.current) return;
      setNotice(`Post-processo 3D rieseguito sulla prova ${runId}.`);
      const nextRuns = await listComponentGenericCfdRuns(projectId, versionId, componentId);
      if (alive.current) onGenericRunsChangeRef.current(nextRuns);
      await onSavedRef.current();
    } catch (cause) {
      if (alive.current) setActionError(refusalOf(cause, "Riesecuzione post-processo 3D fallita."));
    } finally {
      if (alive.current) setPpBusy(false);
    }
  };

  // Live progress figures (elapsed, time left / "sto stimando")
  const stopCaps = fluidStopCapabilities(fluidState, activeMeshRun, activeFlowRun);
  const currentRun = activeFlowRun ?? activeMeshRun;
  const startedAt = Date.parse(currentRun?.started_at ?? currentRun?.queued_at ?? "");
  const elapsedS = Number.isFinite(startedAt) ? Math.max(0, (nowMs - startedAt) / 1000) : null;
  const isTwoPhaseFlow = activeFlowRun?.solver_mode === "twoPhaseEulerFoam";
  const tolTarget = Number(activeFlowRun?.settings?.values?.residual_target ?? effectiveFlow.residual_target);
  const maxIter = Number(activeFlowRun?.settings?.values?.endTime ?? effectiveFlow.endTime);
  const endTimeS = Number(activeFlowRun?.settings?.values?.end_time_s ?? effectiveFlow.end_time_s);
  const steadyEta =
    fluidState?.active && fluidState.flow_run_id && !isTwoPhaseFlow && Number.isFinite(tolTarget) && tolTarget > 0 && Number.isFinite(maxIter) && maxIter > 0
      ? steadyTimeLeft(flowFollow.points, tolTarget, maxIter)
      : null;
  const steadyPct =
    fluidState?.active && fluidState.flow_run_id && !isTwoPhaseFlow && Number.isFinite(tolTarget) && tolTarget > 0 && Number.isFinite(maxIter) && maxIter > 0
      ? steadyProgress(flowFollow.points, tolTarget, maxIter)
      : 0;
  const transientEta =
    fluidState?.active && fluidState.flow_run_id && isTwoPhaseFlow
      ? transientTimeLeft(transientPts, endTimeS)
      : null;
  const lastResidualPt = flowFollow.points[flowFollow.points.length - 1] ?? null;
  const etaText = steadyEta
    ? duration(steadyEta.seconds)
    : transientEta
      ? duration(transientEta.seconds)
      : "sto stimando";
  const resampleState = useMemo(
    () =>
      resolveResampleTarget({
        runs,
        explicitTargetId: explicitResampleTargetId,
        sourceRunId: resampleOriginId,
        selectedRunId: selectedRunId ?? null,
      }),
    [runs, explicitResampleTargetId, resampleOriginId, selectedRunId],
  );

  return (
    <div className="fluid-journey" aria-label="Percorso Fluido su forma libera">
      <div className="fluid-journey__head">
        <h4>Prova di flusso (forma libera)</h4>
        <p className="fluid-journey__meta">
          Un solo avvio salva la mesh modificata, riusa una mesh verificata aggiornata (o ne crea una), salva flusso e post-processo e avvia il calcolo.
          {sourceRunId ? <> · Rilancio dalla prova <code>{sourceRunId.slice(0, 8)}</code>.</> : null}
        </p>
      </div>

      {ownedElsewhere ? (
        <p role="alert" className="fluid-journey__banner fluid-journey__banner--warn">
          {ownedElsewhere} Lettura consentita; avvio, arresto e ricampionamento sono disabilitati finché l'altro Jarvis è attivo.
        </p>
      ) : null}

      {loadError ? <p role="alert" className="fluid-journey__banner fluid-journey__banner--error">{loadError}</p> : null}
      {actionError ? <p role="alert" className="fluid-journey__banner fluid-journey__banner--error">{actionError.text}</p> : null}
      {notice ? <p role="status" className="fluid-journey__meta">{notice}</p> : null}

      {pendingStart && !fluidState?.active ? (
        <section aria-label="Richiesta in attesa di conferma" className="fluid-journey__banner fluid-journey__banner--warn">
          <strong>Richiesta di avvio non ancora confermata</strong>
          <p className="fluid-journey__meta">
            Identità: <code>{pendingStart.requestId}</code>. I parametri originali sono stati salvati per evitare doppi avvii dopo una risposta persa o un ricaricamento.
          </p>
          <div className="fluid-journey__actions">
            <button type="button" disabled={busy || Boolean(ownedElsewhere)} onClick={() => void retryPendingStart()}>
              Riprova invio
            </button>
            <button type="button" disabled={busy} onClick={() => { clearPending(); setNotice("Richiesta in attesa scartata: il prossimo avvio creerà una nuova prova."); }}>
              Scarta richiesta
            </button>
          </div>
        </section>
      ) : null}

      {originLoading ? (
        <p role="status" className="fluid-journey__meta">Carico impostazioni esatte (flusso, mesh e post-processo 3D) della prova di origine…</p>
      ) : null}

      {originSnapshot ? (
        <section
          aria-label="Impostazioni esatte della prova di origine"
          className={`fluid-journey__banner${originSnapshot.blockingErrors.length ? " fluid-journey__banner--error" : originSnapshot.warnings.length ? " fluid-journey__banner--warn" : ""}`}
        >
          <strong>Prova di origine: {originSnapshot.runId.slice(0, 8)}</strong>
          {originSnapshot.blockingErrors.map((err) => (
            <p key={err} role="alert" className="fluid-journey__meta">{err}</p>
          ))}
          {originSnapshot.warnings.map((warn) => (
            <p key={warn} role="status" className="fluid-journey__meta">{warn}</p>
          ))}
          <details open={originSnapshot.blockingErrors.length > 0 || originSnapshot.mappingDigestMismatch}>
            <summary>Riepilogo impostazioni e fonti caricate (flusso, mesh, post-processo 3D)</summary>
            <p className="fluid-journey__meta">
              <strong>Flusso:</strong>{" "}
              {originSnapshot.flow ? (formatSourcedList(originSnapshot.flow) || "tutti i valori di default") : "non disponibile"}
            </p>
            <p className="fluid-journey__meta">
              <strong>Mesh ({originSnapshot.meshRunId?.slice(0, 8) ?? "n/d"}):</strong>{" "}
              {originSnapshot.mesh ? (
                <>
                  impostazioni: {formatSourcedList(originSnapshot.mesh.settings) || "default"} ·{" "}
                  limiti: {formatSourcedList(originSnapshot.mesh.limits) || "default"} ·{" "}
                  bande: {formatSourcedList(originSnapshot.mesh.bands) || "default"} ·{" "}
                  locationInMesh: {originSnapshot.mesh.location?.point ? `${valueText(originSnapshot.mesh.location.point)} (${originSnapshot.mesh.location.source})` : "automatico"}
                </>
              ) : "non disponibile"}
            </p>
            {originSnapshot.mesh?.mapping ? (
              <p className="fluid-journey__meta">
                <strong>Mappatura facce origine:</strong> {formatMeshMappingSummary(originSnapshot.mesh.mapping).join(" · ")}
              </p>
            ) : null}
            <p className="fluid-journey__meta">
              <strong>Post-processo 3D:</strong>{" "}
              {originSnapshot.postprocess ? (formatSourcedList(originSnapshot.postprocess) || "tutti i valori di default") : "non disponibile"}
            </p>
          </details>
        </section>
      ) : null}

      {fluidState ? (
        <section
          aria-label="Stato della prova"
          className={`fluid-journey__banner${fluidState.active ? " fluid-journey__banner--active" : fluidState.failed_step ? " fluid-journey__banner--error" : ""}`}
        >
          <strong role="status">{fluidStageLabel(fluidState, activeMeshRun, activeFlowRun)}</strong>
          <p className="fluid-journey__meta">
            Fase: {fluidState.step}
            {elapsedS !== null ? ` · Passati: ${duration(elapsedS)}` : ""}
            {fluidState.active ? ` · Tempo rimasto: ${etaText}` : ""}
            {fluidState.mesh_run_id ? ` · Mesh: ${fluidState.mesh_run_id.slice(0, 8)} (${fluidState.mesh_state ?? "n/d"})` : ""}
            {fluidState.flow_run_id ? ` · Flusso: ${fluidState.flow_run_id.slice(0, 8)} (${fluidState.flow_state ?? "n/d"})` : ""}
          </p>
          {fluidState.active && fluidState.flow_run_id && !isTwoPhaseFlow && flowFollow.points.length > 0 ? (
            <p className="fluid-journey__meta">
              Iterazione {lastResidualPt?.iteration} · progresso verso tolleranza {Math.round(steadyPct * 100)}%
              {steadyEta ? (steadyEta.reaches === null ? " (verso iterazioni massime)" : ` (tolleranza stimata ~iter ${steadyEta.reaches})`) : ""}
            </p>
          ) : null}
          {fluidState.active && fluidState.flow_run_id && isTwoPhaseFlow && flowConsole.progress ? (
            <p className="fluid-journey__meta">
              t = {formatObservableValue(flowConsole.progress.time_s)} s · Co max {formatObservableValue(flowConsole.progress.courant_max) || "n/d"} · α {formatObservableValue(flowConsole.progress.alpha_min) || "n/d"} / {formatObservableValue(flowConsole.progress.alpha_max) || "n/d"}
            </p>
          ) : null}
          {fluidState.failed_step && fluidState.reason ? (
            <p className="fluid-journey__meta">
              Motivo ({fluidState.failed_step}): {fluidState.reason}
            </p>
          ) : null}
          {fluidState.holder_pids.length > 0 ? (
            <p className="fluid-journey__meta">Processi ancora in vita sul lock: {fluidState.holder_pids.join(", ")}</p>
          ) : null}
          {fluidState.continue_possible && !fluidState.active && !fluidState.flow_run_id ? (
            <div className="fluid-journey__actions">
              <span className="fluid-journey__meta">
                Il flusso non è ancora partito.
                {fluidState.requested?.flow?.values && Object.keys(fluidState.requested.flow.values).length
                  ? ` Flusso richiesto salvato: ${formatSourcedList(fluidState.requested.flow)}.`
                  : fluidState.requested?.flow
                    ? " Flusso richiesto salvato: tutti i valori di default."
                    : " Attenzione: parametri di flusso richiesti mancanti nel record backend."}
                {fluidState.requested?.postprocess
                  ? ` Post-processo 3D richiesto salvato: ${formatSourcedList(fluidState.requested.postprocess) || "default"}.`
                  : ""}
                {!fluidState.mesh_reusable || !savedMesh || savedMesh.stale
                  ? " Attenzione: la mesh salvata non risulta riutilizzabile; verifica prima di continuare."
                  : ""}
              </span>
              <button
                type="button"
                disabled={busy || Boolean(ownedElsewhere) || !fluidState.requested?.flow?.values}
                onClick={() => void startFluid({ useRequestedFlow: true })}
              >
                Continua dalla mesh pronta
              </button>
            </div>
          ) : null}
          {fluidState.active ? (
            <div className="fluid-journey__actions">
              <button type="button" disabled={!stopCaps.canHardStop} onClick={() => void stopSequence(false)}>
                Ferma
              </button>
              {stopCaps.canKeepLast ? (
                <button type="button" onClick={() => void stopSequence(true)}>
                  Ferma e tieni l'ultimo stato
                </button>
              ) : stopCaps.keepLastReason ? (
                <small className="fluid-journey__meta">{stopCaps.keepLastReason}</small>
              ) : null}
            </div>
          ) : null}
          {(fluidState.flow_run_id && flowConsole.lines.length > 0) || meshLines.length > 0 ? (
            <details open={fluidState.active}>
              <summary>Registro in diretta</summary>
              <pre className="fluid-journey__log">
                {fluidState.flow_run_id
                  ? flowConsole.lines.map((l) => `${l.stream}: ${l.line.replace(/\r?\n$/, "")}`).join("\n")
                  : meshLines.join("\n")}
              </pre>
            </details>
          ) : null}
        </section>
      ) : null}

      {faces && meshSchema && meshDraft && flowSchema && flowDraft ? (
        <>
          <div className="fluid-journey__actions">
            <button
              type="button"
              className="fluid-setup__go"
              disabled={busy || originLoading || originBlocked || Boolean(fluidState?.active) || Boolean(ownedElsewhere) || meshProblems.length > 0 || ppProblems.length > 0}
              onClick={() => void startFluid()}
            >
              {busy ? "Avvio…" : fluidState?.active ? "Prova in corso…" : sourceRunId ? "Avvia nuova prova" : "Avvia la prova"}
            </button>
            {sourceRunId ? (
              <button type="button" onClick={() => { setSourceRunId(null); setResampleOriginId(null); setOriginSnapshot(null); setActionError(null); }}>Scollega origine</button>
            ) : null}
          </div>
          {meshProblems.map((p) => (
            <p key={p.text} role="status" className="design-project__error">{p.text}</p>
          ))}
          {wallConflict ? (
            <p role="status" className="design-project__error">
              simpleFoam è isotermo e richiede pareti adiabatiche.{" "}
              <button
                type="button"
                onClick={() =>
                  setFlowDraft((cur) => {
                    if (!cur) return cur;
                    let next = editSetting(flowSchema, cur, "enclosure_wall_thermal_mode", "adiabatic");
                    if (domain === "body") next = editSetting(flowSchema, next, "solid_wall_thermal_mode", "adiabatic");
                    return next;
                  })
                }
              >
                Imposta pareti adiabatiche
              </button>
            </p>
          ) : null}

          <details className="fluid-journey__section" open>
            <summary>Flusso, tolleranza e solutore</summary>
            {flowSections.map((section) => (
              <div key={section.id}>
                <SettingSectionTable
                  title={section.title}
                  fields={section.fields}
                  draft={flowDraft.settings}
                  effective={effectiveFlow}
                  hostCeilings={flowSchema.host_ceilings}
                  refusedField={actionError?.field}
                  notApplicable={domain === "no_body" && section.id === SOLID_WALL_SECTION ? NO_INTERNAL_BODY_REASON : undefined}
                  unknownReason={domain === "unknown" && section.id === SOLID_WALL_SECTION ? DOMAIN_UNKNOWN_REASON : undefined}
                  regime={section.id === "interphase" || section.id === "phases" ? savedFlow?.bubble_regime : undefined}
                  showRegimeNote={section.id === "interphase"}
                  onEdit={(name, text) => setFlowDraft((cur) => (cur ? editSetting(flowSchema, cur, name, text) : cur))}
                  onReset={(name) => setFlowDraft((cur) => (cur ? resetSetting(cur, name) : cur))}
                />
                {section.id === "solver" && !isResidualTargetApplicable(effectiveFlow.solver_mode) ? (
                  <p className="draft-hint fluid-journey__inapplicable" role="note" aria-label="residual_target inapplicable">
                    <code>residual_target</code>: {RESIDUAL_TARGET_INAPPLICABLE_REASON}
                  </p>
                ) : null}
              </div>
            ))}
            <details className="design-project__fold" aria-label="Impostazioni OpenFOAM differite">
              <summary>Impostazioni differite ({Object.keys(flowSchema.deferred_settings).length})</summary>
              <dl className="design-project__fields">
                {Object.entries(flowSchema.deferred_settings).map(([key, reason]) => (
                  <div key={key}><dt>{key}</dt><dd>{reason}</dd></div>
                ))}
              </dl>
            </details>
          </details>

          <details className="fluid-journey__section">
            <summary>
              Mesh e mappatura facce{savedMesh?.stale ? " · obsoleta" : ""}
            </summary>
            {meshDraft.solidId === null ? (
              <p className="fluid-journey__meta">
                Involucro: <strong>{meshDraft.enclosureId}</strong> · <strong>{NO_INTERNAL_BODY_LABEL}</strong>
              </p>
            ) : (
              <p className="fluid-journey__meta">
                Involucro: <strong>{meshDraft.enclosureId}</strong> · Corpo: <strong>{meshDraft.solidId}</strong>{" "}
                <button type="button" onClick={() => setMeshDraft(swapParts(meshDraft, faces))}>Scambia involucro e corpo</button>
              </p>
            )}
            <fieldset>
              <legend>Nomi patch</legend>
              {activeRoles(meshDraft).map((role) => (
                <label key={role}>
                  {ROLE_LABELS[role]}{" "}
                  <input
                    aria-label={`Fluid ${ROLE_LABELS[role]} patch name`}
                    value={meshDraft.names[role]}
                    onChange={(event) => setMeshDraft({ ...meshDraft, names: { ...meshDraft.names, [role]: event.target.value } })}
                  />
                </label>
              ))}
            </fieldset>
            <div style={TABLE_SCROLL}>
              <table className="design-project__table" aria-label="Ruoli facce mesh">
                <thead><tr><th>Faccia</th><th>Parte</th><th>Tipo</th><th>Area</th><th>Centre</th><th>Ruolo</th></tr></thead>
                <tbody>
                  {faces.solids.flatMap((solid) =>
                    solid.faces.map((face) => (
                      <tr key={face.id}>
                        <td title={face.id}>{faceLabel(face.id)}</td>
                        <td>{solid.part_id}</td>
                        <td>{readableProse(face.type.replace(/^GeomType\./, ""))}</td>
                        <td>{face.area.toPrecision(4)} {solid.units}²</td>
                        <td>{face.center.map((v) => v.toPrecision(4)).join(", ")} {solid.units}</td>
                        <td>
                          <select
                            aria-label={`Fluid role of face ${face.id}`}
                            value={meshDraft.roles[face.id]}
                            onChange={(event) => setMeshRole(face.id, event.target.value as MeshRole)}
                          >
                            {rolesFor(solid.part_id, meshDraft).map((role) => (
                              <option key={role} value={role}>{ROLE_LABELS[role]}</option>
                            ))}
                          </select>
                        </td>
                      </tr>
                    )),
                  )}
                </tbody>
              </table>
            </div>
            {(["settings", "limits", "bands"] as const).map((part) => {
              const fields = meshSchema[part];
              const isLimits = part === "limits";
              const meshCeilings = meshSchema.host_ceilings ?? {};
              const title = part === "settings" ? "Impostazioni mesh" : isLimits ? "Limiti esecuzione mesh" : "Bande lettura mesh";
              return (
                <div key={part} style={TABLE_SCROLL}>
                  <h5>{title}</h5>
                  <table className="design-project__table" aria-label={title}>
                    <thead>
                      <tr>
                        <th>Setting</th>
                        <th>Value</th>
                        <th>Default</th>
                        <th>Unit</th>
                        <th>Allowed</th>
                        <th>Source</th>
                        {isLimits ? <th>Host ceiling</th> : null}
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(fields).map(([name, field]) => {
                        const entry = meshDraft[part][name] ?? { text: "", source: "default" };
                        const limitField = isLimits ? (field as MeshSchema["limits"][string]) : null;
                        const settingDict = "dictionary" in field ? field.dictionary : undefined;
                        const allowed = "domain" in field
                          ? field.domain
                          : [limitField?.minimum, limitField?.maximum].map((v) => v ?? "–").join(" to ");
                        return (
                          <tr key={name}>
                            <td title={settingDict}>{name}</td>
                            <td>
                              {limitField ? (
                                <NumericInput
                                  aria-label={`${title}: ${name}`}
                                  value={entry.text}
                                  min={limitField.minimum ?? undefined}
                                  max={limitField.maximum ?? undefined}
                                  integer={limitField.integer}
                                  placeholder={valueText(field.default) || "none"}
                                  onValueChange={(nextText) => editMeshPart(part)(name, nextText)}
                                />
                              ) : (
                                <input
                                  aria-label={`${title}: ${name}`}
                                  value={entry.text}
                                  placeholder={valueText(field.default) || "none"}
                                  onChange={(event) => editMeshPart(part)(name, event.target.value)}
                                />
                              )}
                            </td>
                            <td>{valueText(field.default) || <Empty />}</td>
                            <td>{field.unit}</td>
                            <td>{allowed}</td>
                            <td>
                              <span>{entry.source}</span>
                              {entry.source !== "default" ? (
                                <>
                                  {" "}
                                  <button
                                    type="button"
                                    onClick={() => editMeshPart(part)(name, "")}
                                    title={`Reset ${name} to default`}
                                  >
                                    Reset
                                  </button>
                                </>
                              ) : null}
                            </td>
                            {isLimits ? (
                              <td>{name in meshCeilings ? valueText(meshCeilings[name]) : <Empty />}</td>
                            ) : null}
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                  {isLimits ? (
                    "unavailable" in meshCeilings ? (
                      <p role="status">Host ceilings unavailable: {String(meshCeilings.unavailable)}</p>
                    ) : (
                      <p className="draft-hint">
                        Host ceilings read {valueText(meshCeilings.read_at) || "at an unknown time"}; memory from {valueText(meshCeilings.memory_source) || "unknown"}, disk from {valueText(meshCeilings.disk_source) || "unknown"}.
                      </p>
                    )
                  ) : null}
                </div>
              );
            })}
            <label>
              Punto interno (locationInMesh, {meshSchema.locationInMesh.unit}){" "}
              <input
                aria-label="Fluid inside point"
                value={meshDraft.location.text}
                placeholder="automatico"
                onChange={(event) => setMeshDraft({ ...meshDraft, location: { text: event.target.value, source: event.target.value.trim() ? "user" : "default" } })}
              />
            </label>{" "}
            <small className="fluid-journey__meta">Source: {meshDraft.location.source}</small>
          </details>

          {ppDraft ? (
            <details className="fluid-journey__section">
              <summary>Post-processo 3D (superfici e piani di taglio)</summary>
              <p className="fluid-journey__meta">
                Indipendente dal calcolo: modificare i piani di taglio aggiorna solo il campionamento 3D e non rende obsoleto il risultato.
              </p>
              <label>
                <input
                  type="checkbox"
                  checked={ppDraft.surfacesEnabled}
                  onChange={(event) => setPpDraft({ ...ppDraft, surfacesEnabled: event.target.checked, surfacesSource: "user" })}
                />{" "}
                surfaces_enabled ({ppDraft.surfacesSource})
              </label>
              {ppDraft.cuttingPlanes.map((plane, idx) => (
                <div key={idx} className="fluid-journey__actions">
                  <input
                    aria-label={`Fluid plane ${idx + 1} name`}
                    value={plane.name}
                    onChange={(event) => {
                      const next = ppDraft.cuttingPlanes.slice();
                      next[idx] = { ...plane, name: event.target.value };
                      setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                    }}
                  />
                  <span>punto (m):</span>
                  {([0, 1, 2] as const).map((axis) => (
                    <input
                      key={`pt-${axis}`}
                      aria-label={`Fluid plane ${idx + 1} point ${["x", "y", "z"][axis]}`}
                      style={{ width: "4rem" }}
                      value={plane.point_m[axis]}
                      onChange={(event) => {
                        const next = ppDraft.cuttingPlanes.slice();
                        const pt: [string, string, string] = [...plane.point_m];
                        pt[axis] = event.target.value;
                        next[idx] = { ...plane, point_m: pt };
                        setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                      }}
                    />
                  ))}
                  <span>normale:</span>
                  {([0, 1, 2] as const).map((axis) => (
                    <input
                      key={`n-${axis}`}
                      aria-label={`Fluid plane ${idx + 1} normal ${["nx", "ny", "nz"][axis]}`}
                      style={{ width: "4rem" }}
                      value={plane.normal[axis]}
                      onChange={(event) => {
                        const next = ppDraft.cuttingPlanes.slice();
                        const n: [string, string, string] = [...plane.normal];
                        n[axis] = event.target.value;
                        next[idx] = { ...plane, normal: n };
                        setPpDraft({ ...ppDraft, cuttingPlanes: next, planesSource: "user" });
                      }}
                    />
                  ))}
                  <button
                    type="button"
                    onClick={() =>
                      setPpDraft({
                        ...ppDraft,
                        cuttingPlanes: ppDraft.cuttingPlanes.filter((_, i) => i !== idx),
                        planesSource: "user",
                      })
                    }
                  >
                    Rimuovi
                  </button>
                </div>
              ))}
              <div className="fluid-journey__actions">
                <button
                  type="button"
                  disabled={ppDraft.cuttingPlanes.length >= (ppSchema?.settings?.cutting_planes?.max_items ?? 6)}
                  onClick={() =>
                    setPpDraft({
                      ...ppDraft,
                      cuttingPlanes: [
                        ...ppDraft.cuttingPlanes,
                        { name: nextPlaneName(ppDraft.cuttingPlanes), point_m: ["0", "0", "0"], normal: ["0", "0", "1"] },
                      ],
                      planesSource: "user",
                    })
                  }
                >
                  Aggiungi piano
                </button>
                <button type="button" disabled={ppBusy || ppProblems.length > 0 || Boolean(ownedElsewhere)} onClick={() => void savePostprocessOnly()}>
                  {ppBusy ? "Salvo…" : "Salva solo post-processo 3D"}
                </button>
                {runs.length > 0 ? (
                  <>
                    <label htmlFor="fluid-resample-target">
                      Prova da ricampionare{" "}
                      <select
                        id="fluid-resample-target"
                        aria-label="Prova da ricampionare"
                        value={resampleState.targetRun?.run_id ?? ""}
                        onChange={(event) => setExplicitResampleTargetId(event.target.value)}
                      >
                        <option value="">Scegli una prova idonea…</option>
                        {resampleState.eligibleRuns.map((run) => (
                          <option key={run.run_id} value={run.run_id}>
                            {formatResampleRunLabel(run)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <button
                      type="button"
                      disabled={ppBusy || Boolean(ownedElsewhere) || !resampleState.targetRun}
                      onClick={() => {
                        if (resampleState.targetRun) void resampleRun(resampleState.targetRun.run_id);
                      }}
                    >
                      {resampleState.targetRun
                        ? `Riesegui post-processo 3D su ${resampleState.targetRun.run_id}`
                        : "Riesegui post-processo 3D"}
                    </button>
                  </>
                ) : null}
              </div>
              {resampleState.ineligibleReason ? (
                <p role="status" className="fluid-journey__meta">
                  {resampleState.inspectedRunId
                    ? `Prova ${resampleState.inspectedRunId} non idonea al ricampionamento 3D: ${resampleState.ineligibleReason}.`
                    : `Ricampionamento 3D non disponibile: ${resampleState.ineligibleReason}.`}
                  {resampleState.eligibleRuns.length > 0 && resampleState.inspectedRunId
                    ? " Nessuna sostituzione automatica: scegli esplicitamente una prova idonea dal menu."
                    : ""}
                </p>
              ) : resampleState.targetRun ? (
                <p className="fluid-journey__meta">
                  Bersaglio ricampionamento 3D: <code>{resampleState.targetRun.run_id}</code> ({resampleState.targetRun.solver_mode}
                  {resampleState.targetRun.final_time ? ` · t=${resampleState.targetRun.final_time}` : ""})
                  {resampleState.source === "origin"
                    ? " · prova di origine caricata"
                    : resampleState.source === "selected"
                      ? " · prova selezionata"
                      : resampleState.source === "explicit"
                        ? " · scelta esplicita"
                        : " · unica prova idonea"}.
                </p>
              ) : resampleState.eligibleRuns.length > 1 ? (
                <p role="status" className="fluid-journey__meta">
                  Seleziona esplicitamente quale prova idonea ricampionare (nessuna selezione automatica).
                </p>
              ) : null}
              {ppDirty && runs.length > 0 ? (
                <p role="status" className="fluid-journey__meta">
                  Modifiche post-processo non salvate: salva prima se vuoi ricampionare con i nuovi piani.
                </p>
              ) : null}
              {savedPp ? (
                <p className="fluid-journey__meta">Digest: {shortDigest(savedPp.postprocess_setup_digest)} · source {savedPp.source}</p>
              ) : null}
              {ppProblems.map((p) => <p key={p} role="status" className="design-project__error">{p}</p>)}
            </details>
          ) : null}

          <details className="fluid-journey__section">
            <summary>Viste dettagliate esistenti</summary>
            <div className="fluid-journey__actions">
              <button type="button" onClick={() => onOpenNode("Mesh")}>Dettaglio Mesh</button>
              <button type="button" onClick={() => onOpenNode("Physics")}>Dettaglio Fisica e log</button>
            </div>
          </details>
        </>
      ) : !loadError ? (
        <p role="status">Carico impostazioni di mesh e flusso…</p>
      ) : null}
    </div>
  );
}
