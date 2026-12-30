import { Suspense, lazy, useCallback, useEffect, useRef, useState, type CSSProperties, type FormEvent } from "react";
import AppLink, { type Navigate } from "../app/AppLink";
import ExampleBadge from "../app/ExampleBadge";
import { designTarget, type DesignTargetId } from "../app/designTargets";
import { VersionPareto } from "../components/design/VersionPareto";
import { VersionRobustness } from "../components/design/VersionRobustness";
import { resolveRoute } from "../app/routes";
import { C1_EXAMPLE_SLUG, caseStudyLabel, caseStudyName, homeProject, isExampleWorkspace } from "../app/exampleWorkspace";
import { publishDesignSurface, type DesignPanelState } from "../app/workspaceActionSurface";
import { bluecadArtifactContentUrl, getBluecadCandidateAggregate, listBluecadCandidates, listWorkspaces,
  type BluecadCandidate, type Workspace, type BluecadCandidateAggregateRead } from "../api/client";
import {
  activateDesignVersion, attachDesignGeometry, attachDesignModel, COMPONENT_NODE_OF_CATEGORY, createDesignComponent, createDesignVersion, updateDesignVersion, deepenDesignGeometry,
  editDesignComponent, getComponentGenericCfdSetup, getComponentMeshSetup, getComponentReducedModels, getProcessGeometryMapping, listComponentCfdRuns, listComponentGenericCfdRuns, listComponentStudyTemplates,
  listDesignComponents, listDesignVersions, openDesignUnit, readComponentFmea, runRegulationImpact,
  type CfdRun, type DesignComponent, type DesignVersion, type DesignVersionSet, type GenericCfdRun, type ProcessGeometryMapping,
  type ComponentFmeaRead, type RegulationImpactRead
} from "../api/designProject";
import { listStudioLibrary, type StudioLibraryEntry } from "../api/studio";
import ProcessDraftEditor from "../stages/ProcessDraftEditor";
import Studio from "./Studio";
import type { EngineeringPropertiesController } from "../components/engineering/EngineeringProperties";
import { getDraft, listDrafts, type DraftObject, type DraftProjection } from "../api/processDraft";
import { cfdLinksFor, cfdNote } from "../components/process/cfdBindingLogic";
import { useLinkedVersion } from "./useLinkedVersion";
import { useProcessSource } from "./useProcessSource";
import ReducedModelsPanel from "./ReducedModelsPanel";
import { CfdResultBlocks, CfdRunPicker, type CfdRunsRead } from "./CfdResultsCompare";
import CfdGenericFlowPanel from "./CfdGenericFlowPanel";
import CfdMeshPanel from "./CfdMeshPanel";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import FluidSetup from "./FluidSetup";
import { useFluidRuns } from "./useFluidRuns";
import StudyTemplatesPanel from "./StudyTemplatesPanel";
import DesignFeatureInspector, { type PlacementMarker } from "./DesignFeatureInspector";
import BluecadGlbViewer from "../components/BluecadGlbViewer";
import NumericInput from "../components/ui/NumericInput";
import DesignComponentTree, { componentNodeStatus, NODE_LABEL, type DesignNode } from "../components/design/DesignComponentTree";
import { cfdNodeStatus, type CfdOwnerRead, type NodeBadge } from "../components/design/designNodeStatus";
import { DesignStatus, Empty } from "../components/design/DesignStatus";
import EvidenceDistance from "../components/design/EvidenceDistance";
import VersionSimilarity from "../components/design/VersionSimilarity";
import { readableKey, readableProse } from "../components/design/designText";
import { libraryLabel } from "../components/design/libraryLabel";
import DesignOpticsPanel from "./DesignOpticsPanel";
import GuidedFlowBar from "../components/design/GuidedFlowBar";
import DesignDynamicPanel from "./DesignDynamicPanel";
import DesignMotionPanel from "./DesignMotionPanel";
import DesignEconomicsPanel from "./DesignEconomicsPanel";
import DesignMaterialsPanel from "./DesignMaterialsPanel";
import { listBenchRuns, type BenchRunRow } from "../api/benchRuns";
import { buildVariantStageSummary, isTubularUnit } from "../components/design/physicsHandoff";
import DesignSplitter, { clampDesignWidth, type DesignPanelBounds } from "../components/design/DesignSplitter";
import DesignPartView from "./DesignPartView";
import { comparedRuns } from "./cfdResultsCompare";
import { motionOf, type Lens, type Motion } from "../components/space3d/space3dLogic";
import DesignGovernance from "../components/design/DesignGovernance";
import DesignRequirements from "../components/design/DesignRequirements";
import { designViewHref, readDesignView, spaceOf, SPACES, STAGE_LABEL, STAGE_NODE, type DesignView, type Space, type Stage } from "./designView";
import "./designProject.css";

const LEFT_BOUNDS: DesignPanelBounds = { min: 200, max: 480, fallback: 270 };
const RIGHT_BOUNDS: DesignPanelBounds = { min: 260, max: 640, fallback: 320 };
const WIDTH_KEY = "jarvisos:design-panels:v2";
function readWidths(): { left: number; right: number } {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(WIDTH_KEY) ?? "{}") as Record<string, unknown>;
    return { left: clampDesignWidth(LEFT_BOUNDS, typeof parsed.left === "number" ? parsed.left : LEFT_BOUNDS.fallback),
      right: clampDesignWidth(RIGHT_BOUNDS, typeof parsed.right === "number" ? parsed.right : RIGHT_BOUNDS.fallback) };
  } catch { return { left: LEFT_BOUNDS.fallback, right: RIGHT_BOUNDS.fallback }; }
}
const STAGE_TARGET: Record<Exclude<Stage, "Costi">, DesignTargetId> = {
  Plant: "design.stage.plant", Dynamic: "design.stage.dynamic", Materials: "design.stage.materials", CAD: "design.stage.cad", "Motion/Mechanics": "design.stage.mechanics",
  CFD: "design.stage.cfd", Optics: "design.stage.optics", "Reduced model": "design.stage.reduced-model"
};
const SPACE_TARGET: Record<Space, DesignTargetId> = { plant: "design.space.plant", model: "design.space.model", costs: "design.stage.costs" };
const STAGE_LENS: Partial<Record<Stage, Lens>> = { Materials: "materials", CFD: "fluid", "Motion/Mechanics": "structure", Optics: "light", "Reduced model": "reduced" };
const ATTACH_MODEL: DesignTargetId = "design.node.attach-model";
const EnvironmentPanel = lazy(() => import("../stages/EnvironmentPanel"));
const cfdPanelState = (read: CfdOwnerRead, count: (ready: Extract<CfdOwnerRead, { state: "ready" }>) => number): DesignPanelState =>
  read.state === "ready" ? (count(read) ? "available" : "empty") : read.state === "loading" ? "loading" : "unavailable";

function FmeaRegulationsFold({ projectId, versionId, component }: {
  projectId: string; versionId: string; component: DesignComponent;
}) {
  const [open, setOpen] = useState(false);
  const [read, setRead] = useState<ComponentFmeaRead | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ruleText, setRuleText] = useState("");
  const [impact, setImpact] = useState<RegulationImpactRead | null>(null);
  const [impactBusy, setImpactBusy] = useState(false);
  const [impactError, setImpactError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let live = true;
    setRead(null);
    setLoading(true);
    setError(null);
    setImpact(null);
    setImpactError(null);
    void readComponentFmea(projectId, versionId, component.id)
      .then((result) => { if (live) setRead(result); })
      .catch((cause: Error) => { if (live) setError(cause.message); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [open, projectId, versionId, component.id]);

  const checkImpact = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!ruleText.trim()) return;
    setImpactBusy(true);
    setImpactError(null);
    setImpact(null);
    try {
      setImpact(await runRegulationImpact(projectId, versionId, { rule_text: ruleText.trim() }));
    } catch (cause) {
      setImpactError(cause instanceof Error ? cause.message : "Impossibile verificare l'impatto.");
    } finally {
      setImpactBusy(false);
    }
  };

  return <details className="design-project__fold" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary>FMEA e normative</summary>
    {open ? <>
      {loading ? <p role="status">Caricamento checklist FMEA…</p> : null}
      {error ? <p role="status" className="design-project__error">{error}</p> : null}
      {read ? <>
        <p>Tipi rilevati: {read.detected_types.join(", ")}</p>
        <h4>Checklist FMEA</h4>
        {read.fmea_checklist.length ? <ul>{read.fmea_checklist.map((item) =>
          <li key={item.failure_mode_id}>
            <strong>{item.mode}</strong> · {item.effect} · Verifica: {item.mitigation_check} · Severità: {item.severity}
          </li>)}</ul> : <p>Nessuna modalità FMEA disponibile.</p>}
        <h4>Normative applicabili</h4>
        {read.governing_regulations.length ? <ul>{read.governing_regulations.map((item) =>
          <li key={item.requirement_id}>{item.statement} <small>({item.match_reasons.join(", ")})</small></li>)}</ul>
          : <p>Nessuna normativa collegata</p>}
      </> : null}
      <form onSubmit={(event) => void checkImpact(event)}>
        <h4>Impatto nuova norma</h4>
        <label htmlFor={`design-regulation-rule-${component.id}`}>Regola proposta</label>
        <input id={`design-regulation-rule-${component.id}`} value={ruleText} maxLength={4000}
          onChange={(event) => setRuleText(event.target.value)} />
        <button type="submit" disabled={impactBusy || !ruleText.trim()}>Verifica impatto</button>
      </form>
      {impactError ? <p role="status" className="design-project__error">{impactError}</p> : null}
      {impact ? <>
        <h4>Componenti interessati</h4>
        {impact.affected_components.length ? <ul>{impact.affected_components.map((item) =>
          <li key={item.component_id}>{item.component_name} · {item.match_reasons.join(", ")}</li>)}</ul> : <p>Nessun componente interessato.</p>}
        <h4>Decisioni interessate</h4>
        {impact.affected_decisions.length ? <ul>{impact.affected_decisions.map((item) =>
          <li key={item.decision_id}>{item.title} · {item.match_reasons.join(", ")}</li>)}</ul> : <p>Nessuna decisione interessata.</p>}
      </> : null}
    </> : null}
  </details>;
}

export default function DesignProject({ projectId, onProjectChange, search, navigate, engineeringProperties }: {
  projectId: string | null; onProjectChange(id: string): void; search: string; navigate: Navigate; engineeringProperties: EngineeringPropertiesController;
}) {
  const view = readDesignView(search);
  const { stage, componentId: selectedId, node: selectedNode } = view;
  // Every change of view is a navigation: a pushed entry for the operator's own moves, a replaced one for corrections.
  // A unit opened after an await must not pull the operator back if they have left Design meanwhile.
  const showView = (next: DesignView, replace = false) => {
    if (resolveRoute(window.location.pathname).route.id !== "design-project") return;
    const href = designViewHref(next, window.location.search);
    if (!replace) navigate(href);
    else if (href !== `${window.location.pathname}${window.location.search}`) navigate(href, { replace: true });
  };
  const viewRef = useRef(view);
  viewRef.current = view;
  const showViewRef = useRef(showView);
  showViewRef.current = showView;
  const [placementMarker, setPlacementMarker] = useState<PlacementMarker | null>(null);
  const [projectName, setProjectName] = useState("");
  const [projectWorkspace, setProjectWorkspace] = useState<Workspace | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [cfdRead, setCfdRead] = useState<CfdOwnerRead>({ state: "loading" });
  // The selected component's CFD runs, and the ones the operator checked to compare on Results (null: the default).
  const [cfdRuns, setCfdRuns] = useState<CfdRunsRead>(null);
  const [genericRunsState, setGenericRunsState] = useState<{ key: string | null; runs: GenericCfdRun[] }>({ key: null, runs: [] });
  const genericCfdRuns = genericRunsState.runs;
  const [genericRunsEpoch, setGenericRunsEpoch] = useState(0);
  const [genericRepostBusyKey, setGenericRepostBusyKey] = useState<string | null>(null);
  const [editGenericRun, setEditGenericRun] = useState<GenericCfdRun | null>(null);
  const [compareIds, setCompareIds] = useState<string[] | null>(null);
  const [environmentOpen, setEnvironmentOpen] = useState(false);
  const [versions, setVersions] = useState<DesignVersionSet | null>(null);
  // While a case study (an example workspace) is open, the home project's versions it can return to.
  const [homeVersions, setHomeVersions] = useState<DesignVersionSet | null>(null);
  const [components, setComponents] = useState<DesignComponent[]>([]);
  const [library, setLibrary] = useState<StudioLibraryEntry[]>([]);
  // Counts the changes made on this page: what was read from Process before them is read again.
  const [changes, setChanges] = useState(0);
  const [geometryCandidates, setGeometryCandidates] = useState<BluecadCandidate[]>([]);
  const [geometrySelection, setGeometrySelection] = useState("");
  const [geometryAggregate, setGeometryAggregate] = useState<BluecadCandidateAggregateRead | null>(null);
  const [geometryFailed, setGeometryFailed] = useState(false);
  const [geometryMapping, setGeometryMapping] = useState<ProcessGeometryMapping | null>(null);
  const [wallMm, setWallMm] = useState("3");
  const [modelSelection, setModelSelection] = useState("");
  // The unit selected on the Plant flowsheet; CAD, CFD and Reduced model open it as the component to work on.
  const [plantUnit, setPlantUnit] = useState<{ draftId: string; revision: string; unit: DraftObject } | null>(null);
  const [workshop, setWorkshop] = useState<{ modelId: string | null; key: number } | null>(null);
  // Results open with the inspector shown: it holds the runs to compare.
  const [fieldExpanded, setFieldExpanded] = useState(false);
  const [newVersion, setNewVersion] = useState("");
  const [emptyVersion, setEmptyVersion] = useState(false);
  const [newVersionRole, setNewVersionRole] = useState<"prototype" | "target" | "">("");
  const [newComponent, setNewComponent] = useState("");
  const [editName, setEditName] = useState("");
  const [editParent, setEditParent] = useState("");
  const [widths, setWidths] = useState(readWidths);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fieldSlice, setFieldSlice] = useState<{ key: string; state: DesignPanelState } | null>(null);
  const [benchRuns, setBenchRuns] = useState<BenchRunRow[]>([]);
  // The motion result shown on the part, and the component to come back to when the operator returns to the 3D model.
  const [motion, setMotion] = useState<Motion | null>(null);
  const lastPart = useRef<string | null>(null);
  const [flow, setFlow] = useState<{ draftId: string; revision: string } | null>(null);
  const [timeValues, setTimeValues] = useState<ReadonlyMap<string, string> | null>(null);
  const reportFlow = useCallback((draft: DraftProjection) => setFlow((current) => current?.draftId === draft.draft_id && current.revision === draft.revision
    ? current : { draftId: draft.draft_id, revision: draft.revision }), []);
  /** Each click asks again: the panel may have been closed since. */
  const [axialAsk, setAxialAsk] = useState<{ count: number; draftId: string | null }>({ count: view.axial ? 1 : 0, draftId: view.draftId ?? null });
  // Fluid shows the field on the part; the section and the side by side comparison are one click away.
  const [flat, setFlat] = useState(false);

  const reload = useCallback(async () => {
    if (!projectId) return;
    setChanges((value) => value + 1);
    const next = await listDesignVersions(projectId);
    const active = next.versions.find((item) => item.id === next.active_version_id);
    if (!active) throw new Error("The active Design version is unavailable.");
    const [tree, published] = await Promise.all([
      listDesignComponents(projectId, active.id), listStudioLibrary(active.data_workspace_id)
    ]);
    setVersions(next); setComponents(tree); setLibrary(published);
    setGenericRunsEpoch((n) => n + 1);
  }, [projectId]);

  // Jarvis worked on a part of this version: the page reads the parts again and, on the CFD stage, opens the one it worked on.
  const [byJarvis, setByJarvis] = useState(false);
  const [recordsOpen, setRecordsOpen] = useState(false);
  useEffect(() => { setRecordsOpen(false); setEditGenericRun(null); }, [selectedId]);
  const writing = useRef(false);
  useEffect(() => { writing.current = false; }, [stage, selectedId, selectedNode]);
  const onJarvisChange = useRef<() => Promise<void>>(async () => undefined);
  onJarvisChange.current = async () => {
    const versionId = versions?.active_version_id;
    if (!projectId || !versionId) return;
    const before = new Map(components.map((item) => [item.id, item.revision]));
    const tree = await listDesignComponents(projectId, versionId);
    const changed = tree.filter((item) => before.has(item.id) && before.get(item.id) !== item.revision);
    if (!changed.length) return;
    setComponents(tree);
    // Never away from something being written here: it would be lost.
    if (stage !== "CFD" || changed.length !== 1 || writing.current) return;
    const [studies, mesh, flow] = await Promise.all([listComponentStudyTemplates(projectId, versionId, changed[0].id),
      getComponentMeshSetup(projectId, versionId, changed[0].id).catch(() => null),
      getComponentGenericCfdSetup(projectId, versionId, changed[0].id).catch(() => null)]);
    if (writing.current) return;
    const [node] = ([["Results", studies.map((item) => item.updated_at).sort().pop()], ["Mesh", mesh?.updated_at], ["Physics", flow?.updated_at]] as const)
      .reduce((last, next) => (next[1] ?? "") > (last[1] ?? "") ? next : last);
    setByJarvis(true);
    showView({ stage, componentId: changed[0].id, node }, true);
  };
  useEffect(() => listenForJarvisChange(() => {
    setGenericRunsEpoch((n) => n + 1);
    void onJarvisChange.current().catch(() => undefined);
  }), []);

  useEffect(() => {
    let live = true;
    setVersions(null); setHomeVersions(null); setComponents([]); setLibrary([]); setError(null); setProjectWorkspace(null);
    if (projectId) {
      void Promise.all([listWorkspaces(), listDesignVersions(projectId)]).then(async ([workspaces, next]) => {
        const active = next.versions.find((item) => item.id === next.active_version_id);
        if (!active) throw new Error("The active Design version is unavailable.");
        const project = workspaces.find((item) => item.id === projectId);
        const home = isExampleWorkspace(project) ? homeProject(workspaces) : undefined;
        // The home's versions only feed the way back, so the case study still opens if they cannot be read.
        const [tree, published, homeSet] = await Promise.all([
          listDesignComponents(projectId, active.id), listStudioLibrary(active.data_workspace_id),
          home ? listDesignVersions(home.id).catch(() => null) : null
        ]);
        if (!live) return;
        setProjectName(project && home ? `${home.name} · case study ${caseStudyName(project)}` : project?.name ?? "Project");
        setProjectWorkspace(project ?? null); setWorkspaces(workspaces);
        setVersions(next); setHomeVersions(homeSet); setComponents(tree); setLibrary(published);
      }).catch((cause: Error) => { if (live) setError(cause.message); });
    }
    return () => { live = false; };
  }, [projectId]);

  const perform = async (action: () => Promise<unknown>) => {
    setBusy(true); setError(null);
    try { await action(); await reload(); } catch (cause) { setError(cause instanceof Error ? cause.message : "Design operation failed."); }
    finally { setBusy(false); }
  };
  const active = versions?.versions.find((item) => item.id === versions.active_version_id);
  useEffect(() => {
    let live = true;
    if (active?.data_workspace_id) {
      void listBenchRuns(active.data_workspace_id)
        .then((res) => { if (live) setBenchRuns(res.runs); })
        .catch(() => {});
    }
    return () => { live = false; };
  }, [active?.data_workspace_id]);
  const plantDraftIds = [...new Set(components.map((item) => item.source_draft_id).filter((id): id is string => Boolean(id)))];
  const plantDraftId = plantDraftIds.length === 1 ? plantDraftIds[0] : undefined;
  useEffect(() => { setFlow(null); }, [active?.id]);
  // A flowsheet in the address that this version does not have (another version's, an old link) gives way to the version's own.
  useEffect(() => {
    if (view.stage !== "Plant" || !view.draftId || !active) return;
    let live = true;
    void listDrafts(active.data_workspace_id).then((rows) => {
      if (live && !rows.some((row) => row.draft_id === view.draftId)) showView({ stage: "Plant", componentId: null, node: STAGE_NODE.Plant }, true);
    }).catch(() => undefined);
    return () => { live = false; };
  }, [view.stage, view.draftId, active?.data_workspace_id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (view.stage !== "Dynamic") setAxialAsk({ count: 0, draftId: null }); }, [view.stage, active?.id]);
  // Another flowsheet picked in the editor while time is on: the time line follows it, never the one left behind.
  useEffect(() => {
    const shown = view.draftId ?? plantDraftId;
    if (view.stage === "Dynamic" && flow && shown && flow.draftId !== shown) showView({ ...view, draftId: flow.draftId }, true);
  }, [flow]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setWorkshop(null); }, [active?.id]);
  const selected = components.find((item) => item.id === selectedId);
  const { unit: sourceUnit, revision: sourceRevision, links: sourceLinks, error: sourceError } = useProcessSource({
    workspaceId: active?.data_workspace_id, draftId: selected?.source_draft_id, unitId: selected?.source_unit_id,
    shown: selectedNode === "Parameters", changes,
  });
  // Keep the URL truthful: a component that is not in the loaded version (another project's, a deleted one) and
  // malformed values are corrected in place, never as a new entry.
  useLinkedVersion({
    requested: view.versionId, projectId, versions,
    activate: (versionId, expected) => void perform(() => activateDesignVersion(projectId!, versionId, expected)),
    opened: () => showView({ ...view, versionId: null }, true),
    missing: () => {
      setError("La versione di Design indicata dal collegamento non esiste più.");
      showView({ ...view, versionId: null, componentId: null }, true);
    },
  });
  useEffect(() => {
    // While a link's version is pending only useLinkedVersion writes the URL: this render's view still names it.
    if (view.versionId) return;
    const known = !selectedId || versions === null || components.some((item) => item.id === selectedId);
    showView(known ? view : { ...view, componentId: null }, true);
  }, [search, versions, components]);
  // A view reached by Back/Forward or a link starts as a fresh selection would: inspector forms follow the component.
  useEffect(() => {
    setGeometrySelection(""); setModelSelection("");
    setEditName(selected?.name ?? ""); setEditParent(selected?.parent_id ?? "");
  }, [selected?.id]);
  useEffect(() => { setWorkshop(null); }, [search]);
  // Spec 229: right after a project switch the version and component still belong to the previous project for one
  // render; reads that combine them with the new project id would 404, so they wait until all three agree.
  const sameProject = Boolean(projectId && active?.project_id === projectId && selected?.project_id === projectId);
  useEffect(() => {
    let live = true;
    setGeometryCandidates([]); setGeometrySelection("");
    if (active) void listBluecadCandidates(active.data_workspace_id).then((items) => {
      if (live) setGeometryCandidates(items.filter((item) => item.status === "valid"));
    }).catch((cause: unknown) => { if (live) setError(cause instanceof Error ? cause.message : "BlueCad candidates are unavailable."); });
    return () => { live = false; };
  }, [active?.data_workspace_id, active?.id, selected?.geometry_candidate_id]);
  useEffect(() => {
    let live = true;
    setGeometryMapping(null);
    if (projectId && active && sameProject && selected?.source_unit_id && selectedNode === "Geometry") {
      void getProcessGeometryMapping(projectId, active.id, selected.id).then((item) => {
        if (live) setGeometryMapping(item);
      }).catch((cause: unknown) => { if (live) setError(cause instanceof Error ? cause.message : "Process geometry mapping is unavailable."); });
    }
    return () => { live = false; };
  }, [projectId, active?.id, sameProject, selected?.id, selected?.source_unit_id, selected?.revision, selectedNode, sourceRevision]);
  useEffect(() => {
    let live = true;
    setGeometryAggregate(null); setGeometryFailed(false);
    if (active && selected?.geometry_candidate_id) {
      void getBluecadCandidateAggregate(selected.geometry_workspace_id ?? active.data_workspace_id, selected.geometry_candidate_id).then((item) => {
        if (live) setGeometryAggregate(item);
      }).catch((cause: unknown) => { if (live) { setGeometryFailed(true); setError(cause instanceof Error ? cause.message : "Attached geometry is unavailable."); } });
    }
    return () => { live = false; };
  }, [active?.data_workspace_id, selected?.geometry_candidate_id, selected?.geometry_workspace_id]);
  // Spec 229: tree badges for CFD-owned nodes read the same owners as the stage panels. They are re-read on every node
  // change (a panel may have started a run or pinned a model); only a different component resets them to "checking…".
  const cfdReadOf = useRef<string | null>(null);
  const currentCfdKey = projectId && active && selected && sameProject ? `${active.id}:${selected.id}` : null;
  const genericRunsTargetKey = currentCfdKey && selected
    ? `${currentCfdKey}:${selected.revision}:${selectedNode}:${genericRunsEpoch}`
    : null;
  const genericRunsLoading = Boolean(genericRunsTargetKey && genericRunsState.key !== genericRunsTargetKey);
  const genericRepostBusy = currentCfdKey !== null && genericRepostBusyKey === currentCfdKey;
  if (cfdReadOf.current !== currentCfdKey && (cfdRuns !== null || genericRunsState.runs.length > 0 || genericRunsState.key !== null || compareIds !== null)) {
    setCfdRuns(null);
    setGenericRunsState({ key: null, runs: [] });
    setCompareIds(null);
  }
  useEffect(() => {
    let live = true;
    const key = currentCfdKey;
    const targetKey = genericRunsTargetKey;
    if (cfdReadOf.current !== key) {
      cfdReadOf.current = key;
      setCfdRead({ state: "loading" });
      setCfdRuns(null);
      setGenericRunsState({ key: null, runs: [] });
      setCompareIds(null);
    }
    if (projectId && active && selected && sameProject) {
      void Promise.all([listComponentStudyTemplates(projectId, active.id, selected.id), listComponentCfdRuns(projectId, active.id, selected.id),
        getComponentReducedModels(projectId, active.id, selected.id),
        listComponentGenericCfdRuns(projectId, active.id, selected.id).catch(() => [] as GenericCfdRun[])])
        .then(([templates, runs, reduced, genericRuns]) => {
          if (live) {
            setCfdRead({ state: "ready", templates: templates.length, runs, reduced });
            setCfdRuns(runs);
            setGenericRunsState({ key: targetKey, runs: genericRuns });
          }
        })
        .catch(() => {
          if (live) {
            setCfdRead({ state: "unavailable" });
            setCfdRuns("unavailable");
            setGenericRunsState({ key: targetKey, runs: [] });
          }
        });
    }
    return () => { live = false; };
  }, [currentCfdKey, genericRunsTargetKey, projectId, active?.id, sameProject, selected?.id, selected?.revision, selectedNode, genericRunsEpoch]);
  // A run started or finished in the Study templates fold shows up in the comparison and the badges without leaving Results.
  const selectedComponentId = selected?.id;
  const onRunsChange = useCallback((runs: CfdRun[]) => {
    if (!selectedComponentId || runs.some((run) => run.component_id !== selectedComponentId)) return;
    setCfdRuns(runs);
    setCfdRead((read) => read.state === "ready" ? { ...read, runs } : read);
  }, [selectedComponentId]);
  const onGenericRunsChange = useCallback((runs: GenericCfdRun[]) => {
    if (!genericRunsTargetKey) return;
    setGenericRunsState((prev) => {
      if (prev.key && prev.key !== genericRunsTargetKey) return prev;
      if (prev.key === genericRunsTargetKey && JSON.stringify(prev.runs) === JSON.stringify(runs)) return prev;
      return { key: genericRunsTargetKey, runs };
    });
  }, [genericRunsTargetKey]);
  const onEditGenericRunConsumed = useCallback(() => setEditGenericRun(null), []);
  const onCompareGeneric = useCallback((ids: string[]) => {
    showViewRef.current({ ...viewRef.current, node: "Results", compareIds: ids }, true);
  }, []);
  const fluidRuns = useFluidRuns(sameProject ? projectId : null, active?.id ?? null, selectedComponentId ?? null, Array.isArray(cfdRuns) ? cfdRuns : null, onRunsChange);
  const showMotion = useCallback((outputs: Parameters<typeof motionOf>[0] | null) => setMotion(outputs ? motionOf(outputs) : null), []);
  const nodeStatus = useCallback((node: DesignNode) => cfdNodeStatus(cfdRead, node), [cfdRead]);
  if (selected) lastPart.current = selected.id;
  const nodeModels = selected?.models.filter((item) => item.node === selectedNode) ?? [];
  const libraryNames = new Map(library.map((item) => [item.id, `${item.name} · ${item.version_label}`]));
  const compatibleModels = library.filter((item) => COMPONENT_NODE_OF_CATEGORY[item.category ?? "calculation"] === selectedNode
    && !nodeModels.some((model) => model.model_version_id === item.id));
  const attachShown = !!active && !!selected && (selectedNode === "Physics" || selectedNode === "Geometry");
  const attachDisabled = !attachShown ? null : busy ? "busy" : modelSelection ? null : compatibleModels.length ? "no_model_chosen" : "no_compatible_model";
  const fieldSliceKey = active && selected ? `${projectId}:${active.id}:${selected.id}` : null;
  const reportFieldSlice = useCallback((state: DesignPanelState) => {
    if (fieldSliceKey) setFieldSlice({ key: fieldSliceKey, state });
  }, [fieldSliceKey]);
  useEffect(() => {
    publishDesignSurface(projectId ? {
      route_id: "design-project", workspace_id: projectId, example: isExampleWorkspace(projectWorkspace),
      version_id: active?.id ?? null, version_label: active?.label ?? null, stage: workshop ? "Workshop" : stage,
      component_id: selected?.id ?? null, component_name: selected?.name ?? null, node: selected ? selectedNode : null,
      panels: {
        components: versions === null ? "loading" : components.length ? "available" : "empty",
        plant_draft: versions === null ? "loading" : plantDraftId ? "available" : plantDraftIds.length > 1 ? "unavailable" : "empty",
        geometry: !selected ? "not_checked" : selected.geometry_candidate_id ? "available" : "empty",
        cfd_runs: !selected ? "not_checked" : cfdPanelState(cfdRead, (read) => read.runs.length),
        cfd_fields: !selected ? "not_checked" : cfdPanelState(cfdRead, (read) => read.runs.filter((run) => run.state === "finished").length),
        reduced_models: !selected ? "not_checked" : cfdPanelState(cfdRead, (read) => read.reduced.length),
        cfd_field_slice: selected && selectedNode === "Results" && flat ? (fieldSlice?.key === fieldSliceKey ? fieldSlice.state : "loading") : "not_checked"
      },
      disabled: attachDisabled ? { [ATTACH_MODEL]: attachDisabled } : {}
    } : null);
  }, [projectId, projectWorkspace, active?.id, active?.label, stage, workshop, selected, selectedNode, versions, components.length, plantDraftId, plantDraftIds.length, cfdRead, fieldSlice, fieldSliceKey, flat, attachDisabled]);
  useEffect(() => () => publishDesignSurface(null), []);
  const parameterEntries = Object.entries(sourceUnit?.params ?? {});
  const deepenable = geometryMapping?.supported ? geometryMapping : null;
  // The inspector heading carries the same status word as the node's tree badge; Parameters also reflect the Process read.
  const inspectorBadge: NodeBadge | null = !selected ? null
    : selectedNode === "Parameters" && selected.source_unit_id
      ? sourceError ? { state: "failed", detail: sourceError } : !sourceUnit ? { state: "checking" }
        : parameterEntries.length ? { state: "ready", detail: "From Process" } : { state: "empty" }
      : cfdNodeStatus(cfdRead, selectedNode) ?? componentNodeStatus(selected, selectedNode);
  const descendants = new Set<string>();
  if (selected) {
    const visit = (id: string) => {
      if (descendants.has(id)) return;
      descendants.add(id);
      components.filter((item) => item.parent_id === id).forEach((item) => visit(item.id));
    };
    visit(selected.id);
  }
  const commitWidths = (next: { left: number; right: number }) => {
    setWidths(next);
    try { window.localStorage.setItem(WIDTH_KEY, JSON.stringify(next)); } catch { /* best-effort visual preference */ }
  };
  const selectNode = (node: DesignNode) => showView({ componentId: selectedId, node,
    stage: node === "Materials" ? "Materials" : node === "Reduced model" ? "Reduced model" : ["Physics", "Mesh", "Results"].includes(node) ? "CFD" : "CAD" });
  const selectComponent = (item: DesignComponent) => showView({ stage: stage === "Plant" ? "CAD" : stage, componentId: item.id, node: stage === "CFD" ? "Results" : stage === "CAD" || stage === "Plant" ? "Parameters" : STAGE_NODE[stage] });
  // Opening a unit reuses its component when one already exists for this version; it is a new entry, so Back returns to Plant.
  const openUnit = async (draftId: string, revision: string, unit: DraftObject, target: Stage = "CAD") => {
    if (!projectId || !active) return;
    setBusy(true); setError(null);
    try {
      const component = await openDesignUnit(projectId, active.id, draftId, revision, unit.id);
      await reload();
      showView({ stage: target, componentId: component.id, node: STAGE_NODE[target] });
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not open the Process unit."); }
    finally { setBusy(false); }
  };

  if (!projectId) return <p>Select a project to open Design.</p>;
  const dynamicMode = stage === "Dynamic";
  // The flowsheet stays put when time is switched on: same draft, same place, one mode more.
  const plantMode = dynamicMode || (stage === "Plant" && !selected);
  const flowDraftId = view.draftId ?? plantDraftId;
  const costsMode = stage === "Costi";
  // The older surfaces read the app workspace, which is this project's first version's data context.
  const firstVersion = active?.id === projectId;
  const c1Example = workspaces.find((item) => item.slug === C1_EXAMPLE_SLUG);
  const offerExample = versions !== null && !components.length && c1Example && c1Example.id !== projectId ? c1Example : null;
  // Examples are case studies of the home project: one picker lists the home's versions and the case studies. A case
  // study stays its own workspace underneath, so picking one (or a home version from one) switches the app project.
  // Values carry their kind because a project's first version shares the project's id.
  const caseStudies = workspaces.filter((item) => isExampleWorkspace(item));
  const inCaseStudy = isExampleWorkspace(projectWorkspace);
  const home = inCaseStudy ? homeProject(workspaces) : projectWorkspace;
  const homeSet = inCaseStudy ? homeVersions : versions;
  const versionLabel = (item: DesignVersion) => `${item.label}${item.profile_role ? ` · ${item.profile_role}` : ""}${item.starts_empty ? " · empty start" : item.source_mode === "fork" ? " · fork" : ""}`;
  // A project switch lands on Plant: the component in the URL belongs to the project left behind.
  const switchProject = (id: string) => {
    setWorkshop(null); onProjectChange(id);
    showView({ stage: "Plant", componentId: null, node: STAGE_NODE.Plant }, true);
  };
  const pickVersion = async (value: string) => {
    const [kind, id] = [value.slice(0, value.indexOf(":")), value.slice(value.indexOf(":") + 1)];
    if (kind === "case") { switchProject(id); return; }
    if (kind === "version" && versions) { await perform(() => activateDesignVersion(projectId, id, versions.active_version_id)); return; }
    if (kind !== "home" || !home || !homeVersions) return;
    setBusy(true); setError(null);
    try {
      if (id !== homeVersions.active_version_id) await activateDesignVersion(home.id, id, homeVersions.active_version_id);
      switchProject(home.id);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Could not open the version."); }
    finally { setBusy(false); }
  };
  const glbArtifactId = active && selected?.geometry_candidate_id && geometryAggregate?.candidate.id === selected.geometry_candidate_id
    ? geometryAggregate.candidate.glb_artifact_id : null;
  const glbUrl = active && selected && glbArtifactId ? bluecadArtifactContentUrl(selected.geometry_workspace_id ?? active.data_workspace_id, glbArtifactId) : null;
  const geometryState = !selected?.geometry_candidate_id ? "none" as const : glbUrl ? "ready" as const : geometryFailed ? "failed" as const
    : geometryAggregate?.candidate.id === selected.geometry_candidate_id ? "undrawn" as const : "loading" as const;
  const space = spaceOf(view);
  const lens = STAGE_LENS[stage] ?? "geometry";
  // The first run chosen is the one on the part, whichever is newer.
  const partRuns = !Array.isArray(cfdRuns) || !sameProject ? [] : compareIds ? compareIds.flatMap((id) => cfdRuns.find((run) => run.run_id === id) ?? []) : comparedRuns(cfdRuns, null);
  const paintedId = useRef<string | null>(null);
  paintedId.current = partRuns.find((run) => run.state === "finished")?.run_id ?? null;
  // A run that starts, here or from the chat, takes the screen; the one before stays as its comparison.
  const startedId = fluidRuns.active?.run_id ?? null;
  useEffect(() => { if (startedId) setCompareIds([startedId, ...(paintedId.current ? [paintedId.current] : [])]); }, [startedId]);
  /** The 3D model opens on the unit selected on the flowsheet, else on the part last worked on, else on one that has a geometry. */
  const openStage = (item: Stage) => {
    setWorkshop(null);
    const model = spaceOf({ stage: item, componentId: null }) === "model";
    if (plantUnit && space === "plant" && model) { void openUnit(plantUnit.draftId, plantUnit.revision, plantUnit.unit, item); return; }
    const part = selectedId ?? (components.find((entry) => entry.id === lastPart.current) ?? components.find((entry) => entry.geometry_candidate_id) ?? components[0])?.id ?? null;
    const kept = space === "plant" && !model && flow && flow.draftId !== plantDraftId ? { draftId: flow.draftId } : {};
    showView({ ...kept, stage: item, componentId: model ? part : item === "Costi" ? selectedId : null, node: STAGE_NODE[item] });
  };
  const openSpace = (next: Space) => { if (next !== space || workshop) openStage(SPACES.find((item) => item.id === next)!.stages[0]); };

  const leftPane = <aside id="design-pane-tree" className="design-project__panel design-project__left" aria-label="Model tree">
    <h2>Componenti</h2>
    <DesignComponentTree components={components} selectedId={selectedId} selectedNode={selectedNode}
      onSelectComponent={selectComponent} onSelectNode={selectNode} nodeStatus={nodeStatus} />
    <form onSubmit={(event) => { event.preventDefault(); if (!active || !newComponent.trim()) return; void perform(async () => { await createDesignComponent(projectId, active.id, newComponent.trim(), selectedId); setNewComponent(""); }); }}>
      <label htmlFor="design-component-name">{selected ? `Aggiungi dentro ${selected.name}` : "Aggiungi un componente"}</label>
      <input id="design-component-name" value={newComponent} maxLength={120} onChange={(event) => setNewComponent(event.target.value)} />
      <button type="submit" disabled={!active || busy || !newComponent.trim()}>Aggiungi</button>
    </form>
    <details className="design-project__fold">
      <summary>Libreria dei modelli</summary>
      {library.length ? <ul className="design-library">{library.map((item) => { const label = libraryLabel(item); return <li key={item.id}>
        <button type="button" className="design-library__row" title={label.full} onClick={() => setWorkshop({ modelId: item.model_spec_id, key: Date.now() })}>
          {label.kind ? <span className="design-library__kind">{label.kind}</span> : null}<span className="design-library__name">{label.name}</span><span className="design-library__version">{label.version}</span>
        </button></li>; })}</ul> : <p className="design-empty">empty</p>}
      <button type="button" disabled={!active} onClick={() => setWorkshop({ modelId: null, key: Date.now() })}>Nuovo modello</button>
      {firstVersion ? <AppLink href="/design/studio" navigate={navigate} {...designTarget("design.link.studio")}>Apri Studio</AppLink> : null}
    </details>
    <details className="design-project__fold">
      <summary>Percorso guidato</summary>
      <GuidedFlowBar workspaceId={active?.data_workspace_id ?? projectId} navigate={navigate} />
    </details>
    <details className="design-project__fold">
      <summary>Versioni</summary>
      <div className="design-project__variant-summary variant-verdicts-summary">
        <h4>Variant stage verdicts</h4>
        <ul className="design-project__stage-verdicts">
          {buildVariantStageSummary({
            benchRuns,
            cfdRuns: Array.isArray(cfdRuns) ? cfdRuns : [],
            hasOpticsUnits: false,
          }).map((sv) => (
            <li key={sv.stage}>
              <span>{sv.stage}</span>
              <span className={`stage-verdict stage-verdict--${sv.latestVerdict ?? "empty"}`}>
                {sv.latestVerdict ?? "empty"}
              </span>
            </li>
          ))}
        </ul>
      </div>
      <form onSubmit={(event) => { event.preventDefault(); if (!versions || !newVersion.trim()) return; void perform(async () => { await createDesignVersion(projectId, newVersion.trim(), versions.active_version_id, emptyVersion ? "empty" : "fork", newVersionRole || null); setNewVersion(""); setNewVersionRole(""); setEmptyVersion(false); }); }}>
        <label htmlFor="design-new-version">New version (forks the current version)</label>
        <input id="design-new-version" value={newVersion} maxLength={80} onChange={(event) => setNewVersion(event.target.value)} />
        <label htmlFor="design-new-version-role">Profilo versione</label>
        <select id="design-new-version-role" value={newVersionRole} onChange={(event) => setNewVersionRole(event.target.value as "prototype" | "target" | "")}>
          <option value="">Senza profilo</option><option value="prototype">prototype (V0)</option><option value="target">target (V1)</option>
        </select>
        <label><input type="checkbox" checked={emptyVersion} onChange={(event) => setEmptyVersion(event.target.checked)} />Start empty instead of forking</label>
        <button type="submit" disabled={!versions || busy || !newVersion.trim()}>{emptyVersion ? "Create empty version" : "Fork version"}</button>
      </form>
      <VersionPareto projectId={projectId} />
      {versions && versions.versions.length > 1 ? <VersionRobustness projectId={projectId} /> : null}
      {versions && versions.versions.length > 1 ? <VersionSimilarity projectId={projectId} versions={versions.versions} activeVersionId={versions.active_version_id} /> : null}
      {versions && versions.versions.length > 0 ? <EvidenceDistance projectId={projectId} versions={versions.versions} activeVersionId={versions.active_version_id} /> : null}
    </details>
  </aside>;

  return <div className="design-project" onInput={(event) => { if ((event.target as HTMLInputElement).type !== "checkbox") writing.current = true; }}>
    <header className="design-project__header" aria-label="Design top bar">
      <div className="design-project__title"><p className="eyebrow">Design</p><h1>{projectName || "Project"}<ExampleBadge workspace={projectWorkspace} /></h1></div>
      <div className="design-project__version">
        <label htmlFor="design-version">Project version</label>
        <select id="design-version" value={versions ? `version:${versions.active_version_id}` : ""} disabled={!versions || busy} {...designTarget("design.version-picker")}
          onChange={(event) => void pickVersion(event.target.value)}>
          {versions ? <>
            {homeSet?.versions.length ? <optgroup label="Versions">
              {homeSet.versions.map((item) => <option key={item.id} value={`${inCaseStudy ? "home" : "version"}:${item.id}`}>{versionLabel(item)}</option>)}
            </optgroup> : null}
            {caseStudies.length ? <optgroup label="Case studies">
              {caseStudies.flatMap((item) => item.id !== projectId ? [<option key={item.id} value={`case:${item.id}`} title={item.name}>{caseStudyLabel(item)}</option>]
                : versions.versions.map((version) => <option key={version.id} value={`version:${version.id}`} title={item.name}>
                  {caseStudyLabel(item)}{versions.versions.length > 1 ? ` · ${versionLabel(version)}` : ""}</option>))}
            </optgroup> : null}
          </> : null}
        </select>
      </div>
      <nav className="design-project__stages" aria-label="Sezioni del progetto" {...designTarget("design.stages")}>
        <div className="design-project__spaces">{SPACES.map((item) => <button key={item.id} type="button" aria-current={space === item.id ? "page" : undefined}
          {...designTarget(SPACE_TARGET[item.id])} onClick={() => openSpace(item.id)}>{item.label}</button>)}
          {active ? <DesignRequirements key={active.id} projectId={projectId} versionId={active.id} place={`${stage}:${selectedId ?? ""}`}
            onOpen={(source, componentId) => showView(source === "process" ? { stage: "Plant", componentId: null, node: STAGE_NODE.Plant }
              : source === "costs" ? { stage: "Costi", componentId: null, node: STAGE_NODE.Costi }
                : { stage: source === "flow" ? "CFD" : "Motion/Mechanics", componentId: componentId ?? selectedId, node: STAGE_NODE[source === "flow" ? "CFD" : "Motion/Mechanics"] })} /> : null}
          {active ? <DesignGovernance key={`gov:${active.id}`} projectId={projectId} versionId={active.id} place={`${stage}:${selectedId ?? ""}`} selectedComponentId={selected?.id ?? null} selectedComponentName={selected?.name ?? null} /> : null}</div>
        {SPACES.filter((item) => item.id === space && item.stages.length > 1).map((item) => <div key={item.id} className="design-project__lenses" role="group" aria-label={item.label}>
          {item.stages.map((entry) => <button key={entry} type="button" aria-current={stage === entry || (space === "model" && stage === "Plant" && entry === "CAD") ? "step" : undefined}
            {...designTarget(STAGE_TARGET[entry as Exclude<Stage, "Costi">])} onClick={() => openStage(entry)}>{STAGE_LABEL[entry]}</button>)}</div>)}
      </nav>
    </header>
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    {offerExample ? <p className="design-project__example-offer">This project has no Design components yet. Open a Process unit from the Plant flowsheet or add a component to start, or explore the worked case study:{" "}
      <button type="button" onClick={() => switchProject(offerExample.id)} {...designTarget("design.example-open")}>Open case study C1</button></p> : null}
    {workshop && active ? <section className="design-project__workshop" aria-label="Workshop">
      <Studio key={`${active.data_workspace_id}:${workshop.key}`} workspaceId={active.data_workspace_id} navigate={navigate}
        engineeringProperties={engineeringProperties} requestedModelId={workshop.modelId} startWizard={!workshop.modelId} embedded contextLabel={`Design · ${active.label}`}
        onExit={() => { setWorkshop(null); void reload(); }} />
    </section> : costsMode ? <div className="design-project__body design-project__body--plant">
      {active && versions ? <DesignEconomicsPanel key={active.id} workspaceId={active.data_workspace_id} components={components}
        projectId={projectId} version={active} versions={versions.versions}
        onRoleChange={async (role) => { await perform(() => updateDesignVersion(projectId, active.id, versions.active_version_id, role)); }} /> : <p>Loading the active version…</p>}
    </div> : plantMode ? <div className={`design-project__body design-project__flow${dynamicMode ? " design-project__flow--time" : ""}`}>
      <section className="design-project__flowsheet" aria-label="Impianto" {...designTarget("design.panel.plant")}>
        {active ? <>
          <div className="design-project__context-links">
            {plantUnit ? <>
              <strong>{plantUnit.unit.tag}</strong>
              <button type="button" onClick={() => openStage("CAD")}>Apri in 3D</button>
              {isTubularUnit(plantUnit.unit) ? <button type="button" onClick={() => { setAxialAsk((value) => ({ count: value.count + 1, draftId: plantUnit.draftId })); showView({ stage: "Dynamic", draftId: plantUnit.draftId, axial: true, componentId: null, node: STAGE_NODE.Dynamic }); }}>Ossigeno lungo il tubo</button> : null}
            </> : <span>Clic per scegliere un'unità, doppio clic per aprirla in 3D</span>}
            <button type="button" className="design-project__context-end" onClick={() => setEnvironmentOpen(true)} {...designTarget("design.link.environment")}>Meteo e mare…</button>
            {firstVersion ? <AppLink href="/design/process" navigate={navigate} {...designTarget("design.link.process-editor")}>Editor completo</AppLink> : null}
          </div>
          <ProcessDraftEditor key={`${active.id}:${flowDraftId ?? "unbound"}`} workspaceId={active.data_workspace_id} initialDraftId={flowDraftId} navigate={navigate} dynamicLink={false} overTime={dynamicMode}
            onOpenUnit={(draftId, revision, unit) => void openUnit(draftId, revision, unit)} onSelectUnit={setPlantUnit} onDraft={reportFlow} unitValues={dynamicMode ? timeValues : null} />
          {environmentOpen ? <Suspense fallback={<p role="status">Apro i profili ambientali…</p>}><EnvironmentPanel workspaceId={active.data_workspace_id} onClose={() => setEnvironmentOpen(false)} /></Suspense> : null}
        </> : <p>Apro la versione…</p>}
      </section>
      {active && dynamicMode ? <DesignDynamicPanel key={active.id} workspaceId={active.data_workspace_id} plantDraftIds={plantDraftIds} requestedDraftId={view.draftId ?? null} axialAsk={!axialAsk.draftId || axialAsk.draftId === flowDraftId ? axialAsk.count : 0}
        flow={flow} onValues={setTimeValues} onChooseDraft={(draftId, replace) => showView({ ...view, draftId }, replace)} onOpenPlant={() => showView({ stage: "Plant", componentId: null, node: STAGE_NODE.Plant })} /> : null}
    </div> : <div className={`design-project__body design-project__body--components${fieldExpanded ? " design-project__body--field" : ""}`}
      style={{ "--design-left": `${widths.left}px`, "--design-right": `${widths.right}px` } as CSSProperties}>
      {leftPane}
      <DesignSplitter label="Resize model tree" controls="design-pane-tree" bounds={LEFT_BOUNDS} side="start" width={widths.left}
        onResize={(left) => setWidths((current) => ({ ...current, left }))} onCommit={(left) => commitWidths({ ...widths, left })}
        onReset={() => commitWidths({ ...widths, left: LEFT_BOUNDS.fallback })} />
      <section id="design-pane-viewport" className="design-project__panel design-project__viewport" aria-label="Component viewport" {...designTarget("design.panel.viewport")}>
        <div className="design-project__viewport-heading"><h2>{selected?.name ?? "Modello 3D"}</h2>
          {selected && selectedNode === "Results" ? <div className="space3d__switch" role="group" aria-label="Come vedere i risultati">
            <button type="button" aria-pressed={!flat} onClick={() => setFlat(false)}>Sul pezzo</button>
            <button type="button" aria-pressed={flat} onClick={() => setFlat(true)} {...designTarget("design.field.section")}>Sezione e confronto</button>
          </div> : null}
          <button type="button" className="design-project__hide" aria-pressed={fieldExpanded} onClick={() => setFieldExpanded((current) => !current)} {...designTarget("design.field.expand")}>{fieldExpanded ? "Mostra il pannello" : "Nascondi il pannello"}</button>
        </div>
        {active && selected && selectedNode === "Results" && flat ? <CfdResultBlocks projectId={projectId} versionId={active.id} componentId={selected.id}
          runs={cfdRuns} chosen={compareIds} onFieldState={reportFieldSlice} />
          : glbUrl && placementMarker && selectedNode === "Geometry" ? <BluecadGlbViewer key={glbUrl} artifactUrl={glbUrl} placementMarker={placementMarker} />
          : active && selected && sameProject ? <DesignPartView projectId={projectId} versionId={active.id} componentId={selected.id} geometryUrl={glbUrl} geometryState={geometryState} lens={lens} runs={partRuns} genericRuns={genericCfdRuns} genericRunsLoading={genericRunsLoading || genericRepostBusy} genericRefreshKey={genericRunsState.key ?? ""} runsRead={!sameProject || cfdRuns === null ? "loading" : cfdRuns === "unavailable" ? "failed" : "ready"} motion={motion}
            follow={fluidRuns.follow} past={fluidRuns.past} problem={fluidRuns.problem} onStop={fluidRuns.stop} onLook={fluidRuns.look}
            compareGenericIds={view.compareIds ?? null}
            onCompareGenericIds={(ids) => showView({ ...view, compareIds: ids }, true)}
            onEditGenericRun={(run) => {
              setEditGenericRun(run);
              if (selectedNode !== "Results") selectNode("Results");
            }}
            onOpenGenericRun={(runId) => showView({ stage: "CFD", componentId: selected.id, node: "Physics", runId })} />
          : <div className="design-project__viewport-empty" role="status">{components.length ? "Scegli un componente a sinistra" : "Apri un'unità dal flowsheet per disegnarla qui"}</div>}
      </section>
      <DesignSplitter label="Resize inspector" controls="design-pane-inspector" bounds={RIGHT_BOUNDS} side="end" width={widths.right}
        onResize={(right) => setWidths((current) => ({ ...current, right }))} onCommit={(right) => commitWidths({ ...widths, right })}
        onReset={() => commitWidths({ ...widths, right: RIGHT_BOUNDS.fallback })} />
      <aside id="design-pane-inspector" className="design-project__panel design-project__inspector" aria-label="Inspector" {...designTarget("design.panel.inspector")}>
        {active && stage === "Materials" ? <DesignMaterialsPanel key={active.id} workspaceId={active.data_workspace_id} /> : null}
        {active && stage === "Motion/Mechanics" ? <DesignMotionPanel workspaceId={active.data_workspace_id} selectedComponent={selected} onResult={showMotion} /> : null}
        {active && stage === "Optics" ? <DesignOpticsPanel workspaceId={active.data_workspace_id} plantDraftId={plantDraftId}
          onOpenTime={(draftId) => showView({ stage: "Dynamic", componentId: null, node: STAGE_NODE.Dynamic, draftId })} /> : null}
        {selected?.source_unit_id && selectedNode === "Parameters" ? <details className="design-project__about"><summary>Process unit</summary><p>Calculated by the plant flowsheet (0D/1D). Geometry, CFD and reduced models are separate.</p></details> : null}
        {selected && stage !== "Motion/Mechanics" && stage !== "Optics" ? <>
          <section aria-label={`${selectedNode} details`}>
            <div className="design-project__node-head"><h3>{NODE_LABEL[selectedNode]}</h3>{inspectorBadge ? <DesignStatus state={inspectorBadge.state} title={inspectorBadge.detail} /> : null}</div>
            {selectedNode === "Geometry" ? <>
              <dl className="design-project__fields">
                <div><dt>BlueCad geometry</dt><dd>{!selected.geometry_candidate_id ? <Empty />
                  : geometryAggregate?.candidate.id === selected.geometry_candidate_id ? (geometryAggregate.candidate.brief_text.slice(0, 80) || "Attached") : "Attached"}</dd></div>
              </dl>
              {selected.geometry_candidate_id ? <details className="design-project__about"><summary>Dettagli</summary><code>{selected.geometry_candidate_id}</code>{selected.geometry_source_draft_revision ? <p>Process source revision: {selected.geometry_source_draft_revision.slice(0, 12)}</p> : null}<p>No CFD run or reduced model is implied.</p></details> : null}
              {firstVersion && selected.geometry_candidate_id ? <AppLink href="/design/bluecad" navigate={navigate} {...designTarget("design.link.bluecad")}>Apri il banco CAD</AppLink> : null}
            </> : selectedNode === "Parameters" ? <>
              <dl className="design-project__fields">
                <div><dt>Source</dt><dd title={selected.source_unit_id ? "Read from this version's Process draft" : undefined}>{selected.source_unit_id ? "Process" : <Empty />}</dd></div>
                <div><dt>Unit</dt><dd>{sourceUnit ? `${sourceUnit.tag} · ${sourceUnit.type}` : <Empty />}</dd></div>
                {parameterEntries.map(([key, value]) => <div key={key}><dt title={key}>{readableKey(key)}</dt><dd>{value.value} {value.unit}
                  {cfdLinksFor(sourceLinks, sourceUnit?.id, key).map((link) => <small key={link.binding_id}> · {cfdNote(link)}</small>)}</dd></div>)}
              </dl>
              {sourceError ? <p role="status" className="design-project__error">{sourceError}</p> : null}
            </> : selectedNode === "Mesh" && active ? <CfdMeshPanel key={`${active.id}:${selected.id}`} projectId={projectId} versionId={active.id} component={selected} onChanged={reload} />
              : selectedNode === "Physics" && active ? <CfdGenericFlowPanel key={`${active.id}:${selected.id}`} projectId={projectId} versionId={active.id} component={selected} onChanged={reload} onRunsChange={onGenericRunsChange} onRepostprocessBusy={(busy) => { const key = `${active.id}:${selected.id}`; setGenericRepostBusyKey((prev) => (busy ? key : prev === key ? null : prev)); }} initialRunId={view.runId} />
              : selectedNode === "Results" ? <>
                {flat ? <CfdRunPicker runs={cfdRuns} chosen={compareIds} onChoose={setCompareIds} />
                  : active ? <FluidSetup key={`${active.id}:${selected.id}`} projectId={projectId} versionId={active.id} component={selected} runs={Array.isArray(cfdRuns) ? cfdRuns : cfdRuns === "unavailable" ? [] : null}
                    shown={partRuns[0]} compared={partRuns[1]} onChoose={setCompareIds} onSaved={reload} onStarted={fluidRuns.refresh} onOpenNode={selectNode}
                    genericRuns={genericCfdRuns} selectedGenericRunId={view.compareIds?.[0] ?? null} editGenericRun={editGenericRun} onEditGenericRunConsumed={onEditGenericRunConsumed}
                    onGenericRunsChange={onGenericRunsChange} onCompareGeneric={onCompareGeneric} /> : null}
                {firstVersion ? <AppLink href="/design/studies" navigate={navigate} {...designTarget("design.link.studies")}>Apri gli studi</AppLink> : null}</>
              : null}
          </section>
          {active && selectedNode === "Reduced model" ? <ReducedModelsPanel projectId={projectId} versionId={active.id} component={selected}
            draftRevision={selected.source_draft_id ? sourceRevision : null}
            onChanged={reload} /> : null}
          {active && selectedNode === "Results" ? <details key={selected.id} className="design-project__fold" onToggle={(event) => setRecordsOpen(event.currentTarget.open)}><summary>Registro completo e modello ridotto</summary>
            {recordsOpen ? <StudyTemplatesPanel projectId={projectId} versionId={active.id} component={selected}
              onChanged={async () => { await reload(); }} onRunsChange={onRunsChange} /> : null}</details> : null}
          {active && (selectedNode === "Physics" || selectedNode === "Geometry" || selectedNode === "Materials") ? <section aria-label={`${selectedNode} Studio models`}>
            <h4>Studio models</h4>
            {nodeModels.length ? <ul>{nodeModels.map((item) => <li key={item.model_version_id} title={`Studio ${item.category} · source ${item.source_sha256.slice(0, 12)}`}>
              {libraryNames.get(item.model_version_id) ?? "Studio model"}
            </li>)}</ul> : <p><Empty /></p>}
            <form onSubmit={(event) => {
              event.preventDefault();
              if (!modelSelection) return;
              void perform(async () => { await attachDesignModel(projectId, active.id, selected, modelSelection); setModelSelection(""); });
            }}>
              <label htmlFor="design-node-model">Attach Studio model</label>
              <select id="design-node-model" value={modelSelection} disabled={!compatibleModels.length} onChange={(event) => setModelSelection(event.target.value)}>
                <option value="">{compatibleModels.length ? "Choose a model" : "empty"}</option>
                {compatibleModels.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.version_label}</option>)}
              </select>
              <button type="submit" disabled={busy || !modelSelection} title={compatibleModels.length ? undefined : "No compatible model in this version's Library"} {...designTarget(ATTACH_MODEL)}>Attach model</button>
              <details className="design-project__about"><summary>Dettagli</summary><p>Published Studio models of this node's kind attach here. Process unit models and procedures attach to Plant through Process.</p></details>
            </form>
          </section> : null}
          {selectedNode === "Geometry" && active ? <DesignFeatureInspector projectId={projectId} versionId={active.id} component={selected}
            draftRevision={selected.source_draft_id ? sourceRevision : null} disabled={busy || Boolean(selected.source_draft_id && !sourceRevision)}
            onApplied={reload} onMarkerChange={setPlacementMarker} /> : null}
          {selectedNode === "Geometry" && active ? <form onSubmit={(event) => {
            event.preventDefault();
            if (!geometrySelection || (selected.source_draft_id && !sourceRevision)) return;
            void perform(() => attachDesignGeometry(projectId, active.id, selected, geometrySelection,
              selected.source_draft_id ? sourceRevision : null));
          }}>
            <label htmlFor="design-geometry-candidate">Attach BlueCad candidate</label>
            <select id="design-geometry-candidate" value={geometrySelection} disabled={!geometryCandidates.length} onChange={(event) => setGeometrySelection(event.target.value)}>
              <option value="">{geometryCandidates.length ? "Choose a candidate" : "empty"}</option>
              {geometryCandidates.map((item) => <option key={item.id} value={item.id} title={item.id}>{item.brief_text.slice(0, 80)}</option>)}
            </select>
            <button type="submit" disabled={busy || !geometrySelection || Boolean(selected.source_draft_id && !sourceRevision)}
              title={geometryCandidates.length ? undefined : "No validated BlueCad candidate in this version"}>Attach geometry</button>
          </form> : null}
          {selectedNode === "Geometry" && active && selected.source_unit_id ? <form aria-label="Geometry from Process" onSubmit={(event) => {
            event.preventDefault();
            const wall = Number(wallMm);
            if (!geometryMapping?.supported || !(wall > 0)) return;
            void perform(() => deepenDesignGeometry(projectId, active.id, selected, wall, geometryMapping.draft_revision));
          }}>
            <div className="design-project__node-head"><h4>From Process</h4>
              <DesignStatus state={!geometryMapping ? "checking" : geometryMapping.supported ? "ready" : "empty"}
                title={geometryMapping && !geometryMapping.supported ? readableProse(geometryMapping.basis) : undefined} /></div>
            <dl className="design-project__fields">
              <div><dt>Template</dt><dd>{deepenable?.template ?? <Empty />}</dd></div>
              <div><dt>Inner Ø</dt><dd>{deepenable?.inner_d_mm != null ? `${deepenable.inner_d_mm.toFixed(2)} mm` : <Empty />}</dd></div>
              <div><dt>Length</dt><dd>{deepenable?.length_mm != null ? `${deepenable.length_mm.toFixed(1)} mm` : <Empty />}</dd></div>
              {deepenable?.segment_count ? <>
                <div><dt>Runs</dt><dd>{deepenable.segment_count} × {deepenable.segment_length_mm?.toFixed(1)} mm</dd></div>
                <div><dt>Bend radius</dt><dd>{deepenable.bend_radius_mm?.toFixed(0)} mm</dd></div>
              </> : null}
            </dl>
            <label htmlFor="design-geometry-wall">Wall thickness (mm)</label>
            <NumericInput id="design-geometry-wall" min={0.5} max={100} value={wallMm} onValueChange={setWallMm} />
            <button type="submit" disabled={busy || !deepenable || !(Number(wallMm) > 0)}
              title={deepenable ? undefined : "This Process unit has no BlueCad template"}>Generate and attach geometry</button>
            {geometryMapping ? <details className="design-project__about"><summary>Dettagli</summary>
              <p>{geometryMapping.unit_type} → BlueCad {geometryMapping.template ?? "(none)"} template. {readableProse(geometryMapping.basis)}</p>
              {geometryMapping.supported ? <p>Wall thickness is not a Process parameter.</p> : null}</details> : null}
          </form> : null}
          {active && selectedNode === "Parameters" ? <form onSubmit={(event) => { event.preventDefault(); if (!editName.trim()) return;
            void perform(() => editDesignComponent(projectId, active.id, selected, editName.trim(), editParent || null));
          }}>
            <h3>Edit {selected.name}</h3>
            <label htmlFor="design-edit-name">Name</label>
            <input id="design-edit-name" value={editName} maxLength={120} onChange={(event) => setEditName(event.target.value)} />
            <label htmlFor="design-edit-parent">Parent component</label>
            <select id="design-edit-parent" value={editParent} onChange={(event) => setEditParent(event.target.value)}>
              <option value="">Plant</option>
              {components.filter((item) => !descendants.has(item.id)).map((item) =>
                <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
            <button type="submit" disabled={busy || !editName.trim() ||
              (editName.trim() === selected.name && editParent === (selected.parent_id ?? ""))}>Save component</button>
          </form> : null}
        </> : null}
        {selected && active && projectId && selectedNode === "Parameters" ? <FmeaRegulationsFold projectId={projectId}
          versionId={active.id} component={selected} /> : null}
        {!selected && !["Materials", "Motion/Mechanics", "Optics"].includes(stage) ? <p className="design-empty">Scegli un componente a sinistra</p> : null}
      </aside>
    </div>}
  </div>;
}
