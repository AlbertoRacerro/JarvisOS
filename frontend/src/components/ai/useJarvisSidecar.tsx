import { useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { ArrowsInLineHorizontal, ArrowsInSimple, ArrowsOutLineHorizontal, ArrowUp, ChatCircleDots, Copy, Info, PencilSimple, X } from "@phosphor-icons/react";

import { API_BASE_URL } from "../../api/client";
import { composerHeaders, composerVerified, subscribeComposerSession } from "../../api/composerSession";
import type { KnowledgeContextPreview } from "../../api/knowledgeActions";
import { announceDesignCfdChanged } from "../../api/designProject";
import { applyWorkspaceAction, dismissWorkspaceAction, getSurfaceBrief, getWorkspaceAction, undoWorkspaceAction, WorkspaceActionRequestError, type ActionOutcome, type SurfaceRef } from "../../api/workspaceActions";
import { currentProcessSurface, listenForProcessSurface, publishJarvisChange, publishJarvisScreen, publishJarvisWorking, publishWorkspaceAction } from "../../app/workspaceActionSurface";
import { followedScreen, mayFollow } from "../../app/jarvisPlayback";
import { pushHistoryEntry } from "../../app/navHistory";
import type { StageSelection } from "../../app/selection";
import {
  addSimulatedConversationFeedback,
  getSimulatedConversation,
  listSimulatedConversations,
  type SimulatedConversationDetail,
  type SimulatedConversationSummary,
  type SimulatedConversationTurn,
} from "../../api/simulatedConversations";
import {
  ThreadsRequestError,
  confirmCloudEscalation,
  draftInteractionEscalation,
  draftRelayEscalation,
  escalateInteraction,
  escalateWithRelay,
  getConversationOptions,
  getRelayStatus,
  listCloudEscalations,
  listRelayRuns,
  submitRelayRun,
  type CloudEscalation,
  type EscalationDraft,
  type RelayEscalationDraft,
  type ConversationRoute,
  type HermesRoleOption,
  type RelayRunRead,
  type RelayStatus,
  listThreads,
  getThread,
  createThread,
  previewThreadContext,
  submitThreadInteraction,
  type ContextPackPreview,
  type ContextSelection,
  type ThreadDetail,
  type ThreadInteraction,
  type ThreadSummary,
  type TurnPlan,
  type LiveStep,
  type NumberProvenance,
  type NumberProvenanceEntry,
  type ConsultBlock
} from "../../api/threads";
import { RunningAnswer } from "./RunningAnswer";
import { commandOf, matchingCommands, type SlashCommand } from "./slashCommands";
import { answerNow, sendNote, stopThread, type ActiveModel, type Effort, type Thinking } from "../../api/chatTools";
import {
  activateLocalModel,
  readLocalModels,
  readLocalWorkerPause,
  setLocalWorkerPause,
  unloadLocalModel,
  type LocalModels,
  type LocalWorkerPauseStatus,
} from "../../api/llamaRuntime";
import { useDictation } from "../bubu/useDictation";
import AnswerText from "./AnswerText";
import { AttachmentChips, useChatAttachments, type ChatAttachment } from "./chatAttachments";
import { AttachButton, DictateButton, EffortControl, StopButton, storedEffort, storeEffort } from "./chatComposer";
import { ChatHud, LiveTokens, ThinkingBox, useLiveUsage } from "./ChatHud";
import { NumberCheckNote, WayLabels } from "./AnswerChecks";
import { compactTokens, estimateTokens, MAX_KEPT_SENT, seenInputs } from "./chatPresentation";
import { JarvisSees, type SeenItem } from "./JarvisSees";
import { KeepAnswer, useKeptAnswers } from "./keptAnswers";
import ConsultCard from "./ConsultCard";
import { publishBubuConversation, publishBubuFailedPrompt, publishBubuRelayEnabled, registerBubuHandlers, type BubuExtras, type BubuTurn } from "../bubu/conversationStore";
import { useGuidedTourActive } from "../bubu/guidedTourActivity";
import { SidecarChrome } from "../shell/ContextualSidecar";
import { ContextMenu, MenuButton, useContextMenu, type ContextMenuItem } from "../ui/ContextMenu";
import JarvisMessageText from "./JarvisMessageText";
import WorkspaceActionCards from "./WorkspaceActionCards";
import { ResearchJobsControls } from "./ResearchJobsPanel";
import { buildSurfaceRef, isToolCallShaped, relayFailureMessage, type ProcessSurface } from "./workspaceActionPresentation";
import { modelDisplayName } from "./modelDisplayName";
import { cloudFailureMessage, formatMoney, sortCreatedChronologically } from "./sidecarPresentation";
import "./JarvisSidecar.css";

const DEFAULT_SELECTION: ContextSelection = {};
const KNOWLEDGE_ROUTES = new Set(["memory-project-basis", "memory-models", "memory-literature"]);
const TERMINAL_FLOW_STATES = new Set(["complete", "partial_terminal", "failed_terminal", "cancelled_terminal"]);
const RESPONDER_STORAGE_KEY = "jarvisos.jarvis.responder";
const WIDE_STORAGE_KEY = "jarvisos.jarvis.wide";

const DEFAULT_ROLES: HermesRoleOption[] = [
  {
    role_id: "isaac",
    display_name: "Isaac",
    purpose: "Scientific reasoning colleague; analytical problem solving and theory.",
    route: "local:llamacpp",
    model_id: "default",
    available: false,
    unavailable_reason: "Checking role model availability.",
  },
  {
    role_id: "gregor",
    display_name: "Gregor",
    purpose: "Scientific internet researcher (runs with existing broker tools until web research is brokered).",
    route: "local:llamacpp",
    model_id: "default",
    available: false,
    unavailable_reason: "Checking role model availability.",
  },
  {
    role_id: "q",
    display_name: "Q",
    purpose: "Tool-using agent for workspace operations and procedure execution.",
    route: "local:llamacpp",
    model_id: "default",
    available: false,
    unavailable_reason: "Checking role model availability.",
  },
  {
    role_id: "alfred",
    display_name: "Alfred",
    purpose: "Mail, calendar, and documents assistant (runs with existing broker tools until mail and calendar are brokered).",
    route: "local:llamacpp",
    model_id: "default",
    available: false,
    unavailable_reason: "Checking role model availability.",
  },
];

function productDisplayText(text: string): string {
  return text.replace(/\bBLUECAD\b/g, "BlueCad");
}

function requestId(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `jarvis-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

type PendingSubmit = Readonly<{
  workspaceId: string;
  threadId: string;
  requestId: string;
  prompt: string;
  contextEnabled: boolean;
  expectedDigest: string | null;
  routeClass: string;
  knowledgeContext: KnowledgeContextPreview | null;
  surfaceContext: SurfaceRef | null;
  extras?: BubuExtras;
  roleId?: string | null;
  sheldonMode?: boolean;
  effort: Effort | null;
  files: { name: string; text: string }[];
  kept: string[];
  attachmentKey: string;
}>;

type InFlight = Readonly<{
  workspaceId: string;
  threadId: string | null;
  requestId: string | null;
  prompt: string;
  routeClass: string;
  startedAt: number;
  roleId?: string | null;
  sheldonMode?: boolean;
}>;

function selectionIdentity(selection: StageSelection | null): string {
  if (selection === null) return "none";
  if (selection.kind === "record") {
    return `record:${selection.ref.workspaceId}:${selection.ref.resource}:${selection.ref.recordId}`;
  }
  return `geometry:${selection.viewerSessionId}:${selection.ephemeralObjectId}`;
}

function routeUsable(route: ConversationRoute | undefined): boolean {
  if (!route) return false;
  if (route.execution_class === "synthetic") return true;
  if (route.availability.reason_code === "LLAMACPP_AUTH_REQUIRED") return false;
  return Boolean(route.availability.runtime_reachable && (route.execution_class === "agent" || route.availability.model_installed));
}

function responderLabel(route: ConversationRoute): string {
  if (route.execution_class === "agent") return "Agente Jarvis";
  if (route.execution_class === "synthetic") return "Risposte di prova, non AI";
  return `${modelDisplayName(route.model_id)} · diretto`;
}

function preferredRoute(routes: ConversationRoute[], current: string): string {
  if (current === "hermes:agent" && routes.some(route => route.route_class === current)) return current;
  if (routes.some(route => route.route_class === current && routeUsable(route))) return current;
  let stored: string | null = null;
  try { stored = window.localStorage.getItem(RESPONDER_STORAGE_KEY); } catch { stored = null; }
  const usable = routes.filter(routeUsable);
  return usable.find(route => route.route_class === stored)?.route_class
    ?? usable.find(route => route.execution_class === "agent")?.route_class
    ?? usable.find(route => route.execution_class === "local_compute")?.route_class
    ?? usable[0]?.route_class
    ?? routes.find(route => route.route_class === current)?.route_class
    ?? "";
}

type Readiness = Readonly<{ tone: "ready" | "busy" | "warning" | "down"; label: string; detail: string }>;

function readiness(route: ConversationRoute | undefined, role: HermesRoleOption | undefined, optionsError: boolean, loaded: boolean): Readiness {
  if (optionsError) return { tone: "down", label: "Non raggiungibile", detail: "Il server di JarvisOS non risponde. Forse si sta riavviando: riprovo da solo." };
  if (!loaded) return { tone: "busy", label: "Controllo", detail: "Controllo chi può rispondere…" };
  if (!route) return { tone: "down", label: "Non disponibile", detail: "Su questo computer non è configurato nessun modello." };
  if (route.execution_class === "agent") {
    if (role && !role.available) {
      return role.reason_code === "LLAMACPP_LOADING"
        ? { tone: "busy", label: "Carico il modello", detail: role.unavailable_reason ?? "Il modello si sta caricando." }
        : { tone: "warning", label: "Modello non disponibile", detail: role.unavailable_reason ?? "Il modello di questo ruolo non è disponibile." };
    }
    if (!route.availability.runtime_reachable) return { tone: "down", label: "Non disponibile", detail: route.availability.message };
    return { tone: "ready", label: "Pronto", detail: route.availability.model_loaded ? "L'agente gira sul modello locale." : "L'agente parte con il primo messaggio (pochi secondi)." };
  }
  if (route.execution_class === "synthetic") return { tone: "warning", label: "Prova", detail: "Risposte preparate per le prove, non di un'AI." };
  if (!routeUsable(route)) return { tone: route.availability.reason_code === "LLAMACPP_LOADING" ? "busy" : "down", label: route.availability.reason_code === "LLAMACPP_LOADING" ? "Carico il modello" : "Non disponibile", detail: route.availability.message };
  return { tone: "ready", label: "Pronto", detail: `Risponde direttamente il modello locale ${modelDisplayName(route.model_id)}.` };
}

const STEP_STATUS: Readonly<Record<string, string>> = { succeeded: "fatto", refused: "rifiutato", failed: "non riuscito", running: "in corso", started: "in corso" };

function relativeTime(iso: string): string {
  const seconds = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return "adesso";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min fa`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h fa`;
  return new Date(iso).toLocaleDateString("it-IT");
}

function outcomeNotice(interaction: ThreadInteraction): string | null {
  if (interaction.terminal_reason === "stopped_by_user") return "Hai fermato questa risposta.";
  if (interaction.terminal_reason === "server_restarted") return "JarvisOS si è riavviato durante la risposta. Scrivi «continua»: riparte da quello che aveva già letto.";
  if (interaction.flow_state === "partial_terminal") {
    return interaction.terminal_reason === "output_length_limit" || interaction.terminal_reason === "length"
      ? "La risposta si è fermata al limite di lunghezza. Puoi farla continuare."
      : "La risposta si è interrotta. Puoi riprovare o farla continuare da qui.";
  }
  // A failed Hermes agent turn closes its reservation flow as cancelled with reason agent_failed.
  if (interaction.flow_state === "failed_terminal" || interaction.terminal_reason === "agent_failed") {
    if (interaction.terminal_reason?.endsWith("output_budget_exhausted")) return "Il modello ha usato tutto lo spazio per ragionare e non ha scritto la risposta. Prova con una domanda più diretta.";
    return "Jarvis non è riuscito a rispondere. Controlla che il modello sia disponibile e riprova.";
  }
  if (interaction.flow_state === "cancelled_terminal") return "Richiesta annullata.";
  return null;
}

function relayRunTone(state: RelayRunRead["state"]): Readiness["tone"] {
  if (state === "queued" || state === "running") return "busy";
  if (state === "completed") return "ready";
  return "down";
}

function EscalateControl({ disabled, onRelay, onApi }: Readonly<{ disabled: boolean; onRelay(): void; onApi(): void }>) {
  const menu = useContextMenu();
  const moreRef = useRef<HTMLButtonElement | null>(null);
  const items: ContextMenuItem[] = [
    { id: "relay", label: "Chiedi con Relay", hint: "Subscription-backed cloud agent · no API charge", onSelect: onRelay },
    { id: "api", label: "Chiedi con chiave API…", hint: "A consumo, con tetto di spesa e approvazione", onSelect: onApi }
  ];
  return <span className="jarvis-escalate">
    <button type="button" className="jarvis-link-button" disabled={disabled} onClick={onRelay} title="Chiedi a un modello più forte tramite Relay (tasto destro per altre opzioni)" {...menu.targetProps}>Modello più forte</button>
    <button
      ref={moreRef}
      type="button"
      className="ui-menu-button jarvis-escalate__more"
      aria-label="Altre opzioni"
      title="Altre opzioni"
      aria-haspopup="menu"
      aria-expanded={menu.at !== null}
      disabled={disabled}
      onClick={(event) => (menu.at ? menu.close() : menu.openFrom(event.currentTarget))}
    ><span aria-hidden="true">▾</span></button>
    <ContextMenu label="Altre opzioni" items={items} at={menu.at} onClose={menu.close} triggerRef={moreRef} />
  </span>;
}

function SidecarChromeActions() {
  const chrome = useContext(SidecarChrome);
  if (!chrome) return null;
  return <>
    {chrome.shrink ? <button type="button" className="jarvis-icon-button" onClick={chrome.shrink} aria-label="Riduci a fumetto" title="Riduci a fumetto: legge lo schermo e indica le cose"><ArrowsInSimple size={15} aria-hidden="true" /></button> : null}
    <button type="button" className="jarvis-icon-button" onClick={chrome.close} aria-label="Chiudi Jarvis" title="Chiudi"><X size={15} aria-hidden="true" /></button>
  </>;
}

function ResponderMenu({ items, children, disabled }: Readonly<{ items: ContextMenuItem[]; children: ReactNode; disabled: boolean }>) {
  const chrome = useContext(SidecarChrome);
  const menuItems = [
    ...items,
    ...(chrome ? [{ id: "show-properties", label: "Mostra proprietà", onSelect: chrome.toggleProperties }] : [])
  ];
  return <MenuButton label="Chi risponde" items={menuItems} className="jarvis-chip" disabled={disabled}>{children}</MenuButton>;
}

function CopyButton({ text }: Readonly<{ text: string }>) {
  const [copied, setCopied] = useState(false);
  return <button type="button" className="jarvis-icon-button" aria-label="Copia risposta" title="Copia risposta" onClick={() => {
    void navigator.clipboard.writeText(text).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1500); }).catch(() => {});
  }}><Copy size={13} aria-hidden="true" />{copied ? <span role="status">Copiata</span> : null}</button>;
}

function accessModeLabel(accessMode: "repository" | "derivative"): string {
  return accessMode === "repository" ? "real repository (read-write clone)" : "derivative workspace, no source";
}

function failureMessage(caught: unknown): string {
  if (caught instanceof ThreadsRequestError) {
    if (caught.status === 503) return "Jarvis è occupato o si sta avviando. Il messaggio è salvo: rimandalo tra poco.";
    return `Jarvis could not complete this request (server error ${caught.status}). Your message is kept; sending it again is safe and will not duplicate it.`;
  }
  return "Il server di JarvisOS non ha risposto. Il messaggio è salvo: puoi rimandarlo senza duplicarlo.";
}

/** A message written while Jarvis was busy, with everything it needs to leave by itself. */
type QueuedMessage = Readonly<{ id: number; workspaceId: string; threadId: string | null; text: string; ready: readonly ChatAttachment[]; effort: Effort | null; page: SurfaceRef | null; kept: string[] }>;
const MAX_PROMPT_CHARS = 200_000;
const ATTACHED_NOTE = /\n\n\[Attached: [^\]]*\]$/;
const FILE_CHARS_PER_WINDOW_TOKEN = 1.5; // files get half of the window, about three characters per token

/** The user's words, not a command: the model hears that this way of working was not meant. */
const dropWay = (threadId: string, way: string) => sendNote(threadId, `Risposta normale, senza «${way}».`).then((sent) => sent.accepted);

const FOLLOWED_KEY = "jarvis-followed-pages";
/** The pages already opened by themselves for this message. */
function openedFor(id: string): string[] {
  try {
    const kept = JSON.parse(sessionStorage.getItem(FOLLOWED_KEY) ?? "null") as { id?: string; pages?: string[] } | null;
    return kept?.id === id && Array.isArray(kept.pages) ? kept.pages : [];
  } catch { return []; }
}

const ASK_BEFORE_CHANGES_KEY = "jarvis.chat.askBeforeChanges";

export function useJarvisSidecar(
  workspaceId: string | null,
  routeId: string,
  selection: StageSelection | null,
  contextualContent?: ReactNode,
  knowledgeContext?: KnowledgeContextPreview | null,
  pinnedContent?: ReactNode,
  studioModelId: string | null = null,
  search = ""
): ReactNode {
  const [threads, setThreads] = useState<ThreadSummary[]>([]);
  const [selectedThreadId, setSelectedThreadId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ThreadDetail | null>(null);
  const [simulatedConversations, setSimulatedConversations] = useState<SimulatedConversationSummary[]>([]);
  const [simulatedHistoryError, setSimulatedHistoryError] = useState<string | null>(null);
  const [selectedSimulatedId, setSelectedSimulatedId] = useState<string | null>(null);
  const [simulatedDetail, setSimulatedDetail] = useState<SimulatedConversationDetail | null>(null);
  const [simulatedLoading, setSimulatedLoading] = useState(false);
  const [simulatedError, setSimulatedError] = useState<string | null>(null);
  const [feedbackDrafts, setFeedbackDrafts] = useState<Record<string, string>>({});
  const [feedbackSavingKey, setFeedbackSavingKey] = useState<string | null>(null);
  const [preview, setPreview] = useState<ContextPackPreview | null>(null);
  const [projectPackEnabled, setContextEnabled] = useState(false);
  const [routes, setRoutes] = useState<ConversationRoute[]>([]);
  const [hermesRoles, setHermesRoles] = useState<HermesRoleOption[]>(DEFAULT_ROLES);
  const [selectedRoleId, setSelectedRoleId] = useState<string>("isaac");
  const [sheldonMode, setSheldonMode] = useState<boolean>(false);
  const [processSurface, setProcessSurface] = useState<ProcessSurface>(() => currentProcessSurface());
  const [surfaceBrief, setSurfaceBrief] = useState<Awaited<ReturnType<typeof getSurfaceBrief>> | null>(null);
  const guidedTourActive = useGuidedTourActive();
  const [surfaceBriefRefresh, setSurfaceBriefRefresh] = useState(0);
  const [routesLoaded, setRoutesLoaded] = useState(false);
  const [routeClass, setRouteClass] = useState("");
  const [optionsError, setOptionsError] = useState(false);
  const [activeModel, setActiveModel] = useState<ActiveModel | null>(null);
  const [localModels, setLocalModels] = useState<LocalModels | null>(null);
  const [switchingModelId, setSwitchingModelId] = useState<string | null>(null);
  const [unloadingModel, setUnloadingModel] = useState<boolean>(false);
  const [workerPause, setWorkerPause] = useState<LocalWorkerPauseStatus | null>(null);
  const [togglingWorkerPause, setTogglingWorkerPause] = useState<boolean>(false);
  const [effort, setEffort] = useState<Effort | null>(storedEffort);
  const [wide, setWide] = useState(() => { try { return window.localStorage.getItem(WIDE_STORAGE_KEY) === "1"; } catch { return false; } });
  const [queue, setQueue] = useState<QueuedMessage[]>([]);
  const [queuePaused, setQueuePaused] = useState(false);
  const [sendingQueued, setSendingQueued] = useState<number | null>(null);
  const queueIds = useRef(0);
  const [stopping, setStopping] = useState(false);
  const [historyQuery, setHistoryQuery] = useState("");
  const [dropping, setDropping] = useState(false);
  const attachments = useChatAttachments();
  const kept = useKeptAnswers(workspaceId);
  const [pageShared, setPageShared] = useState(true);
  useEffect(() => setPageShared(true), [workspaceId]);
  const activeKnowledge = knowledgeContext?.workspace_id === workspaceId && knowledgeContext.route_id === routeId ? knowledgeContext : null;
  const contextEnabled = projectPackEnabled && !activeKnowledge;
  const activeRoute = routes.find(route => route.route_class === routeClass);
  const activeRouteAvailable = routeUsable(activeRoute);
  const isAgent = activeRoute?.execution_class === "agent";
  const currentRoleOption = hermesRoles.find(r => r.role_id === selectedRoleId) ?? hermesRoles[0] ?? DEFAULT_ROLES[0];
  const roleAvailable = !isAgent || (currentRoleOption ? currentRoleOption.available : true);
  const effectiveRouteAvailable = activeRouteAvailable && roleAvailable;
  const roleUnavailableReason = isAgent && currentRoleOption && !currentRoleOption.available
    ? (currentRoleOption.unavailable_reason ?? `The configured model for ${currentRoleOption.display_name} is unavailable.`)
    : null;

  const refreshOptionsAndModels = useCallback(() => {
    return Promise.all([
      getConversationOptions().then(result => {
        setRoutes(result.routes);
        setActiveModel(result.active_model ?? null);
        const incomingRoles = result.roles ?? result.routes.find(r => r.execution_class === "agent")?.roles;
        if (incomingRoles && incomingRoles.length > 0) {
          setHermesRoles(incomingRoles);
        }
        setRoutesLoaded(true);
        setOptionsError(false);
        setRouteClass(current => preferredRoute(result.routes, current));
      }).catch(() => { setOptionsError(true); }),
      readLocalModels().then(result => {
        setLocalModels(result);
        setSwitchingModelId(current => {
          if (!current) return null;
          const target = result.models.find(item => item.id === current);
          if (!target) return null;
          if (target.state === "ready" || target.state === "failed" || target.state === "requires host start") {
            return null;
          }
          return current;
        });
      }).catch(() => {}),
      readLocalWorkerPause().then(result => {
        setWorkerPause(result);
      }).catch(() => {}),
    ]);
  }, []);

  const anyLocalModelLoading = Boolean(
    switchingModelId
    || workerPause?.checkpointing
    || localModels?.models.some(item => item.id === localModels.active_id && item.state === "loading")
  );

  useEffect(() => {
    void refreshOptionsAndModels();
    const timer = window.setInterval(() => { void refreshOptionsAndModels(); }, anyLocalModelLoading ? 2000 : 5000);
    return () => { window.clearInterval(timer); };
  }, [refreshOptionsAndModels, anyLocalModelLoading]);

  const switchLocalModel = useCallback(async (modelId: string) => {
    if (switchingModelId) return;
    setSwitchingModelId(modelId);
    setError(null);
    try {
      const nextStatus = await activateLocalModel(modelId);
      await refreshOptionsAndModels();
      if (nextStatus.reason_code && !["LLAMACPP_LOADING", "LLAMACPP_RECOVERING"].includes(nextStatus.reason_code)) {
        setError(nextStatus.message || `Cambio modello non riuscito (${nextStatus.reason_code}).`);
        setSwitchingModelId(null);
      } else if (nextStatus.model_loaded && nextStatus.runtime_reachable) {
        setSwitchingModelId(null);
      }
    } catch (caught) {
      setSwitchingModelId(null);
      setError(caught instanceof Error ? caught.message : "Impossibile cambiare il modello locale.");
      void refreshOptionsAndModels();
    }
  }, [switchingModelId, refreshOptionsAndModels]);

  const toggleWorkerPause = useCallback(async (paused: boolean, unload = false) => {
    if (togglingWorkerPause) return;
    setTogglingWorkerPause(true);
    setError(null);
    try {
      const next = await setLocalWorkerPause(paused, unload);
      setWorkerPause(next);
      void refreshOptionsAndModels();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Impossibile aggiornare la pausa dei worker locali.");
    } finally {
      setTogglingWorkerPause(false);
    }
  }, [togglingWorkerPause, refreshOptionsAndModels]);

  const unloadCurrentModel = useCallback(async () => {
    if (unloadingModel) return;
    setUnloadingModel(true);
    setError(null);
    try {
      await unloadLocalModel();
      await refreshOptionsAndModels();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Impossibile scaricare il modello dalla GPU.");
    } finally {
      setUnloadingModel(false);
    }
  }, [unloadingModel, refreshOptionsAndModels]);

  // Relay availability and the allowed agent list are host configuration, not
  // per-workspace state; fetch once and let the agent select pick up a default.
  useEffect(() => {
    let alive = true;
    void getRelayStatus().then(result => {
      if (!alive) return;
      setRelayStatus(result);
      setRelayAgent(current => current || result.agents[0] || "");
    }).catch(() => { if (alive) setRelayStatus(null); });
    return () => { alive = false; };
  }, []);
  const [previewNonce, setPreviewNonce] = useState(0);
  const [prompt, setPrompt] = useState("");
  const [pending, setPending] = useState<PendingSubmit | null>(null);
  const [inFlight, setInFlight] = useState<InFlight | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [loadingThreads, setLoadingThreads] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [cloudResults, setCloudResults] = useState<CloudEscalation[]>([]);
  const [cloudSource, setCloudSource] = useState<string | null>(null);
  const [cloudDraft, setCloudDraft] = useState<EscalationDraft | null>(null);
  const [cloudEditText, setCloudEditText] = useState("");
  const [cloudFamily, setCloudFamily] = useState("");
  const [cloudWorking, setCloudWorking] = useState(false);
  const [cloudPendingStarted, setCloudPendingStarted] = useState<number | null>(null);
  const [relaySource, setRelaySource] = useState<string | null>(null);
  const [relayDraft, setRelayDraft] = useState<RelayEscalationDraft | null>(null);
  const [relayEditText, setRelayEditText] = useState("");
  const [relaySendImages, setRelaySendImages] = useState(true);
  const [relayEscalating, setRelayEscalating] = useState(false);
  const [relayStatus, setRelayStatus] = useState<RelayStatus | null>(null);
  const [relayRuns, setRelayRuns] = useState<RelayRunRead[]>([]);
  const [relayAgent, setRelayAgent] = useState("");
  const [composerTarget, setComposerTarget] = useState<"jarvis" | "relay">("jarvis");
  const [relayAttested, setRelayAttested] = useState(false);
  const [relayWorking, setRelayWorking] = useState(false);
  const submitting = inFlight !== null;
  const workspaceOwner = useRef(0);
  const listOwner = useRef(0);
  const simListOwner = useRef(0);
  const detailOwner = useRef(0);
  const simulatedDetailOwner = useRef(0);
  const simulatedFeedbackOwner = useRef(0);
  const previewOwner = useRef(0);
  const submitOwner = useRef(0);
  const relayEscalationInFlight = useRef(false);
  const selectedThreadRef = useRef<string | null>(null);
  const selectedSimulatedRef = useRef<string | null>(null);
  // Spec 229: the workspace the selected thread belongs to. After a project switch the old thread id must not be
  // fetched under the new workspace (it 404s and showed a spurious "could not be loaded" error).
  const threadWorkspaceRef = useRef<string | null>(null);
  const emittedActionIds = useRef(new Set<string>());
  const transcriptRef = useRef<HTMLOListElement | null>(null);
  const followTranscript = useRef(true);
  // Opening the panel lands on the latest message, not on the first one.
  const openTranscript = useCallback((list: HTMLOListElement | null) => { transcriptRef.current = list; if (list) { followTranscript.current = true; list.scrollTop = list.scrollHeight; } }, []);
  const promptRef = useRef<HTMLTextAreaElement | null>(null);
  const liveDraftRef = useRef("");
  const dictation = useDictation({ onFinal: (text) => { setPrompt((current) => (current.trim() ? `${current.trimEnd()} ${text}` : text)); promptRef.current?.focus(); } });
  const selectionKey = useMemo(() => selectionIdentity(selection), [selection]);
  const surfaceContext: SurfaceRef = useMemo(() => buildSurfaceRef(routeId, selection, processSurface, studioModelId, search, workspaceId), [routeId, selection, processSurface, studioModelId, search, workspaceId]);
  const surfaceContextKey = JSON.stringify(surfaceContext);
  selectedThreadRef.current = selectedThreadId;
  selectedSimulatedRef.current = selectedSimulatedId;
  liveDraftRef.current = prompt;
  // Kept answers stay on this computer: a role that answers from the cloud does not get them.
  const localResponder = isAgent ? currentRoleOption?.route.startsWith("local:") ?? false : activeRoute?.execution_class === "local_compute";
  const keptIds = localResponder ? kept.sent.map((item) => item.id) : [];

  const publishActionRefresh = (action: ActionOutcome, state: "applied" | "undone") => {
    emittedActionIds.current.add(action.action_id);
    publishWorkspaceAction({ workspaceId: action.workspace_id, surface: action.surface, state, draftId: action.draft_id, resultRevision: action.result_revision, candidateId: action.candidate_id, childCandidateId: action.child_candidate_id });
  };

  const seedEmittedActionIds = (actions: ActionOutcome[]) => {
    for (const action of actions) {
      if (action.state === "applied" || action.state === "undone") emittedActionIds.current.add(action.action_id);
    }
  };

  const updateAction = (action: ActionOutcome) => {
    setDetail(current => current ? { ...current, interactions: current.interactions.map(interaction => ({ ...interaction, actions: (interaction.actions ?? []).map(item => item.action_id === action.action_id ? action : item) })) } : current);
    setRelayRuns(current => current.map(run => ({ ...run, actions: (run.actions ?? []).map(item => item.action_id === action.action_id ? action : item) })));
    if (action.state === "applied" || action.state === "undone") publishActionRefresh(action, action.state);
  };

  const runActionRequest = async (actionId: string, surface: ActionOutcome["surface"], request: typeof applyWorkspaceAction) => {
    if (!workspaceId) return;
    try { updateAction(await request(workspaceId, actionId, surface)); }
    catch (caught) {
      if (caught instanceof WorkspaceActionRequestError && caught.status === 409) {
        let latest: ActionOutcome | null = null;
        try {
          latest = await getWorkspaceAction(workspaceId, actionId);
          updateAction(latest);
        }
        catch { /* Show the original conflict below when the canonical record is unavailable. */ }
        if (latest && (latest.state === "refused" || latest.state === "stale") && latest.reason) return;
        throw caught;
      }
      setError(caught instanceof Error ? caught.message : "Workspace action could not be updated.");
    }
  };
  const applyAction = async (actionId: string, surface: ActionOutcome["surface"]) => runActionRequest(actionId, surface, applyWorkspaceAction);
  const dismissAction = async (actionId: string, surface: ActionOutcome["surface"]) => runActionRequest(actionId, surface, dismissWorkspaceAction);
  const undoAction = async (actionId: string, surface: ActionOutcome["surface"]) => runActionRequest(actionId, surface, undoWorkspaceAction);

  useEffect(() => {
    const actions = [...(detail?.interactions.flatMap(item => item.actions ?? []) ?? []), ...relayRuns.flatMap(run => run.actions ?? [])];
    for (const action of actions) {
      if (action.state === "applied" && !emittedActionIds.current.has(action.action_id)) publishActionRefresh(action, "applied");
    }
  }, [detail, relayRuns]);

  useEffect(() => listenForProcessSurface(setProcessSurface), []);

  useEffect(() => {
    let active = true;
    setSurfaceBrief(null);
    if (!workspaceId || guidedTourActive) return;
    const timer = window.setTimeout(() => {
      void getSurfaceBrief(workspaceId, surfaceContext).then((brief) => { if (active) setSurfaceBrief(brief); }).catch(() => { if (active) setSurfaceBrief(null); });
    }, 250);
    return () => { active = false; window.clearTimeout(timer); };
  }, [surfaceContextKey, workspaceId, surfaceBriefRefresh, guidedTourActive]);

  useEffect(() => {
    const refreshBrief = (event: Event) => {
      const detail = (event as CustomEvent<{ workspaceId?: string; surface?: string; draftId?: string | null }>).detail;
      const surface = surfaceContext.route_id === "design-process" ? "process"
        : routeId === "design-bluecad" ? "bluecad"
        : routeId === "design-studio" ? "studio"
        : (routeId === "design-project" || routeId === "design-versions") ? "versions"
        : null;
      if (detail?.workspaceId !== workspaceId || detail.surface !== surface) return;
      if (detail.draftId && surfaceContext.draft_id && detail.draftId !== surfaceContext.draft_id) return;
      setSurfaceBriefRefresh(current => current + 1);
    };
    window.addEventListener("jarvis:workspace-action", refreshBrief);
    return () => window.removeEventListener("jarvis:workspace-action", refreshBrief);
  }, [routeId, surfaceContext.draft_id, surfaceContext.route_id, workspaceId]);

  const refreshThreads = useCallback((opts?: { selectFirstIfUnset?: boolean }) => {
    if (!workspaceId) return;
    const workspaceToken = workspaceOwner.current;
    const listToken = ++listOwner.current;
    const selectFirst = Boolean(opts?.selectFirstIfUnset);
    if (selectFirst) setLoadingThreads(true);
    void listThreads(workspaceId)
      .then((nextThreads) => {
        if (workspaceOwner.current !== workspaceToken || listOwner.current !== listToken) return;
        setThreads(nextThreads);
        threadWorkspaceRef.current = workspaceId;
        if (selectFirst) {
          setSelectedThreadId((current) => current ?? nextThreads[0]?.id ?? null);
        }
      })
      .catch(() => {
        if (selectFirst && workspaceOwner.current === workspaceToken && listOwner.current === listToken) {
          setError("Non riesco a caricare le conversazioni. Sono al sicuro sul server: riapri il pannello per riprovare.");
        }
      })
      .finally(() => {
        if (workspaceOwner.current === workspaceToken && listOwner.current === listToken) {
          setLoadingThreads(false);
        }
      });
  }, [workspaceId]);

  useEffect(() => {
    workspaceOwner.current += 1;
    listOwner.current += 1;
    simListOwner.current += 1;
    detailOwner.current += 1;
    simulatedDetailOwner.current += 1;
    simulatedFeedbackOwner.current += 1;
    previewOwner.current += 1;
    submitOwner.current += 1;
    const workspaceToken = workspaceOwner.current;
    const simListToken = simListOwner.current;
    threadWorkspaceRef.current = null;
    selectedSimulatedRef.current = null;
    setThreads([]);
    setHistoryQuery("");
    setSelectedThreadId(null);
    setDetail(null);
    setSimulatedConversations([]);
    setSimulatedHistoryError(null);
    setSelectedSimulatedId(null);
    setSimulatedDetail(null);
    setSimulatedLoading(false);
    setSimulatedError(null);
    setFeedbackDrafts({});
    setFeedbackSavingKey(null);
    setPreview(null);
    setPending(null);
    setInFlight(null);
    setPrompt("");
    attachments.clear();
    setLoadingThreads(false);
    setPreviewLoading(false);
    setSubmitting(false);
    setError(null);
    setCloudResults([]);
    setCloudSource(null);
    setCloudDraft(null);
    setRelaySource(null);
    setRelayDraft(null);
    setRelayRuns([]);
    if (!workspaceId) return;

    void listSimulatedConversations(workspaceId)
      .then((nextSimulated) => {
        if (workspaceOwner.current !== workspaceToken || simListOwner.current !== simListToken) return;
        setSimulatedHistoryError(null);
        setSimulatedConversations(nextSimulated);
      })
      .catch(() => {
        if (workspaceOwner.current !== workspaceToken || simListOwner.current !== simListToken) return;
        setSimulatedHistoryError("Non riesco a caricare le conversazioni simulate.");
      });
    refreshThreads({ selectFirstIfUnset: true });
  }, [workspaceId, refreshThreads]);

  useEffect(() => {
    if (!workspaceId) return;
    const onFocus = () => { refreshThreads(); };
    const onVisibility = () => { if (document.visibilityState === "visible") refreshThreads(); };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [workspaceId, refreshThreads]);

  const loadDetail = useCallback((threadId: string, quiet: boolean) => {
    if (!workspaceId) return;
    const token = ++detailOwner.current;
    const workspaceToken = workspaceOwner.current;
    void getThread(workspaceId, threadId)
      .then((next) => {
        if (detailOwner.current !== token || workspaceOwner.current !== workspaceToken || selectedThreadRef.current !== threadId) return;
        seedEmittedActionIds(next.interactions.flatMap(item => item.actions ?? []));
        setDetail(next);
        setThreads((current) => {
          const summary: ThreadSummary = {
            id: next.id,
            workspace_id: next.workspace_id,
            title: next.title,
            created_at: next.created_at,
            last_activity_at: next.last_activity_at,
          };
          const existing = current.find((item) => item.id === next.id);
          if (existing && existing.last_activity_at === next.last_activity_at && existing.title === next.title) return current;
          return [summary, ...current.filter((item) => item.id !== next.id)]
            .sort((a, b) => b.last_activity_at.localeCompare(a.last_activity_at) || a.id.localeCompare(b.id));
        });
      })
      .catch(() => {
        if (!quiet && detailOwner.current === token && workspaceOwner.current === workspaceToken) {
          setError("Non riesco a caricare questa conversazione. È al sicuro sul server: selezionala di nuovo.");
        }
      });
  }, [workspaceId]);

  useEffect(() => {
    setDetail(null);
    setCloudResults([]);
    setCloudSource(null);
    setCloudDraft(null);
    setRelaySource(null);
    setRelayDraft(null);
    setRelayRuns([]);
    if (!workspaceId || !selectedThreadId || threadWorkspaceRef.current !== workspaceId) return;
    let active = true;
    loadDetail(selectedThreadId, false);
    void listCloudEscalations(workspaceId, selectedThreadId).then(result => {
      if (active) setCloudResults(result);
    }).catch(() => {});
    // Relay history stays visible even if the gateway was turned off later.
    void listRelayRuns(workspaceId, selectedThreadId).then(result => {
      if (active) {
        seedEmittedActionIds(result.flatMap(run => run.actions ?? []));
        setRelayRuns(result);
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [workspaceId, selectedThreadId, loadDetail]);

  // Later turns in a thread continue the same Relay session; keep the run list
  // current while anything is still queued or running, then stop polling.
  const relayRunsActive = relayRuns.some(run => run.state === "queued" || run.state === "running");
  useEffect(() => {
    if (!workspaceId || !selectedThreadId || !relayRunsActive) return;
    const targetThread = selectedThreadId;
    const timer = window.setInterval(() => {
      void listRelayRuns(workspaceId, targetThread).then(result => {
        if (selectedThreadRef.current === targetThread) setRelayRuns(result);
      }).catch(() => {});
    }, 3000);
    return () => window.clearInterval(timer);
  }, [workspaceId, selectedThreadId, relayRunsActive]);

  const sendCloud = async () => {
    if (!workspaceId || !selectedThreadId || !cloudSource || !cloudDraft || cloudWorking) return;
    if (cloudDraft.status !== "ready" || !cloudDraft.text_digest || cloudEditText !== cloudDraft.text) return;
    const targetThread = selectedThreadId;
    setCloudWorking(true);
    setCloudPendingStarted(Date.now());
    setError(null);
    try {
      const result = await escalateInteraction(workspaceId, targetThread, cloudSource,
        cloudDraft.text, cloudDraft.text_digest, cloudFamily || undefined);
      if (selectedThreadRef.current === targetThread) {
        setCloudResults(current => [result, ...current.filter(item => item.id !== result.id)]);
        setCloudSource(null);
        setCloudDraft(null);
      }
    } catch (caught) {
      setError(caught instanceof ThreadsRequestError
        ? caught.detail ?? `Cloud escalation was not dispatched (${caught.status}). Check the provider and budget settings.`
        : "Cloud escalation could not be completed. Check its status before retrying.");
    } finally { setCloudWorking(false); setCloudPendingStarted(null); }
  };

  const prepareEscalation = async (family?: string, sourceInteraction = cloudSource, editedText?: string) => {
    if (!workspaceId || !selectedThreadId || !sourceInteraction || cloudWorking) return;
    setCloudWorking(true);
    setError(null);
    try {
      const draft = await draftInteractionEscalation(workspaceId, selectedThreadId, sourceInteraction, family, editedText);
      setCloudDraft(draft);
      setCloudEditText(draft.text);
      setCloudFamily(family ?? "");
    } catch (caught) {
      setError(caught instanceof ThreadsRequestError ? caught.detail ?? "This turn cannot be escalated." : "Jarvis could not prepare the cloud request.");
    } finally { setCloudWorking(false); }
  };

  const confirmCloud = async (escalationId: string) => {
    if (!workspaceId || !selectedThreadId || cloudWorking) return;
    const targetThread = selectedThreadId;
    setCloudWorking(true);
    setError(null);
    try {
      const result = await confirmCloudEscalation(workspaceId, targetThread, escalationId);
      if (selectedThreadRef.current === targetThread) {
        setCloudResults(current => current.map(item => item.id === result.id ? result : item));
      }
    } catch {
      setError("The cloud confirmation could not be used. The approved derivative or provider policy may have changed.");
    } finally { setCloudWorking(false); }
  };

  // Spec 161: the default escalation goes through Relay; the API path is a deliberate choice.
  const prepareRelayEscalation = async (sourceInteraction: string, editedText?: string) => {
    if (!workspaceId || !selectedThreadId || selectedSimulatedRef.current !== null || relayEscalationInFlight.current) return;
    relayEscalationInFlight.current = true;
    setCloudSource(null);
    setCloudDraft(null);
    setRelaySource(sourceInteraction);
    if (editedText === undefined) { setRelayDraft(null); setRelaySendImages(true); }
    setRelayEscalating(true);
    setError(null);
    try {
      const draft = await draftRelayEscalation(workspaceId, selectedThreadId, sourceInteraction, editedText, pageShared ? surfaceContext : undefined);
      setRelayDraft(draft);
      setRelayEditText(draft.text);
    } catch (caught) {
      setError(caught instanceof ThreadsRequestError ? caught.detail ?? "This answer cannot be escalated through Relay." : "Jarvis could not prepare the Relay request.");
    } finally { relayEscalationInFlight.current = false; setRelayEscalating(false); }
  };

  const sendRelayEscalation = async () => {
    if (!workspaceId || !selectedThreadId || !relaySource || !relayDraft || relayEscalationInFlight.current) return;
    if (relayDraft.status !== "ready" || !relayDraft.text_digest || relayEditText !== relayDraft.text) return;
    relayEscalationInFlight.current = true;
    const targetThread = selectedThreadId;
    setRelayEscalating(true);
    setError(null);
    try {
      const run = await escalateWithRelay(workspaceId, targetThread, relaySource, relayDraft.text, relayDraft.text_digest, relaySendImages ? relayDraft.image_digests ?? [] : []);
      if (selectedThreadRef.current === targetThread) {
        setRelayRuns(current => [...current.filter(item => item.id !== run.id), run]);
        setRelaySource(null);
        setRelayDraft(null);
      }
    } catch (caught) {
      setError(caught instanceof ThreadsRequestError ? caught.detail ?? "The Relay request was not sent." : "The Relay request could not be sent. Nothing was sent to a paid API.");
    } finally { relayEscalationInFlight.current = false; setRelayEscalating(false); }
  };

  const startApiEscalation = (sourceInteraction: string) => {
    setRelaySource(null);
    setRelayDraft(null);
    setCloudSource(sourceInteraction);
    setCloudDraft(null);
    setCloudEditText("");
    void prepareEscalation(undefined, sourceInteraction);
  };

  const sendRelay = async () => {
    const relayText = prompt.trim();
    if (!workspaceId || !relayAgent || !relayText || !relayAttested || relayWorking) return;
    setRelayWorking(true);
    setError(null);
    try {
      let targetThread = selectedThreadId;
      if (!targetThread) {
        // A new conversation has no thread until its first submission, as with ordinary messages.
        const created = await createThread(workspaceId, relayText.slice(0, 70));
        targetThread = created.id;
        setThreads((current) => [created, ...current.filter((item) => item.id !== created.id)]);
        selectedThreadRef.current = created.id;
        threadWorkspaceRef.current = workspaceId;
        setSelectedThreadId(created.id);
      }
      const result = await submitRelayRun(workspaceId, targetThread, {
        prompt: relayText, agent: relayAgent, cloud_safe_attested: relayAttested
      });
      if (selectedThreadRef.current === targetThread) {
        setRelayRuns(current => [...current.filter(item => item.id !== result.id), result]);
        setPrompt("");
        setRelayAttested(false);
      }
    } catch (caught) {
      setError(caught instanceof ThreadsRequestError && caught.status === 409
        ? "A Relay run is already in progress for this conversation. Wait for it to finish, then send again."
        : "The Relay run could not be started. Check that Relay is enabled and the agent is on the allowed list.");
    } finally { setRelayWorking(false); }
  };

  // A turn keeps running on the server while you navigate, refresh or switch
  // conversations; poll the selected conversation until it settles.
  const detailRunning = Boolean(detail?.interactions.some((interaction) => !TERMINAL_FLOW_STATES.has(interaction.flow_state)));
  const inFlightHere = Boolean(inFlight && inFlight.threadId === selectedThreadId);
  // An assistant tool can store a CFD setup without an action record: pages read again when a turn ends (spec 505).
  const turnRunning = submitting || detailRunning;
  const turnWasRunning = useRef(false);
  useEffect(() => {
    if (turnWasRunning.current && !turnRunning) announceDesignCfdChanged();
    turnWasRunning.current = turnRunning;
  }, [turnRunning]);
  useEffect(() => {
    if (!selectedThreadId || !(detailRunning || inFlightHere)) return;
    const timer = window.setInterval(() => loadDetail(selectedThreadId, true), 2500);
    return () => window.clearInterval(timer);
  }, [selectedThreadId, detailRunning, inFlightHere, loadDetail]);

  const checkingNumbers = Boolean(detail?.interactions.some((interaction) => interaction.number_check?.state === "running"));
  useEffect(() => {
    if (!selectedThreadId || !checkingNumbers || detailRunning || inFlightHere) return;
    const timer = window.setInterval(() => loadDetail(selectedThreadId, true), 5000);
    return () => window.clearInterval(timer);
  }, [selectedThreadId, checkingNumbers, detailRunning, inFlightHere, loadDetail]);

  useEffect(() => {
    if (!inFlight && !detailRunning && !relayRunsActive && cloudPendingStarted === null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [inFlight, detailRunning, relayRunsActive, cloudPendingStarted]);

  useEffect(() => {
    const list = transcriptRef.current;
    if (list && followTranscript.current) list.scrollTop = list.scrollHeight;
  }, [detail, inFlightHere, cloudDraft, cloudSource, cloudResults, relayRuns, relayDraft]);

  useEffect(() => {
    const token = ++previewOwner.current;
    const workspaceToken = workspaceOwner.current;
    setPreview(null);
    setPreviewLoading(false);
    if (!workspaceId || !contextEnabled) return;
    setPreviewLoading(true);
    void previewThreadContext(workspaceId, DEFAULT_SELECTION)
      .then((nextPreview) => {
        if (previewOwner.current !== token || workspaceOwner.current !== workspaceToken) return;
        setPreview(nextPreview);
      })
      .catch(() => {
        if (previewOwner.current === token && workspaceOwner.current === workspaceToken) {
          setError("The project context preview could not be built. Turn project context off, or try again.");
        }
      })
      .finally(() => {
        if (previewOwner.current === token && workspaceOwner.current === workspaceToken) {
          setPreviewLoading(false);
        }
      });
  }, [workspaceId, contextEnabled, routeId, selectionKey, previewNonce]);

  function setSubmitting(value: false) {
    if (!value) setInFlight(null);
  }

  const selectThread = (threadId: string | null) => {
    if (threadId === selectedThreadId && selectedSimulatedId === null) return;
    detailOwner.current += 1;
    simulatedDetailOwner.current += 1;
    simulatedFeedbackOwner.current += 1;
    submitOwner.current += 1;
    threadWorkspaceRef.current = workspaceId;
    selectedSimulatedRef.current = null;
    setSelectedSimulatedId(null);
    setSimulatedDetail(null);
    setSimulatedLoading(false);
    setSimulatedError(null);
    setFeedbackDrafts({});
    setFeedbackSavingKey(null);
    setSelectedThreadId(threadId);
    setDetail(null);
    setPending(null);
    setError(null);
    setPageShared(true);
    followTranscript.current = true;
  };

  const selectSimulatedConversation = (conversationId: string) => {
    if (conversationId === selectedSimulatedId) return;
    detailOwner.current += 1;
    simulatedDetailOwner.current += 1;
    simulatedFeedbackOwner.current += 1;
    submitOwner.current += 1;
    selectedSimulatedRef.current = conversationId;
    setSelectedThreadId(null);
    setDetail(null);
    setPending(null);
    setError(null);
    setSelectedSimulatedId(conversationId);
    setSimulatedDetail(null);
    setSimulatedLoading(true);
    setSimulatedError(null);
    setFeedbackDrafts({});
    setFeedbackSavingKey(null);
    followTranscript.current = true;
  };

  useEffect(() => {
    if (!selectedSimulatedId) return;
    const targetId = selectedSimulatedId;
    const workspaceToken = workspaceOwner.current;
    const detailToken = ++simulatedDetailOwner.current;
    setSimulatedLoading(true);
    void getSimulatedConversation(targetId, workspaceId)
      .then((next) => {
        if (workspaceOwner.current !== workspaceToken || simulatedDetailOwner.current !== detailToken || selectedSimulatedRef.current !== targetId) return;
        setSimulatedDetail(next);
      })
      .catch(() => {
        if (workspaceOwner.current !== workspaceToken || simulatedDetailOwner.current !== detailToken || selectedSimulatedRef.current !== targetId) return;
        setSimulatedError("Non riesco a caricare la conversazione simulata.");
      })
      .finally(() => {
        if (workspaceOwner.current !== workspaceToken || simulatedDetailOwner.current !== detailToken || selectedSimulatedRef.current !== targetId) return;
        setSimulatedLoading(false);
      });
    return () => {
      if (simulatedDetailOwner.current === detailToken) {
        simulatedDetailOwner.current += 1;
      }
    };
  }, [selectedSimulatedId, workspaceId]);

  const submitSimulatedFeedback = async (turnIndex: number | null) => {
    if (!selectedSimulatedId) return;
    const targetId = selectedSimulatedId;
    const key = turnIndex === null ? "overall" : `turn-${turnIndex}`;
    const note = (feedbackDrafts[key] ?? "").trim();
    if (!note || feedbackSavingKey !== null) return;
    const workspaceToken = workspaceOwner.current;
    const detailToken = simulatedDetailOwner.current;
    const feedbackToken = ++simulatedFeedbackOwner.current;
    const isCurrentView = () => (
      workspaceOwner.current === workspaceToken
      && simulatedDetailOwner.current === detailToken
      && simulatedFeedbackOwner.current === feedbackToken
      && selectedSimulatedRef.current === targetId
    );
    setFeedbackSavingKey(key);
    setSimulatedError(null);
    try {
      const saved = await addSimulatedConversationFeedback(targetId, {
        turn_index: turnIndex,
        author: "maintainer",
        note,
      }, workspaceId);
      if (!isCurrentView()) return;
      setSimulatedDetail((current) => current && current.id === targetId
        ? { ...current, feedback: [...current.feedback, saved], feedback_count: current.feedback_count + 1 }
        : current);
      setSimulatedConversations((list) => list.map((item) => item.id === targetId
        ? { ...item, feedback_count: item.feedback_count + 1 }
        : item));
      setFeedbackDrafts((current) => ({ ...current, [key]: "" }));
    } catch {
      if (!isCurrentView()) return;
      setSimulatedError("Non riesco a salvare il giudizio del manutentore.");
    } finally {
      if (isCurrentView()) setFeedbackSavingKey(null);
    }
  };

  const chooseResponder = (next: string) => {
    setRouteClass(next);
    setPending(null);
    setError(null);
    try { window.localStorage.setItem(RESPONDER_STORAGE_KEY, next); } catch { /* preference only */ }
  };

  const runCommand = (command: SlashCommand) => {
    if (command.acts === "new") selectThread(null);
    else if (command.acts === "stop") void stopAnswer();
    else if (command.acts === "answer") void answerWithWhatYouHave();
  };
  const pickCommand = (command: SlashCommand) => {
    if (command.acts === "message") { setPrompt(`${command.name} `); promptRef.current?.focus(); return; }
    setPrompt("");
    runCommand(command);
  };
  const submit = async (event?: FormEvent, afterThisAnswer = false) => {
    event?.preventDefault();
    if (selectedSimulatedRef.current !== null) return;
    if (composerTarget === "relay") { await sendRelay(); return; }
    const text = prompt.trim();
    if (!text || attachments.busy) return;
    const command = commandOf(text);
    if (command && command.acts !== "message") { setPrompt(""); runCommand(command); return; }
    if (command) afterThisAnswer = true; // a summary cannot be a note to the answer it would summarise
    // The same message while its new conversation is being created: a second press of Enter, not a second message.
    if (submitting && inFlight?.threadId === null && inFlight.requestId === null && inFlight.prompt.startsWith(text)) return;
    if ((submitting || detailRunning) && workspaceId) {
      const ready = attachments.items.filter((item) => item.state === "ready");
      // Words alone reach the answer being written at once; files, and what is meant for later, wait their turn.
      if (!afterThisAnswer && runningAgent && runningInteraction && selectedThreadId && !ready.some((item) => item.dataUrl || !item.announced)) {
        const threadId = selectedThreadId;
        setPrompt("");
        const heard = await sendNote(threadId, text).then((answer) => answer.accepted, () => false);
        if (heard) { if (selectedThreadRef.current === threadId) loadDetail(threadId, false); return; }
      } else setPrompt("");
      setQueue((list) => [...list, { id: ++queueIds.current, workspaceId, threadId: selectedThreadId, text, ready, effort, page: pageShared ? surfaceContext : null, kept: keptIds }]);
      attachments.sent();
      return;
    }
    await sendPrompt(text);
  };

  // `bubble` marks a submit from Bubu's speech bubble: same thread, route class and
  // context handling, but it leaves the panel's own draft alone and reports failures
  // back through the shared conversation store instead.
  // `queued` is a message from the waiting list: the text being written now is not touched.
  // Answers whether the message was taken.
  const sendPrompt = async (message: string, bubble?: BubuExtras, queued?: QueuedMessage): Promise<boolean> => {
    let text = message;
    const fromBubble = bubble !== undefined;
    if (selectedSimulatedRef.current !== null) {
      if (fromBubble && text) publishBubuFailedPrompt(text);
      return false;
    }
    if (fromBubble) publishBubuFailedPrompt(null);
    // Wait for thread ownership to settle before auto-creating or dispatching.
    // Otherwise a delayed initial list (or explicit creation) can select a
    // different thread while this submit publishes its transcript.
    const unavailable = !activeRoute || !effectiveRouteAvailable || activeKnowledge?.route_id === "memory-project-basis";
    if (fromBubble && workspaceId && text && (loadingThreads || submitting || unavailable)) {
      setError(loadingThreads || submitting ? "Jarvis è ancora occupato. Riprova tra poco." : "Jarvis non è disponibile adesso.");
      publishBubuFailedPrompt(text);
    }
    if (queued && unavailable) setError("Jarvis non è disponibile adesso.");
    if (!workspaceId || !text || loadingThreads || submitting || unavailable) return false;
    const workspaceToken = workspaceOwner.current;
    // From the bubble go the files that already belong to the conversation, not what waits in the panel.
    const ready = queued?.ready ?? attachments.items.filter((item) => item.state === "ready" && (!fromBubble || (isAgent && item.kind === "file" && item.announced)));
    const files = ready.flatMap((item) => item.text ? [{ name: item.name, text: item.text }] : []);
    if (files.length && !isAgent) { setError("I file li legge solo l'agente Jarvis: sceglilo sotto o togli i file."); return false; }
    const sentImages: ChatAttachment[] = ready.filter((item) => item.dataUrl);
    const added = ready.filter((item) => item.text && !item.announced).map((item) => item.name);
    const named = `\n\n[Attached: ${added.join(", ")}]`;
    if (added.length && !text.includes("[Attached: ") && text.length + named.length <= MAX_PROMPT_CHARS) text += named;
    const extras = bubble ?? (sentImages.length ? { images: sentImages.map((item) => item.dataUrl!) } : undefined);
    const chosenEffort = isAgent ? (queued ? queued.effort : effort) : null;
    // A waiting message keeps the page it was written on.
    const sharedPage = queued ? queued.page : pageShared ? surfaceContext : null;
    const sentKept = queued?.kept ?? keptIds;
    const attachmentKey = `${chosenEffort ?? ""}|${sentKept.join(",")}|${ready.map((item) => item.id).sort().join(",")}`;
    const creationToken = ++submitOwner.current;
    setError(null);
    followTranscript.current = true;
    setInFlight({ workspaceId, threadId: selectedThreadId, requestId: null, prompt: text, routeClass, startedAt: Date.now(), roleId: isAgent ? selectedRoleId : undefined, sheldonMode: isAgent && selectedRoleId === "isaac" && sheldonMode });
    let threadId = selectedThreadId;
    if (!threadId) {
      try {
        const created = await createThread(workspaceId, text.slice(0, 70));
        if (workspaceOwner.current !== workspaceToken || submitOwner.current !== creationToken) return false;
        threadId = created.id;
        setThreads((current) => [created, ...current.filter((item) => item.id !== created.id)]);
        selectedThreadRef.current = created.id;
        threadWorkspaceRef.current = workspaceId;
        attachments.adopt(created.id);
        setQueue((list) => list.map((item) => item.threadId === null && item.workspaceId === workspaceId ? { ...item, threadId: created.id } : item));
        setSelectedThreadId(created.id);
      } catch (caught) {
        if (workspaceOwner.current !== workspaceToken || submitOwner.current !== creationToken) return false;
        setError(failureMessage(caught));
        if (fromBubble) publishBubuFailedPrompt(text);
        setSubmitting(false);
        return false;
      }
    }

    const reusable = pending
      && pending.workspaceId === workspaceId
      && pending.threadId === threadId
      && pending.prompt === text
      && pending.contextEnabled === contextEnabled
      && pending.routeClass === routeClass
      && pending.roleId === (isAgent ? selectedRoleId : undefined)
      && pending.sheldonMode === (isAgent && selectedRoleId === "isaac" ? sheldonMode : false)
      && pending.attachmentKey === attachmentKey
      && JSON.stringify(pending.surfaceContext) === JSON.stringify(sharedPage)
      && pending.knowledgeContext?.context_digest === activeKnowledge?.context_digest;
    const currentDigest = contextEnabled
      ? reusable
        ? pending.expectedDigest
        : preview?.context_digest ?? null
      : null;
    if (contextEnabled && !currentDigest) {
      setSubmitting(false);
      setError("Project context is empty or out of date. Refresh it, or turn project context off.");
      if (fromBubble) publishBubuFailedPrompt(text);
      return false;
    }

    const captured: PendingSubmit = reusable
      ? pending
      : {
          workspaceId,
          threadId,
          requestId: requestId(),
          prompt: text,
          contextEnabled,
          expectedDigest: currentDigest,
          routeClass,
          knowledgeContext: activeKnowledge,
          surfaceContext: sharedPage,
          extras: sharedPage ? extras : extras && { ...extras, ui_context: undefined },
          effort: chosenEffort,
          files,
          kept: sentKept,
          attachmentKey,
          roleId: isAgent ? selectedRoleId : undefined,
          sheldonMode: isAgent && selectedRoleId === "isaac" ? sheldonMode : false
        };
    setPending(captured);
    setInFlight({ workspaceId, threadId, requestId: captured.requestId, prompt: text, routeClass, startedAt: Date.now(), roleId: captured.roleId, sheldonMode: captured.sheldonMode });
    if (!queued) {
      if (!fromBubble) setPrompt("");
      if (!fromBubble) attachments.sent();
    }
    try {
      await submitThreadInteraction(
        captured.workspaceId,
        captured.threadId,
        captured.requestId,
        captured.prompt,
        captured.contextEnabled && captured.expectedDigest
          ? { selection: DEFAULT_SELECTION, expectedDigest: captured.expectedDigest }
          : undefined,
        {
          routeClass: captured.routeClass,
          directComposer: !fromBubble && !queued && !captured.files?.length && !captured.extras?.images?.length,
          knowledgeContext: captured.knowledgeContext,
          surfaceContext: captured.surfaceContext,
          ui_context: captured.extras?.ui_context, images: captured.extras?.images,
          files: captured.files, effort: captured.effort, kept: captured.kept,
          roleId: captured.roleId ?? undefined,
          sheldonMode: captured.sheldonMode ?? false
        }
      );
      if (workspaceOwner.current !== workspaceToken) return true;
      setPending(null);
      let foundInList = false;
      setThreads((current) => {
        const hit = current.find((item) => item.id === captured.threadId);
        if (!hit) return current;
        foundInList = true;
        return [{ ...hit, last_activity_at: new Date().toISOString() }, ...current.filter((item) => item.id !== captured.threadId)];
      });
      if (!foundInList) refreshThreads();
      // Publish only into the conversation this turn belongs to.
      if (selectedThreadRef.current === captured.threadId) loadDetail(captured.threadId, false);
      if (captured.contextEnabled) setPreviewNonce((current) => current + 1);
      return true;
    } catch (caught) {
      if (workspaceOwner.current !== workspaceToken) return false;
      if (fromBubble) publishBubuFailedPrompt(captured.prompt);
      else if (!queued) {
        const typed = (promptRef.current?.value ?? liveDraftRef.current).trim();
        if (selectedThreadRef.current !== captured.threadId || (typed && typed !== captured.prompt)) {
          // Something new is being written already (or another chat is open): keep the unsent message on its own thread.
          setQueue((list) => [{ id: ++queueIds.current, workspaceId, threadId, text: captured.prompt, ready, effort: chosenEffort, page: sharedPage, kept: sentKept }, ...list]);
          setQueuePaused(true);
        } else { setPrompt(captured.prompt); attachments.restore(sentImages); }
      }
      if (caught instanceof ThreadsRequestError && caught.status === 409 && (captured.contextEnabled || captured.knowledgeContext)) {
        setPending(null);
        setError("The selected context changed while you were writing. Remove it and add it again, then send.");
        setPreviewNonce((current) => current + 1);
      } else {
        setError(failureMessage(caught));
      }
      if (selectedThreadRef.current === captured.threadId) loadDetail(captured.threadId, true);
      return false;
    } finally {
      if (workspaceOwner.current === workspaceToken) setSubmitting(false);
    }
  };

  const runningThreadId = inFlight ? inFlight.threadId ?? selectedThreadId : detailRunning ? selectedThreadId : null;
  const runningHere = inFlightHere || detailRunning;
  const runningInteraction = detail?.interactions.find((interaction) => !TERMINAL_FLOW_STATES.has(interaction.flow_state)) ?? null;
  const runningAgent = runningHere && (inFlightHere ? inFlight?.routeClass : runningInteraction?.route_class) === "hermes:agent";
  const runningTurn = runningAgent ? inFlight ? String(inFlight.startedAt) : runningInteraction?.id ?? null : null;
  useEffect(() => { publishJarvisWorking(Boolean(runningAgent)); return () => publishJarvisWorking(false); }, [runningAgent]);
  // Asked to watch: open the page of the work, once each. Whoever goes elsewhere meanwhile stays there, also after a reload.
  const watched = useRef(new Set<string>());
  useEffect(() => {
    if (runningInteraction) watched.current.add(runningInteraction.id);
    for (const interaction of detail?.interactions ?? []) {
      if (!watched.current.has(interaction.id) || !interaction.follow) continue;
      const applied = (interaction.actions ?? []).filter((action) => action.state === "applied");
      const href = followedScreen(interaction.follow, applied[applied.length - 1]?.surface ?? null);
      const opened = openedFor(interaction.id);
      if (!href || !mayFollow(href, opened, location.pathname + location.search)) continue;
      try { sessionStorage.setItem(FOLLOWED_KEY, JSON.stringify({ id: interaction.id, pages: [...opened, href] })); } catch { /* private window: follows once more after a reload */ }
      publishJarvisScreen(href);
    }
  }, [detail, runningInteraction]);
  const changesSeen = useRef(new Map<string, number>());
  useEffect(() => {
    let grown = false;
    for (const interaction of detail?.interactions ?? []) {
      const now = interaction.changes ?? 0;
      const before = changesSeen.current.get(interaction.id) ?? (interaction.id === runningInteraction?.id ? 0 : now);
      changesSeen.current.set(interaction.id, now);
      grown ||= now > before;
    }
    if (grown) publishJarvisChange();
  }, [detail, runningInteraction]);
  const runningTurnRef = useRef<string | null>(null);
  runningTurnRef.current = runningTurn;
  const live = useLiveUsage(runningHere && isAgent, runningInteraction?.id ?? null);
  // The reasoning of the answers given while this page is open stays readable under them.
  const reasoned = useRef(new Map<string, Thinking>());
  if (runningInteraction && live?.thinking && live.interactionId === runningInteraction.id) reasoned.current.set(runningInteraction.id, live.thinking);
  const lastUsage = [...(detail?.interactions ?? [])].reverse().find((interaction) => interaction.turn_usage)?.turn_usage;

  const stopAnswer = async () => {
    if (!runningThreadId || stopping) return;
    setStopping(true);
    try {
      // An answer that is still starting cannot be stopped yet: ask again until it can, or until it has ended.
      const giveUp = Date.now() + 60_000;
      while (runningTurnRef.current === runningTurn && !(await stopThread(runningThreadId)).accepted) {
        if (Date.now() > giveUp) { setError("Non riesco a fermare questa risposta."); break; }
        await new Promise((next) => window.setTimeout(next, 500));
      }
    }
    catch { setError("Il server di JarvisOS non ha risposto."); }
    finally { setStopping(false); }
  };
  const answerWithWhatYouHave = async () => {
    if (!runningThreadId) return;
    try { await answerNow(runningThreadId); } catch { /* the answer goes on as before */ }
  };

  // A message written while Jarvis works waits here and leaves by itself.
  // It stays in the list until it is taken; after a failure the list waits for the user.
  const waiting = queue.filter((item) => item.workspaceId === workspaceId && item.threadId === selectedThreadId && item.id !== sendingQueued);
  const nextQueued = waiting[0];
  const settled = !submitting && !detailRunning && !loadingThreads && (selectedThreadId === null || detail !== null);
  useEffect(() => {
    if (!nextQueued || queuePaused || sendingQueued !== null || !settled) return;
    setSendingQueued(nextQueued.id);
    void sendPrompt(nextQueued.text, undefined, nextQueued)
      .then((taken) => { if (taken) setQueue((list) => list.filter((item) => item.id !== nextQueued.id)); else setQueuePaused(true); })
      .finally(() => setSendingQueued(null));
  }, [nextQueued?.id, queuePaused, sendingQueued, settled]);
  const takeBack = (item: QueuedMessage) => {
    setPrompt((current) => current.trim() ? `${item.text}\n\n${current}` : item.text);
    attachments.restore(item.ready);
    setQueue((list) => list.filter((other) => other.id !== item.id));
    setQueuePaused(false);
  };

  useEffect(() => { attachments.follow(selectedThreadId); }, [selectedThreadId, attachments.follow]);

  const editQuestion = (text: string) => { setPrompt(text.replace(ATTACHED_NOTE, "")); promptRef.current?.focus(); };
  const toggleWide = () => setWide((current) => {
    try { window.localStorage.setItem(WIDE_STORAGE_KEY, current ? "0" : "1"); } catch { /* preference only */ }
    return !current;
  });

  const pendingRetryReady = Boolean(
    pending
      && pending.workspaceId === workspaceId
      && pending.threadId === selectedThreadId
      && pending.prompt === prompt.trim()
      && pending.contextEnabled === contextEnabled
      && pending.routeClass === routeClass
      && pending.roleId === (isAgent ? selectedRoleId : undefined)
      && pending.sheldonMode === (isAgent && selectedRoleId === "isaac" ? sheldonMode : false)
      && JSON.stringify(pending.surfaceContext) === (pageShared ? surfaceContextKey : "null")
      && pending.knowledgeContext?.context_digest === activeKnowledge?.context_digest
      && (!contextEnabled || pending.expectedDigest)
  );
  const basisDiscussionBlocked = activeKnowledge?.route_id === "memory-project-basis";
  const contextReady = !basisDiscussionBlocked && (!contextEnabled || pendingRetryReady || Boolean(preview?.context_digest));
  const stageContextClassName = KNOWLEDGE_ROUTES.has(routeId)
    ? "jarvis-sidecar__stage-context jarvis-sidecar__stage-context--visible"
    : "jarvis-sidecar__stage-context";
  const state = readiness(activeRoute, currentRoleOption, optionsError, routesLoaded);
  // The menu offers what can answer here; canned test replies only where nothing else is configured.
  const answering = routes.filter((route) => route.execution_class !== "synthetic" && routeUsable(route));
  const usableRoutes = answering.length ? answering : routes.filter(routeUsable);
  const unavailableRoutes = routes.filter((route) => route.execution_class === "agent" && !routeUsable(route));
  const serverHasInFlight = Boolean(inFlight?.requestId && detail?.interactions.some((interaction) => interaction.request_id === inFlight.requestId));
  const showOptimistic = !selectedSimulatedId && inFlight && inFlight.workspaceId === workspaceId && (inFlight.threadId === selectedThreadId || inFlight.threadId === null) && !serverHasInFlight;
  const inFlightRole = inFlight?.roleId ? hermesRoles.find(r => r.role_id === inFlight.roleId) : null;
  const optimisticAuthor = inFlight?.sheldonMode ? "Sheldon" : inFlightRole ? inFlightRole.display_name : (isAgent ? currentRoleOption?.display_name ?? "Jarvis" : "Jarvis");
  const hermesCold = activeRoute?.execution_class === "agent" && !activeRoute.availability.model_loaded;

  // Bubu's speech bubble shows the tail of the same conversation through a tiny external store.
  const optimisticVisible = Boolean(showOptimistic);
  const optimisticPrompt = inFlight?.prompt ?? "";
  const stopRef = useRef(stopAnswer);
  stopRef.current = stopAnswer;
  const bubuTurns = useMemo<BubuTurn[]>(() => {
    const turns: BubuTurn[] = [];
    for (const interaction of detail?.interactions ?? []) {
      const text = interaction.assistant_text;
      turns.push({ id: `${interaction.id}-user`, role: "user", text: interaction.user_text });
      if (!TERMINAL_FLOW_STATES.has(interaction.flow_state)) turns.push({ id: interaction.id, role: "jarvis", text: "", pending: true, ways: interaction.ways, dropWay: selectedThreadId && interaction.route_class === "hermes:agent" ? (way) => dropWay(selectedThreadId, way) : undefined, activity: interaction.activity ?? undefined, watching: interaction.follow != null, onStop: interaction.route_class === "hermes:agent" ? () => void stopRef.current() : undefined });
      else if (text) turns.push({ id: interaction.id, role: "jarvis", text: isToolCallShaped(text) ? "Jarvis could not turn this into a valid change, so nothing was changed. Try rephrasing." : productDisplayText(text), note: interaction.images_unsupported ? "This model can't see images; it read the page instead." : undefined, ways: interaction.ways, check: interaction.number_check });
      else { const notice = outcomeNotice(interaction); if (notice) turns.push({ id: interaction.id, role: "jarvis", text: notice, failed: true }); }
    }
    if (optimisticVisible) {
      turns.push({ id: "in-flight-user", role: "user", text: optimisticPrompt });
      turns.push({ id: "in-flight", role: "jarvis", text: "", pending: true });
    }
    return turns;
  }, [detail, optimisticVisible, optimisticPrompt, selectedThreadId]);
  const bubuPending = !selectedSimulatedId && (inFlight !== null || detailRunning);
  const bubuHandlers = useRef({ submit: async (_prompt: string, _extras?: BubuExtras): Promise<unknown> => undefined, sleep: () => {}, askClaude: (_turnId: string) => {} });
  bubuHandlers.current = {
    submit: (promptText, extras) => sendPrompt(promptText.trim(), extras ?? {}),
    sleep: () => { publishBubuFailedPrompt(null); setError(null); selectThread(null); },
    // Bubu's "Ask Claude": the same reviewed Relay escalation as the panel's Escalate, started from a bubble turn.
    askClaude: turnId => { void prepareRelayEscalation(turnId); }
  };
  useEffect(() => registerBubuHandlers({ submit: async (promptText, extras) => { await bubuHandlers.current.submit(promptText, extras); }, sleep: () => bubuHandlers.current.sleep(), askClaude: turnId => bubuHandlers.current.askClaude(turnId) }), []);
  useEffect(() => { publishBubuRelayEnabled(Boolean(relayStatus?.enabled)); }, [relayStatus?.enabled]);
  useEffect(() => { publishBubuConversation({ ready: Boolean(workspaceId) && !selectedSimulatedId, turns: bubuTurns, pending: bubuPending, error: selectedSimulatedId ? null : error }); }, [workspaceId, selectedSimulatedId, bubuTurns, bubuPending, error]);
  const sendDisabledReason = !workspaceId ? "Scegli un progetto per parlare con Jarvis."
    : !activeRouteAvailable ? state.detail
    : basisDiscussionBlocked ? null
    : null;
  const workingLabel = (startedAt: number, route: string) => {
    const seconds = Math.max(0, Math.round((now - startedAt) / 1000));
    const agent = routes.find((item) => item.route_class === route)?.execution_class === "agent";
    return `${agent ? "L'agente sta lavorando" : "Jarvis sta pensando"} · ${seconds}s`;
  };
  const composerLabel = contextEnabled ? pendingRetryReady ? "Riprova con il contesto originale" : "Invia con il contesto controllato" : activeKnowledge ? "Invia con il contesto scelto" : "Invia";

  const elapsedSince = (iso: string) => Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  const lastInteractionId = detail?.interactions[detail.interactions.length - 1]?.id;

  const renderRelayTurn = (run: RelayRunRead) => {
    const name = modelDisplayName(run.model, run.agent);
    const pendingRun = run.state === "queued" || run.state === "running";
    const failed = run.state === "failed" || run.state === "denied";
    const cleanResult = (run.result_text ?? "").replace(/```jarvis-actions\s*[\s\S]*?```/gi, "").trim();
    return <li key={`relay-${run.id}`} className="jarvis-turn jarvis-turn--followup">
      <div className={`jarvis-bubble jarvis-bubble--jarvis${pendingRun ? " is-working" : ""}${failed ? " is-failed" : ""}`}>
        <div className="jarvis-bubble__meta"><span className="jarvis-bubble__author">{name}</span><span>via Relay · subscription</span></div>
        {pendingRun ? <p className="jarvis-working" role="status"><span className="jarvis-working__dots" aria-hidden="true"><i /><i /><i /></span>Waiting for {name} via Relay… · {elapsedSince(run.started_at ?? run.created_at)}s</p> : null}
        {cleanResult && !failed ? <JarvisMessageText text={cleanResult} /> : null}
        <WorkspaceActionCards actions={run.actions ?? []} onApply={applyAction} onDismiss={dismissAction} onUndo={undoAction} />
        {failed ? <p className="jarvis-bubble__notice" role="status">Relay could not complete this request: {relayFailureMessage(run.reason_code, run.result_text)}. Nothing was sent to a paid API.</p> : null}
        {run.state === "completed" && !(run.actions ?? []).some(action => action.state === "applied") ? <p className="jarvis-bubble__advisory">Advisory answer · no project change was applied.</p> : null}
        <div className="jarvis-bubble__actions">
          {failed && run.source_interaction_id ? <button type="button" className="jarvis-link-button" disabled={cloudWorking} onClick={() => startApiEscalation(run.source_interaction_id!)}>Chiedi con chiave API…</button> : null}
          {!pendingRun ? <p className="jarvis-bubble__metadata">{name} · Relay ({run.agent}) · subscription, no API charge{run.finished_at && run.started_at ? ` · ${((Date.parse(run.finished_at) - Date.parse(run.started_at)) / 1000).toFixed(0)}s` : ""}</p> : null}
          <details className="jarvis-bubble__details"><summary aria-label="Show Relay run information"><Info size={13} aria-hidden="true" /> Info</summary><dl><div><dt>Agent</dt><dd>{run.agent}</dd></div><div><dt>Modello</dt><dd>{run.model ?? "agent default"}</dd></div><div><dt>State</dt><dd>{run.state}{run.reason_code ? ` · ${run.reason_code}` : ""}{run.stop_reason ? ` · ${run.stop_reason}` : ""}</dd></div><div><dt>Access</dt><dd>{accessModeLabel(run.access_mode)} · level {run.repository_level}</dd></div><div><dt>Turn</dt><dd>{run.turn_index}</dd></div><div><dt>Run</dt><dd><code>{run.id}</code></dd></div></dl>{run.workspace_path ? <p>Workspace <code>{run.workspace_path}</code> · head {run.head_commit ?? "unknown"}</p> : null}{run.change_summary ? <pre className="jarvis-relay-result">{run.change_summary}</pre> : null}</details>
        </div>
      </div>
    </li>;
  };

  const renderCloudTurn = (item: CloudEscalation) => <li key={`cloud-${item.id}`} className="jarvis-turn jarvis-turn--followup">
    <div className={`jarvis-bubble jarvis-bubble--jarvis${item.state === "failed" ? " is-failed" : item.response_text ? "" : " is-working"}`}>
      <div className="jarvis-bubble__meta"><span className="jarvis-bubble__author">{modelDisplayName(item.model_id)}</span><span>cloud API · {item.state}</span></div>
      {item.response_text && item.state !== "failed" ? <JarvisMessageText text={item.response_text} /> : item.state === "failed" || item.reason_code ? <p className="jarvis-bubble__notice" role="status">{cloudFailureMessage(item.reason_code)}</p> : <p>Waiting for cloud model…</p>}
      <p className="jarvis-bubble__advisory">Advisory only · no local action was applied.</p>
      <div className="jarvis-bubble__actions">
        {item.state === "confirmation_required" ? <button type="button" disabled={cloudWorking} onClick={() => void confirmCloud(item.id)}>Approve packet</button> : null}
        <p className="jarvis-bubble__metadata">{modelDisplayName(item.model_id)} · API · maximum {formatMoney(item.projected_cost_usd, "USD")} · actual {formatMoney(item.accounted_cost_eur, "EUR")}</p>
        <details className="jarvis-bubble__details"><summary aria-label="Show cloud provenance"><Info size={13} aria-hidden="true" /> Info</summary><p>{item.provider_id}/{item.model_id} · {item.task_family} · tier {item.quality_tier}</p><p>State: {item.state}{item.reason_code ? ` · ${item.reason_code}` : ""}</p><p>Tokens: {item.actual_input_tokens ?? "unknown"} in · {item.actual_output_tokens ?? "unknown"} out · derivative {item.derivative_digest} · packet {item.egress_packet_digest ?? "none"}</p></details>
      </div>
    </div>
  </li>;

  const renderRelayEscalationCard = () => <li key="relay-escalation" className="jarvis-turn jarvis-turn--followup">
    <section className="jarvis-escalation-card" aria-label="Relay escalation">
      <strong>{relayDraft?.agent ? `Ask ${modelDisplayName(relayDraft.model, relayDraft.agent)} via Relay` : "Ask a cloud model via Relay"}</strong>
      <p className="jarvis-escalation-card__note">Subscription-backed · no API charge. Only the approved text below leaves this conversation; the answer comes back here as advice.</p>
      {!relayDraft ? <p role="status">{relayEscalating ? "Checking the text and Relay availability…" : error ?? "Could not prepare this request."}</p> : <>
        {relayDraft.reason ? <p className={relayDraft.status === "ready" ? undefined : "jarvis-bubble__notice"}>{relayDraft.reason}</p> : null}
        {relayDraft.status !== "refused" ? <label className="jarvis-sidecar__field"><span>Exact text to send</span><textarea value={relayEditText} rows={4} onChange={event => { setRelayEditText(event.target.value); setRelayDraft({ ...relayDraft, status: relayDraft.status === "unavailable" ? "unavailable" : "edit_required", text_digest: null }); }} /></label> : null}
        {relayDraft.status !== "refused" && (relayDraft.image_count ?? 0) > 0 ? <>
          <label className="jarvis-sidecar__toggle"><input type="checkbox" checked={relaySendImages} disabled={relayEscalating} onChange={event => setRelaySendImages(event.target.checked)} />Send {relayDraft.image_count} screenshot{relayDraft.image_count === 1 ? "" : "s"} to Claude</label>
          <p className="jarvis-escalation-card__note">Screenshots are not screened like text.</p>
        </> : null}
        <div className="jarvis-escalation-card__actions">
          {relayDraft.status === "ready" && relayDraft.text_digest && relayEditText === relayDraft.text
            ? <button type="button" className="jarvis-primary-button" disabled={relayEscalating} onClick={() => void sendRelayEscalation()}>{relayEscalating ? "Sending…" : "Approve and send"}</button>
            : relayDraft.status !== "refused" && relayDraft.status !== "unavailable" && relayEditText.trim()
              ? <button type="button" className="jarvis-primary-button" disabled={relayEscalating} onClick={() => void prepareRelayEscalation(relaySource!, relayEditText)}>{relayEscalating ? "Checking…" : "Review edited text"}</button>
              : null}
          {relayDraft.status === "unavailable" ? <button type="button" className="jarvis-link-button" onClick={() => startApiEscalation(relaySource!)}>Chiedi con chiave API…</button> : null}
          <button type="button" className="jarvis-link-button" onClick={() => { setRelaySource(null); setRelayDraft(null); }}>Cancel</button>
        </div>
      </>}
    </section>
  </li>;

  const renderApiEscalationCard = () => <li key="api-escalation" className="jarvis-turn jarvis-turn--followup">
    <section className="jarvis-escalation-card" aria-label="Governed cloud escalation">
      <strong>Review cloud request · API key</strong>
      {cloudPendingStarted !== null ? <p className="jarvis-working" role="status"><span className="jarvis-working__dots" aria-hidden="true"><i /><i /><i /></span>Checking cloud request… · {Math.max(0, Math.floor((now - cloudPendingStarted) / 1000))}s</p> : null}
      <p className="jarvis-escalation-card__note">Metered provider path. Only the approved text below can leave this conversation.</p>
      {!cloudDraft ? <p role="status">{cloudWorking ? "Checking provider, cost and sensitivity…" : error ?? "Could not prepare this cloud request."}</p> : <>
        <p>{cloudDraft.reason}</p>
        <label className="jarvis-sidecar__field"><span>Exact text for the cloud model</span><textarea value={cloudEditText} onChange={event => { setCloudEditText(event.target.value); setCloudDraft({ ...cloudDraft, status: "edit_required", text_digest: null }); }} rows={4} /></label>
        <p>{cloudDraft.candidate ? `${modelDisplayName(cloudDraft.candidate.model_id)} (${cloudDraft.candidate.provider_id}) · maximum $${cloudDraft.candidate.max_cost_usd} · ${cloudDraft.task_family}${cloudDraft.task_family_inferred ? " (inferred)" : ""}` : `Task type: ${cloudDraft.task_family}`}</p>
        <details><summary>Advanced · task type</summary><label className="jarvis-sidecar__field"><span>Override task type</span><select value={cloudFamily || cloudDraft.task_family} onChange={event => void prepareEscalation(event.target.value, cloudSource, cloudEditText)}>{cloudDraft.family_options.map(family => <option key={family}>{family}</option>)}</select></label></details>
        <div className="jarvis-escalation-card__actions">
          {cloudDraft.status === "ready" && cloudDraft.text_digest && cloudEditText === cloudDraft.text ? <button type="button" className="jarvis-primary-button" disabled={cloudWorking} onClick={() => void sendCloud()}>{cloudWorking ? "Checking and sending…" : "Approve text and escalate"}</button> : cloudDraft.status !== "refused" && cloudEditText.trim() ? <button type="button" className="jarvis-primary-button" disabled={cloudWorking} onClick={() => void prepareEscalation(cloudFamily || undefined, cloudSource, cloudEditText)}>{cloudWorking ? "Checking…" : "Review edited text"}</button> : null}
          <button type="button" className="jarvis-link-button" onClick={() => { setCloudSource(null); setCloudDraft(null); }}>Cancel</button>
        </div>
      </>}
    </section>
  </li>;

  const renderTurnPlan = (plan: TurnPlan | null | undefined) => {
    if (!plan) return null;
    const steps = plan.steps || [];
    const findings = plan.findings || [];
    if (steps.length === 0 && findings.length === 0) return null;

    return (
      <div className="jarvis-plan-box" data-testid="jarvis-plan-box">
        {steps.length > 0 && (
          <div className="jarvis-plan-section">
            <span className="jarvis-plan-section__title">Piano</span>
            <ul className="jarvis-plan-steps">
              {steps.map((step) => {
                const statusSymbol =
                  step.status === "done" ? "✓" : step.status === "in_progress" ? "▶" : step.status === "blocked" ? "✕" : "○";
                return (
                  <li key={step.id} className={`jarvis-plan-step jarvis-plan-step--${step.status}`}>
                    <span className="jarvis-plan-step__indicator" aria-hidden="true">{statusSymbol}</span>
                    <span className="jarvis-plan-step__title">{step.title}</span>
                    {step.note ? <span className="jarvis-plan-step__note">({step.note})</span> : null}
                  </li>
                );
              })}
            </ul>
          </div>
        )}
        {findings.length > 0 && (
          <div className="jarvis-plan-section">
            <span className="jarvis-plan-section__title">Risultati annotati</span>
            <ul className="jarvis-plan-findings">
              {findings.map((f, i) => (
                <li key={`${f.key}-${i}`} className="jarvis-plan-finding">
                  <code>{f.key}</code>: <span>{f.value}{f.unit ? ` ${f.unit}` : ""}</span>
                  {f.source_ref ? <cite> ({f.source_ref})</cite> : null}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    );
  };

  const renderLiveSteps = (steps: LiveStep[] | undefined) => {
    if (!steps || steps.length === 0) return null;
    return (
      <div className="jarvis-tool-steps-box" data-testid="jarvis-tool-steps-box">
        <span className="jarvis-tool-steps__title">Passi</span>
        <ul className="jarvis-live-steps">
          {steps.map((st) => (
            <li key={st.call_id} className={`jarvis-live-step jarvis-live-step--${st.status}`}>
              <span className="jarvis-live-step__dot" aria-hidden="true" />
              <span className="jarvis-live-step__label">{st.label}</span>
              <span className="jarvis-live-step__status">{STEP_STATUS[st.status] ?? st.status}</span>
            </li>
          ))}
        </ul>
      </div>
    );
  };

  const renderNumberProvenance = (provenance: NumberProvenance | null | undefined) => {
    if (!provenance || !provenance.entries || provenance.entries.length === 0) return null;
    return (
      <details className="jarvis-number-provenance" data-testid="jarvis-number-provenance">
        <summary className="jarvis-provenance-summary" aria-label="Provenienza numeri">
          <span className="jarvis-provenance-summary__title">Provenienza numeri:</span>
          <span className="jarvis-provenance-badge jarvis-provenance-badge--verified" data-testid="provenance-summary-verified">
            {provenance.verified_count} verificat{provenance.verified_count === 1 ? "o" : "i"}
          </span>
          {provenance.unverified_count > 0 ? (
            <span className="jarvis-provenance-badge jarvis-provenance-badge--unverified" data-testid="provenance-summary-unverified">
              {provenance.unverified_count} non verificat{provenance.unverified_count === 1 ? "o" : "i"}
            </span>
          ) : null}
        </summary>
        <div className="jarvis-provenance-chips" data-testid="jarvis-provenance-chips">
          {provenance.entries.map((entry, idx) => (
            <div
              key={`${entry.raw}-${idx}`}
              className={`jarvis-provenance-chip jarvis-provenance-chip--${entry.status}`}
              data-testid={`provenance-chip-${entry.status}`}
            >
              <strong className="jarvis-provenance-chip__raw">{entry.raw}</strong>
              {entry.status === "verified" ? (
                entry.route_hint ? (
                  <a
                    href={entry.route_hint}
                    className="jarvis-provenance-chip__link"
                    data-testid="provenance-chip-link"
                    onClick={(e) => {
                      e.preventDefault();
                      pushHistoryEntry({}, entry.route_hint!);
                      window.dispatchEvent(new Event("popstate"));
                    }}
                  >
                    {entry.source_ref || entry.tool_name || "fonte"}
                  </a>
                ) : (
                  <span className="jarvis-provenance-chip__ref" data-testid="provenance-chip-ref">
                    {entry.source_ref || entry.tool_name || "verificato"}
                  </span>
                )
              ) : (
                <span className="jarvis-provenance-chip__warning" data-testid="provenance-chip-warning">
                  Non verificato
                </span>
              )}
            </div>
          ))}
        </div>
      </details>
    );
  };

  const renderAssistantContent = (
    text: string,
    consultBlocks: ConsultBlock[] | undefined,
    unsafe: boolean,
    onAction?: () => void
  ): ReactNode => {
    if (unsafe) {
      return (
        <>
          <p role="status">Jarvis non è riuscito a farne una modifica valida: non è cambiato nulla. Prova a riformulare o chiedi a un modello più forte.</p>
          {consultBlocks?.map(block => (
            <ConsultCard key={block.consult_id} block={block} onAction={onAction} />
          ))}
        </>
      );
    }

    if (!consultBlocks || consultBlocks.length === 0) {
      return <AnswerText text={text} />;
    }
    if (!text.includes("{{consult:")) {
      return (
        <>
          <AnswerText text={text} />
          {consultBlocks.map(block => <ConsultCard key={block.consult_id} block={block} onAction={onAction} />)}
        </>
      );
    }

    const blockMap = new Map<string, ConsultBlock>(consultBlocks.map(b => [b.consult_id, b]));
    const renderedIds = new Set<string>();
    const nodes: ReactNode[] = [];
    const regex = /\{\{consult:([a-zA-Z0-9_-]+)\}\}/g;
    let lastIndex = 0;
    let match: RegExpExecArray | null;

    while ((match = regex.exec(text)) !== null) {
      const consultId = match[1];
      const precedingText = text.slice(lastIndex, match.index);
      if (precedingText) {
        nodes.push(<JarvisMessageText key={`text-${lastIndex}`} text={precedingText} />);
      }
      const block = blockMap.get(consultId);
      if (block) {
        renderedIds.add(consultId);
        nodes.push(<ConsultCard key={consultId} block={block} onAction={onAction} />);
      } else {
        nodes.push(<span key={`missing-${consultId}`} className="jarvis-consult-marker">{"{{"}consult:{consultId}{"}}"}</span>);
      }
      lastIndex = match.index + match[0].length;
    }

    const trailingText = text.slice(lastIndex);
    if (trailingText) {
      nodes.push(<JarvisMessageText key={`text-${lastIndex}`} text={trailingText} />);
    }

    const missingBlocks = consultBlocks.filter(b => !renderedIds.has(b.consult_id));
    for (const block of missingBlocks) {
      nodes.push(<ConsultCard key={block.consult_id} block={block} onAction={onAction} />);
    }

    return <>{nodes}</>;
  };

  const renderInteraction = (interaction: ThreadInteraction) => {
    const running = !TERMINAL_FLOW_STATES.has(interaction.flow_state);
    const notice = outcomeNotice(interaction);
    const viaAgent = interaction.route_class === "hermes:agent";
    const synthetic = interaction.execution_class === "synthetic";
    const elapsed = interaction.elapsed_ms ?? interaction.latency_ms;
    const providerKind = interaction.execution_class === "external_provider" ? "cloud" : interaction.execution_class === "synthetic" ? "synthetic" : "local";
    const modelName = interaction.model_id ? modelDisplayName(interaction.model_id) : null;
    const unsafeAssistantText = isToolCallShaped(interaction.assistant_text);
    const roleMatch = interaction.role_id ? hermesRoles.find(r => r.role_id === interaction.role_id) : null;
    const authorLabel = synthetic
      ? "Risposta di prova"
      : viaAgent
        ? (interaction.sheldon_mode ? "Sheldon" : roleMatch?.display_name ?? interaction.role_id ?? "Jarvis")
        : "Jarvis";
    const metadata = [modelName ?? "Modello sconosciuto", providerKind, elapsed != null ? `${(elapsed / 1000).toFixed(elapsed < 10000 ? 1 : 0)}s` : null, interaction.turn_usage ? `${compactTokens(interaction.turn_usage.input_tokens)} token letti, ${compactTokens(interaction.turn_usage.output_tokens)} scritti` : null, interaction.cost_estimate_usd ? `$${interaction.cost_estimate_usd.toFixed(4)}` : null].filter(Boolean).join(" · ");
    const escalatable = !running && Boolean(interaction.assistant_text) && (interaction.execution_class === "local_compute" || viaAgent);
    const followups = sortCreatedChronologically([
      ...cloudResults.filter(item => item.source_interaction_id === interaction.id),
      ...relayRuns.filter(run => run.source_interaction_id === interaction.id || (!run.source_interaction_id && interaction.id === lastInteractionId))
    ]).map(item => "response_text" in item ? renderCloudTurn(item) : renderRelayTurn(item));
    const hasProgress = Boolean(interaction.turn_plan?.steps?.length || interaction.turn_plan?.findings?.length) || Boolean(interaction.live_steps?.length);
    return [
      <li key={`${interaction.id}-user`} className="jarvis-turn jarvis-turn--user">
        <div className="jarvis-bubble jarvis-bubble--user"><p>{interaction.user_text}</p></div>
        <div className="jarvis-bubble__actions">
          {interaction.image_count ? <span className="jarvis-bubble__metadata">{interaction.image_count} image{interaction.image_count === 1 ? "" : "s"}</span> : null}
          <button type="button" className="jarvis-icon-button" title="Modifica e richiedi" aria-label="Modifica e richiedi" onClick={() => editQuestion(interaction.user_text)}><PencilSimple size={13} aria-hidden="true" /></button>
        </div>
      </li>,
      <li key={interaction.id} className="jarvis-turn">
        <div className={`jarvis-bubble jarvis-bubble--jarvis${running ? " is-working" : ""}${notice && !interaction.assistant_text ? " is-failed" : ""}`}>
          <div className="jarvis-bubble__meta"><span className="jarvis-bubble__author">{authorLabel}</span>{running ? <span>sta lavorando…</span> : null}<WayLabels ways={interaction.ways} onDrop={running && viaAgent && selectedThreadId ? (way) => dropWay(selectedThreadId, way) : undefined} /></div>
          {running
            ? (
              <>
                <RunningAnswer activity={(interaction.activity === "Sage sta ragionando in locale" || interaction.consult_blocks?.some(b => b.state === "approved" && b.model_id === "sage")) ? "Sage sta ragionando in locale" : (interaction.activity ?? "Sta pensando…")}
                  seconds={(now - Date.parse(interaction.created_at)) / 1000} live={live} effort={live?.effort} steps={interaction.live_steps}
                  thinking={live?.interactionId === interaction.id ? live.thinking : null} onAnswerNow={viaAgent ? () => void answerWithWhatYouHave() : undefined} />
              </>
            )
            : <ThinkingBox thinking={reasoned.current.get(interaction.id)} running={false} />}
          {running ? null
            : (interaction.assistant_text || (interaction.consult_blocks && interaction.consult_blocks.length > 0))
              ? renderAssistantContent(
                  interaction.assistant_text ?? "",
                  interaction.consult_blocks,
                  unsafeAssistantText,
                  () => { if (selectedThreadId) loadDetail(selectedThreadId, true); }
                )
              : null}
          <WorkspaceActionCards actions={(interaction.actions ?? []).filter((action) => !running || action.state === "proposed")} onApply={applyAction} onDismiss={dismissAction} onUndo={undoAction}
            technicalDetails={interaction.technical_details}
            technicalInfo={unsafeAssistantText ? interaction.assistant_text : undefined} />
          {running ? null : interaction.number_check ? <NumberCheckNote check={interaction.number_check} /> : renderNumberProvenance(interaction.number_provenance)}
          {notice ? <p className="jarvis-bubble__notice" role="status">{notice}</p> : null}
          {interaction.assistant_text_truncated ? <p className="jarvis-bubble__notice">Questa risposta salvata è stata accorciata.</p> : null}
          {(interaction.verification_summary?.warning_count ?? 0) > 0 ? (
            <details className="jarvis-check jarvis-check--warning jarvis-verification-warning" data-testid="jarvis-verification-warning">
              <summary title="Controlla unità, ordini di grandezza e limiti fisici">
                ⚠ {interaction.verification_summary?.warning_count} {interaction.verification_summary?.warning_count === 1 ? "controllo" : "controlli"} da rivedere
              </summary>
              {(interaction.verification_summary?.checks?.length ?? 0) > 0 ? (
                <ul>
                  {interaction.verification_summary!.checks.map((chk, idx) => (
                    <li key={`${chk.kind}-${idx}`}>{chk.summary}</li>
                  ))}
                </ul>
              ) : null}
            </details>
          ) : null}
          {interaction.verification_summary?.status === "not_verified" ? (
            <details className="jarvis-check jarvis-verification-warning" data-testid="jarvis-verification-unverified">
              <summary title="Il controllo automatico di unità, ordini di grandezza e limiti fisici non è partito">Risposta non controllata</summary>
              <p>Il controllo automatico di unità, ordini di grandezza e limiti fisici non è partito per questa risposta.</p>
            </details>
          ) : null}
          {interaction.proposal_count ? <p className="jarvis-bubble__proposals">{interaction.proposal_count}{interaction.proposals_truncated ? "+" : ""} {interaction.proposal_count === 1 ? "proposta" : "proposte"} da rivedere: non è stato applicato nulla.</p> : null}
        </div>
        {!running ? <div className="jarvis-bubble__actions">
          {interaction.assistant_text ? <CopyButton text={interaction.assistant_text} /> : null}
          {interaction.flow_state === "partial_terminal" ? <button type="button" className="jarvis-link-button" disabled={submitting} onClick={() => setPrompt(`Continue the previous answer from where it stopped. Do not repeat the completed part. Original request: ${interaction.user_text.slice(0, 1500)}\n\nPrevious partial answer:\n${(interaction.assistant_text ?? "").slice(-8500)}`)}>Continua</button> : null}
          {interaction.flow_state === "failed_terminal" || (interaction.flow_state === "cancelled_terminal" && !interaction.assistant_text) ? <button type="button" className="jarvis-link-button" disabled={submitting} onClick={() => editQuestion(interaction.user_text)}>Riprova</button> : null}
          {interaction.assistant_text && !unsafeAssistantText && !synthetic && selectedThreadId ? <KeepAnswer kept={kept} threadId={selectedThreadId} interactionId={interaction.id} question={interaction.user_text.replace(ATTACHED_NOTE, "")} answer={interaction.assistant_text} /> : null}
          {escalatable ? <EscalateControl disabled={submitting || cloudWorking || relayEscalating} onRelay={() => void prepareRelayEscalation(interaction.id)} onApi={() => startApiEscalation(interaction.id)} /> : null}
          <details className="jarvis-bubble__details"><summary aria-label="Come ci è arrivato"><Info size={13} aria-hidden="true" /> Come ci è arrivato</summary>
          {interaction.assistant_text ? <p className="jarvis-bubble__metadata">{metadata}{interaction.assistant_text && !synthetic ? " · parere" : ""}</p> : null}
          {interaction.surface_summary && interaction.surface_summary !== surfaceBrief?.summary ? <p className="jarvis-surface-summary" title="Cosa guardava questa risposta: la pagina nel frattempo è cambiata">{interaction.surface_summary}</p> : null}
          {!running && hasProgress && (
            <details className="jarvis-turn-progress" data-testid="jarvis-turn-progress">
              <summary aria-label="Piano e passi">
                Piano e passi
                {interaction.turn_plan?.steps?.length ? ` · ${interaction.turn_plan.steps.length} punti` : ""}
                {interaction.live_steps?.length ? ` · ${interaction.live_steps.length} passi` : ""}
              </summary>
              <div className="jarvis-turn-progress__content">
                {renderTurnPlan(interaction.turn_plan)}
                {renderLiveSteps(interaction.live_steps)}
              </div>
            </details>
          )}
          <dl><div><dt>Risponde</dt><dd>{viaAgent ? "Agente Jarvis (Hermes)" : interaction.route_class ?? "Unknown"}</dd></div><div><dt>Modello</dt><dd>{interaction.model_id ?? "Unknown"}</dd></div><div><dt>Provider</dt><dd>{interaction.provider_id ?? "Unknown"}</dd></div>{interaction.inputs ? <div><dt>Ha visto</dt><dd>{seenInputs(interaction.inputs) || (viaAgent ? "solo la conversazione" : "only your message")}</dd></div> : null}<div><dt>Run state</dt><dd>{interaction.flow_state}</dd></div><div><dt>Persistence</dt><dd>{interaction.persistence_state}</dd></div><div><dt>Attempts</dt><dd>{interaction.attempt_count}</dd></div><div><dt>Tokens</dt><dd>{interaction.input_tokens ?? "unknown"} in · {interaction.output_tokens ?? "unknown"} out</dd></div>{interaction.turn_usage ? <div><dt>Whole turn</dt><dd>{interaction.turn_usage.input_tokens} in · {interaction.turn_usage.output_tokens} out ({interaction.turn_usage.reasoning_tokens} thinking) · {interaction.turn_usage.steps} step{interaction.turn_usage.steps === 1 ? "" : "s"}</dd></div> : null}<div><dt>Cost</dt><dd>{interaction.cost_estimate_usd == null ? "unknown" : `$${interaction.cost_estimate_usd}`}</dd></div><div><dt>Latency</dt><dd>{interaction.latency_ms == null ? "unknown" : `${interaction.latency_ms} ms`}</dd></div><div><dt>Flow</dt><dd><code>{interaction.flow_id}</code></dd></div></dl>{interaction.persistence_error ? <p>Persistence diagnostic: {interaction.persistence_error}</p> : null}{interaction.proposal_ids.length ? <p>Proposal refs: {interaction.proposal_ids.join(", ")}</p> : null}<p>Le risposte sono pareri: nel progetto non cambia nulla finché non accetti una proposta.</p></details>
        </div> : null}
      </li>,
      ...followups,
      relaySource === interaction.id ? renderRelayEscalationCard() : null,
      cloudSource === interaction.id ? renderApiEscalationCard() : null
    ];
  };

  const responderItems: ContextMenuItem[] = usableRoutes.map(route => ({
    id: route.route_class,
    label: `${route.route_class === routeClass ? "✓ " : ""}${responderLabel(route)}`,
    onSelect: () => chooseResponder(route.route_class)
  }));
  const optionItems: ContextMenuItem[] = [
    ...responderItems,
    ...unavailableRoutes.map(route => ({ id: `off-${route.route_class}`, label: `${responderLabel(route)} — non disponibile`, hint: route.availability.message, disabled: route.execution_class !== "agent", onSelect: () => { if (route.execution_class === "agent") chooseResponder(route.route_class); } })),
    { id: "target-jarvis", label: `${composerTarget === "jarvis" ? "✓ " : ""}Scrivi a Jarvis`, onSelect: () => setComposerTarget("jarvis") },
    ...(relayStatus?.enabled ? relayStatus.agents.map(agent => ({ id: `relay-${agent}`, label: `${composerTarget === "relay" && relayAgent === agent ? "✓ " : ""}Affida a Relay · ${modelDisplayName(null, agent)}`, onSelect: () => { setRelayAgent(agent); setComposerTarget("relay"); } })) : [])
  ];
  const activeResponderName = composerTarget === "relay" ? `Relay · ${modelDisplayName(null, relayAgent)}` : activeRoute ? responderLabel(activeRoute) : "Nessun modello";

  const trimmedHistoryQuery = historyQuery.trim().toLowerCase();
  const shownThreads = threads.filter((thread) => (thread.title ?? "").toLowerCase().includes(trimmedHistoryQuery));
  const shownSimulated = simulatedConversations.filter((sim) => {
    if (!trimmedHistoryQuery) return true;
    const haystack = [sim.title, sim.subject ?? "", sim.model_id ?? "", sim.branch_ref ?? ""].join(" ").toLowerCase();
    return haystack.includes(trimmedHistoryQuery);
  });
  const totalConversationCount = threads.length + simulatedConversations.length;
  const currentTitle = selectedSimulatedId
    ? (simulatedDetail?.title ?? simulatedConversations.find((sim) => sim.id === selectedSimulatedId)?.title)
    : threads.find((thread) => thread.id === selectedThreadId)?.title;
  const formatSimulatedTools = (tools: unknown[]): string => tools.map((tool) => {
    if (typeof tool === "string") return tool;
    if (tool && typeof tool === "object") {
      const record = tool as Record<string, unknown>;
      if (typeof record.name === "string" && record.name.trim()) return record.name.trim();
      if (typeof record.tool === "string" && record.tool.trim()) return record.tool.trim();
      if (typeof record.id === "string" && record.id.trim()) return record.id.trim();
      try {
        return JSON.stringify(tool);
      } catch {
        return "strumento";
      }
    }
    return String(tool);
  }).join(", ");
  const renderSimulatedFeedbackBox = (turnIndex: number | null, heading: string) => {
    const key = turnIndex === null ? "overall" : `turn-${turnIndex}`;
    const items = (simulatedDetail?.feedback ?? []).filter((entry) => entry.turn_index === turnIndex);
    const draft = feedbackDrafts[key] ?? "";
    const saving = feedbackSavingKey === key;
    const anySaving = feedbackSavingKey !== null;
    return (
      <div className={`jarvis-sim-feedback${turnIndex === null ? " jarvis-sim-feedback--overall" : ""}`} data-testid={`sim-feedback-${key}`}>
        <span className="jarvis-sim-feedback__title">{heading}</span>
        {items.length > 0 ? (
          <ul className="jarvis-sim-feedback__list">
            {items.map((item) => (
              <li key={item.id} className="jarvis-sim-feedback__item">
                <div className="jarvis-sim-feedback__item-meta">
                  {item.author}{item.verdict ? ` · ${item.verdict}` : ""} · {relativeTime(item.created_at)}
                </div>
                <p>{item.note}</p>
              </li>
            ))}
          </ul>
        ) : null}
        <div className="jarvis-sim-feedback__form">
          <textarea
            aria-label={heading}
            placeholder={turnIndex === null ? "Scrivi un giudizio complessivo su questa simulazione…" : "Scrivi un giudizio su questa risposta…"}
            value={draft}
            disabled={saving}
            onChange={(event) => {
              const value = event.target.value;
              setFeedbackDrafts((current) => ({ ...current, [key]: value }));
            }}
          />
          <div className="jarvis-sim-feedback__actions">
            <button
              type="button"
              className="jarvis-sim-feedback__save"
              disabled={!draft.trim() || anySaving}
              onClick={() => void submitSimulatedFeedback(turnIndex)}
            >
              {saving ? "Salvataggio…" : "Salva giudizio"}
            </button>
          </div>
        </div>
      </div>
    );
  };
  const renderSimulatedTurn = (turn: SimulatedConversationTurn) => {
    if (turn.speaker === "supervisor_sim") {
      return (
        <li key={turn.id} className="jarvis-turn jarvis-turn--user">
          <div className="jarvis-bubble jarvis-bubble--user">
            <div className="jarvis-bubble__meta">
              <span className="jarvis-bubble__author">Supervisor (simulazione)</span>
            </div>
            <JarvisMessageText text={turn.content} />
          </div>
          {renderSimulatedFeedbackBox(turn.turn_index, `Giudizio sul turno ${turn.turn_index}`)}
        </li>
      );
    }
    const metricParts = [
      turn.elapsed_ms != null ? `${(turn.elapsed_ms / 1000).toFixed(turn.elapsed_ms < 10000 ? 1 : 0)}s` : null,
      (turn.input_tokens != null || turn.output_tokens != null)
        ? `${turn.input_tokens != null ? compactTokens(turn.input_tokens) : "—"} letti / ${turn.output_tokens != null ? compactTokens(turn.output_tokens) : "—"} scritti`
        : null,
      turn.tokens_per_second != null ? `${turn.tokens_per_second.toFixed(1)} tok/s` : null,
      turn.tools_used.length > 0 ? `strumenti: ${formatSimulatedTools(turn.tools_used)}` : null,
    ].filter(Boolean);
    return (
      <li key={turn.id} className="jarvis-turn">
        <div className="jarvis-bubble jarvis-bubble--jarvis">
          <div className="jarvis-bubble__meta">
            <span className="jarvis-bubble__author">Jarvis (simulazione)</span>
            {simulatedDetail?.model_id ? <span>{modelDisplayName(simulatedDetail.model_id)}</span> : null}
          </div>
          <JarvisMessageText text={turn.content} />
          {metricParts.length > 0 ? <p className="jarvis-sim-metrics">{metricParts.join(" · ")}</p> : null}
        </div>
        {renderSimulatedFeedbackBox(turn.turn_index, `Giudizio sul turno ${turn.turn_index}`)}
      </li>
    );
  };
  const attachmentWarning = attachments.items.some((item) => item.kind === "image") && isAgent && activeModel && !activeModel.reads_images ? "Questo modello non vede le immagini."
    : attachments.items.some((item) => item.kind === "file") && !isAgent ? "I file li legge solo l'agente Jarvis."
      : activeModel?.context_window && attachments.items.reduce((sum, item) => sum + (item.text?.length ?? 0), 0) > activeModel.context_window * FILE_CHARS_PER_WINDOW_TOKEN ? "Troppo lungo per leggerlo tutto: resta fuori l'ultima parte." : null;

  const messages = detail?.interactions.length ?? 0;
  const page = surfaceBrief?.text && surfaceBrief.surface !== "none" ? surfaceBrief : null;
  const sentKeptIds = new Set(keptIds);
  const seen: SeenItem[] = [
    ...(page ? [{ id: "page", label: productDisplayText(page.summary), text: productDisplayText(page.text), detail: pageShared ? null : "Jarvis non può leggere né cambiare questa pagina", off: !pageShared, onRemove: () => setPageShared(false), onAdd: () => setPageShared(true) }] : []),
    ...(messages && isAgent ? [{ id: "conversation", label: `${messages} messagg${messages === 1 ? "io" : "i"} prima`, detail: "Per lasciarli fuori apri una nuova conversazione" }] : []),
    ...attachments.items.filter((item) => item.state === "ready").map((item) => ({ id: item.id, label: item.name, tokens: item.text ? estimateTokens(item.text) : null, onRemove: () => attachments.remove(item.id) })),
    ...(activeKnowledge ? [{ id: "knowledge", label: `${activeKnowledge.included_count} selected record${activeKnowledge.included_count === 1 ? "" : "s"}` }] : []),
    ...(contextEnabled ? [{ id: "records", label: "Dati del progetto", tokens: preview?.estimated_token_count, onRemove: () => setContextEnabled(false) }] : []),
    ...(localResponder ? kept.items.map((item) => ({ id: item.id, label: item.title, text: item.text, detail: `Tenuta · ${item.source.split(" Question: ")[0]}`, off: !sentKeptIds.has(item.id), onRemove: () => kept.choose(item.id, false), onAdd: sentKeptIds.size < MAX_KEPT_SENT ? () => kept.choose(item.id, true) : undefined })) : [])
  ];

  return <div className={`jarvis-sidecar${wide ? " jarvis-sidecar--wide" : ""}${dropping ? " is-dropping" : ""}`} data-testid="jarvis-sidecar"
    onDragOver={(event) => { if (event.dataTransfer.types.includes("Files")) { event.preventDefault(); setDropping(true); } }}
    onDragLeave={(event) => { if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setDropping(false); }}
    onDrop={(event) => { setDropping(false); if (event.dataTransfer.files.length) { event.preventDefault(); attachments.add(event.dataTransfer.files); } }}>
    <header className="jarvis-sidecar__header">
      <div className="jarvis-sidecar__title">
        <h2 id="jarvis-sidecar-title" tabIndex={-1} data-sidecar-focus>Jarvis</h2>
        <span className={`jarvis-status jarvis-status--${state.tone}`} role="status" title={state.detail} aria-label={state.label} aria-description={state.detail}><i aria-hidden="true" /><span>{state.label}</span></span>
      </div>
      <div className="jarvis-sidecar__header-actions">
        <button type="button" className="jarvis-icon-button jarvis-icon-button--new-conversation" onClick={() => selectThread(null)} disabled={!workspaceId || submitting || (selectedThreadId === null && selectedSimulatedId === null)} title="Nuova conversazione" aria-label="Nuova conversazione"><ChatCircleDots size={15} aria-hidden="true" /><span>Nuova conversazione</span></button>
        <button type="button" className="jarvis-icon-button" aria-pressed={wide} aria-label={wide ? "Chat più stretta" : "Chat più larga"} title={wide ? "Chat più stretta" : "Chat più larga"} onClick={toggleWide}>{wide ? <ArrowsInLineHorizontal size={15} aria-hidden="true" /> : <ArrowsOutLineHorizontal size={15} aria-hidden="true" />}</button>
        <SidecarChromeActions />
      </div>
    </header>

    <div className="jarvis-sidecar__shelf">
    {workspaceId && (totalConversationCount > 0 || simulatedHistoryError !== null) ? <details className="jarvis-sidecar__history" onToggle={(event) => { if (event.currentTarget.open) refreshThreads(); }}><summary title="Conversazioni"><span>{currentTitle || "Nuova conversazione"}</span><small>{totalConversationCount} conversazion{totalConversationCount === 1 ? "e" : "i"}</small></summary>
      {totalConversationCount > 6 || simulatedConversations.length > 0 ? <input type="search" aria-label="Cerca nelle conversazioni" placeholder="Cerca nelle conversazioni" value={historyQuery} onChange={(event) => setHistoryQuery(event.target.value)} /> : null}
      {simulatedHistoryError ? <p className="jarvis-sidecar__error" role="alert" data-testid="sim-history-error">{simulatedHistoryError}</p> : null}
      {shownThreads.length > 0 ? (
        <ul>
          {shownThreads.map((thread) => <li key={thread.id}><button type="button" aria-current={thread.id === selectedThreadId ? "true" : undefined} onClick={(event) => { event.currentTarget.closest("details")?.removeAttribute("open"); selectThread(thread.id); }}><span>{thread.title || "Senza titolo"}</span><small>{relativeTime(thread.last_activity_at)}</small></button></li>)}
        </ul>
      ) : null}
      {shownSimulated.length > 0 ? (
        <section className="jarvis-sim-history" aria-label="Simulazioni (sola lettura)">
          <h3 className="jarvis-sim-history__heading" data-testid="sim-history-heading">Simulazioni (sola lettura)</h3>
          <ul>
            {shownSimulated.map((sim) => <li key={`sim-${sim.id}`}><button type="button" aria-current={sim.id === selectedSimulatedId ? "true" : undefined} onClick={(event) => { event.currentTarget.closest("details")?.removeAttribute("open"); selectSimulatedConversation(sim.id); }}><span>{sim.title || "Senza titolo"}<span className="jarvis-sim-badge">Simulazione</span>{!sim.workspace_id ? <span className="jarvis-sim-badge jarvis-sim-badge--global">Globale</span> : null}</span><small>{relativeTime(sim.updated_at)}</small></button></li>)}
          </ul>
        </section>
      ) : null}
      {!shownThreads.length && !shownSimulated.length && !simulatedHistoryError ? <p className="jarvis-sidecar__hint">Nessuna conversazione trovata</p> : null}
    </details> : null}

    {!selectedSimulatedId ? <ResearchJobsControls workspaceId={workspaceId} threadId={selectedThreadId} initialQuestion={prompt} /> : null}
    </div>

    <ol className="jarvis-sidecar__transcript" aria-label="Conversazione con Jarvis" aria-live="polite" ref={openTranscript} onScroll={(event) => { const list = event.currentTarget; followTranscript.current = list.scrollHeight - list.scrollTop - list.clientHeight < 80; }}>
      {selectedSimulatedId ? (
        <>
          <li className="jarvis-sim-banner" role="note" data-testid="sim-readonly-banner">
            <strong>Conversazione simulata dal supervisor — sola lettura. Non entra in memoria né nelle decisioni.</strong>
            {simulatedDetail ? (
              <span className="jarvis-sim-banner__meta">
                {[
                  simulatedDetail.subject,
                  simulatedDetail.branch_ref ? `branch: ${simulatedDetail.branch_ref}` : null,
                  simulatedDetail.model_id ? `modello: ${simulatedDetail.model_id}` : null,
                  simulatedDetail.simulator_model ? `simulatore: ${simulatedDetail.simulator_model}` : null,
                  simulatedDetail.status ? `stato: ${simulatedDetail.status}` : null,
                  simulatedDetail.workspace_id ? `workspace: ${simulatedDetail.workspace_id}` : "globale",
                ].filter(Boolean).join(" · ")}
              </span>
            ) : null}
          </li>
          {simulatedLoading || !simulatedDetail ? (
            <li className="jarvis-sidecar__welcome">{simulatedLoading ? "Carico la simulazione…" : "Simulazione non disponibile."}</li>
          ) : (
            <>
              {simulatedDetail.turns.map(renderSimulatedTurn)}
              <li className="jarvis-turn">
                {renderSimulatedFeedbackBox(null, "Giudizio del manutentore")}
              </li>
            </>
          )}
        </>
      ) : (
        <>
          {!workspaceId ? <li className="jarvis-sidecar__welcome">Scegli un progetto per parlare con Jarvis.</li>
            : !detail && !showOptimistic ? <li className="jarvis-sidecar__welcome">{loadingThreads ? "Carico le conversazioni…" : "Chiedi qualcosa su questo progetto."}</li> : null}
          {detail?.interactions.flatMap(renderInteraction)}
          {showOptimistic && inFlight ? [
            <li className="jarvis-turn jarvis-turn--user" key="in-flight-user"><div className="jarvis-bubble jarvis-bubble--user"><p>{inFlight.prompt}</p></div></li>,
            <li className="jarvis-turn" key="in-flight">
              <div className="jarvis-bubble jarvis-bubble--jarvis is-working">
                <div className="jarvis-bubble__meta"><span className="jarvis-bubble__author">{optimisticAuthor}</span><span>sta lavorando…</span></div>
                <RunningAnswer activity={workingLabel(inFlight.startedAt, inFlight.routeClass)} seconds={(now - inFlight.startedAt) / 1000} live={live} />
                {hermesCold ? <p className="jarvis-bubble__notice">Il primo messaggio avvia l'agente; poi risponde prima.</p> : null}
              </div>
            </li>
          ] : null}
        </>
      )}
    </ol>

    {!selectedSimulatedId ? <>{pinnedContent}</> : null}
    {selectedSimulatedId && simulatedError ? <p className="jarvis-sidecar__error" role="alert">{simulatedError}</p> : null}
    {!selectedSimulatedId && error && !relaySource && !cloudSource ? <p className="jarvis-sidecar__error" role="alert">{error}</p> : null}
    {!selectedSimulatedId && error && (relaySource || cloudSource) && (relayDraft || cloudDraft) ? <p className="jarvis-sidecar__error" role="alert">{error}</p> : null}
    {!selectedSimulatedId && basisDiscussionBlocked && <p className="jarvis-sidecar__error" role="status">Project Basis discussion is unavailable under the current sensitivity controls. Prepare a written proposal above, or clear selected context to ask a general question.</p>}

    {!selectedSimulatedId ? <form onSubmit={(event) => void submit(event)} className="jarvis-sidecar__composer">
      {composerTarget === "jarvis" ? <JarvisSees items={seen}>
        <div className="jarvis-sidecar__context-body">
          {contextualContent ? <section className={stageContextClassName} aria-label="Current stage context">{contextualContent}</section> : null}
          <label className="jarvis-sidecar__toggle"><input type="checkbox" checked={contextEnabled} disabled={submitting || Boolean(activeKnowledge)} onChange={(event) => { setContextEnabled(event.target.checked); setError(null); }} />Dati del progetto</label>
          {contextEnabled && previewLoading ? <p className="jarvis-sidecar__hint">Building context preview…</p> : null}
          {contextEnabled && preview ? <details><summary>Context pack · {preview.included_count} records · ~{preview.estimated_token_count} tokens</summary><p>Digest <code>{preview.context_digest ?? "empty"}</code></p><p>{preview.char_count} characters · {preview.dropped_count} dropped</p><ul>{preview.context_sources_manifest.map((source) => <li key={`${source.type}:${source.id}:${source.source}`}>{source.type ?? "record"}: {source.id ?? source.source}</li>)}</ul></details> : null}
          {contextEnabled ? <button type="button" className="jarvis-link-button" onClick={() => setPreviewNonce((current) => current + 1)} disabled={!workspaceId || previewLoading || submitting}>Refresh context preview</button> : null}
          {pendingRetryReady && contextEnabled ? <p className="jarvis-sidecar__hint">A retry keeps the originally inspected context digest.</p> : null}
        </div>
      </JarvisSees> : null}
      {composerTarget === "relay" && relayStatus?.enabled ? <div className="jarvis-sidecar__relay-target">
        <p className="jarvis-sidecar__hint">Task for {modelDisplayName(null, relayAgent)} via Relay · {accessModeLabel(relayStatus.access_mode)} access at level {relayStatus.repository_level}. {relayStatus.blocked_reason ?? "Only submit a task that contains no strategic or domain IP."}</p>
        <label className="jarvis-sidecar__toggle"><input type="checkbox" checked={relayAttested} disabled={relayWorking} onChange={event => setRelayAttested(event.target.checked)} />This task contains no strategic/domain IP (cloud-safe)</label>
      </div> : null}
      {waiting.map((item) => <p key={item.id} className="jarvis-queued" role="status"><span>{queuePaused ? "Non inviato" : "Poi"}: {item.text}</span>
        {queuePaused ? <button type="button" className="jarvis-link-button" onClick={() => { setError(null); setQueuePaused(false); }}>Invia</button> : null}
        <button type="button" className="jarvis-link-button" onClick={() => takeBack(item)}>Riprendi</button></p>)}
      {composerTarget === "jarvis" && roleUnavailableReason ? <p className="jarvis-sidecar__error jarvis-role-unavailable" role="alert">{roleUnavailableReason}</p> : null}
      <div className="jarvis-sidecar__input">
        <AttachmentChips attachments={attachments} warning={attachmentWarning} />
        {composerTarget === "jarvis" && isAgent && matchingCommands(prompt).length ? <ul className="jarvis-commands" aria-label="Comandi">{matchingCommands(prompt).map((command) =>
          <li key={command.name}><button type="button" onClick={() => pickCommand(command)}><strong>{command.name}</strong><span>{command.help}</span></button></li>)}</ul> : null}
        <textarea id="jarvis-prompt" aria-label={composerTarget === "relay" ? "Task for the Relay agent" : "Message"} value={prompt} ref={promptRef} onPaste={(event) => { if (event.clipboardData.files.length) { event.preventDefault(); attachments.add(event.clipboardData.files); } }} onChange={(event) => setPrompt(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); event.currentTarget.form?.requestSubmit(); } }} maxLength={MAX_PROMPT_CHARS} rows={Math.min(8, Math.max(2, prompt.split("\n").length))} disabled={!workspaceId} placeholder={composerTarget === "relay" ? "Task for the Relay agent…" : dictation.interim || (runningHere ? "Scrivi il prossimo messaggio…" : "Chiedi a Jarvis…")} />
        <div className="jarvis-sidecar__tools">
          {composerTarget === "jarvis" ? <AttachButton attachments={attachments} disabled={!workspaceId} /> : null}
          <DictateButton dictation={dictation} disabled={!workspaceId} />
          {composerTarget === "jarvis" && isAgent ? <details className="jarvis-role-menu"><summary className="jarvis-chip" title="Chi risponde">{sheldonMode && selectedRoleId === "isaac" ? "Sheldon" : currentRoleOption?.display_name}</summary><div className="jarvis-role-chooser" role="radiogroup" aria-label="Hermes persona">
        <div className="jarvis-role-options">
          {hermesRoles.map(role => (
            <label key={role.role_id} className={`jarvis-role-option${selectedRoleId === role.role_id ? " is-selected" : ""}${!role.available ? " is-unavailable" : ""}`}>
              <input
                type="radio"
                name="hermes-role"
                value={role.role_id}
                checked={selectedRoleId === role.role_id}
                onChange={() => setSelectedRoleId(role.role_id)}
                disabled={submitting}
              />
              <span className="jarvis-role-name">{role.display_name}</span>
              <span className="jarvis-role-purpose">{role.purpose}</span>
              {!role.available && <span className="jarvis-role-badge">non disponibile</span>}
            </label>
          ))}
        </div>
        {selectedRoleId === "isaac" ? <label className="jarvis-sidecar__toggle jarvis-sheldon-mode">
          <input
            type="checkbox"
            checked={sheldonMode}
            onChange={e => setSheldonMode(e.target.checked)}
            disabled={submitting}
          />
          Sheldon: cerca i punti deboli
        </label> : null}
          </div></details> : null}
          {composerTarget === "jarvis" && isAgent && activeModel?.default_effort ? <EffortControl value={effort} onChange={(next) => { setEffort(next); storeEffort(next); }} /> : null}
          {dictation.interim || dictation.error ? <span className={`jarvis-sidecar__dictation${dictation.error ? " is-error" : ""}`} role={dictation.listening ? undefined : "status"}>{dictation.interim || dictation.error}</span> : null}
          {composerTarget === "jarvis" && <ComposerPairing />}
          <span className="jarvis-sidecar__tools-gap" />
          {composerTarget === "jarvis" && runningAgent && prompt.trim() ? <button type="button" className="jarvis-link-button" title="Invialo come nuova domanda quando finisce questa risposta" onClick={() => void submit(undefined, true)}>Dopo questa risposta</button> : null}
          {composerTarget === "jarvis" && runningAgent ? <StopButton stopping={stopping} onStop={() => void stopAnswer()} /> : null}
        {composerTarget === "jarvis" && runningAgent && !prompt.trim() ? null : <button type="submit" disabled={!workspaceId || !prompt.trim() || loadingThreads || (composerTarget === "jarvis" ? (!activeRoute || !effectiveRouteAvailable || !contextReady || attachments.busy) : (!relayAgent || !relayAttested || relayWorking || Boolean(relayStatus?.blocked_reason)))} className="jarvis-send" aria-label={composerTarget === "relay" ? "Send to Relay agent" : composerLabel} title={composerTarget === "relay" ? "Send to Relay agent" : runningAgent ? "Diglielo adesso, mentre lavora" : runningHere ? "Invia quando finisce questa risposta" : composerLabel}>{relayWorking ? <span className="jarvis-working__dots" aria-hidden="true"><i /><i /><i /></span> : <ArrowUp size={16} weight="bold" aria-hidden="true" />}</button>}
        </div>
      </div>
      <div className="jarvis-sidecar__composer-bar">
        <ResponderMenu items={optionItems} disabled={submitting || relayWorking}>{activeResponderName} ▾</ResponderMenu>
        <ChatHud
          model={isAgent || activeRoute?.execution_class === "local_compute" ? activeModel : null}
          live={live}
          last={lastUsage}
          localModels={localModels}
          switchingModelId={switchingModelId}
          unloadingModel={unloadingModel}
          workerPause={workerPause}
          togglingWorkerPause={togglingWorkerPause}
          disabled={turnRunning || submitting || relayWorking}
          onSelectModel={(id) => { void switchLocalModel(id); }}
          onUnloadModel={() => { void unloadCurrentModel(); }}
          onToggleWorkerPause={(paused, unload) => { void toggleWorkerPause(paused, unload); }}
        />
        {sendDisabledReason && !effectiveRouteAvailable && composerTarget === "jarvis" ? <small className="jarvis-sidecar__hint">{roleUnavailableReason ?? sendDisabledReason}</small> : null}
      </div>
    </form> : null}
  </div>;
}

function ComposerPairing() {
  const picker = useRef<HTMLInputElement>(null);
  const verified = useSyncExternalStore(subscribeComposerSession, composerVerified);
  useEffect(() => { void composerHeaders(API_BASE_URL); }, []);
  return <div className="jarvis-composer-pairing">
    <span role="status">{verified === null ? "Verifica della sessione…" : verified
      ? "Sessione verificata"
      : "Sessione non verificata. Puoi usare la chat, ma per registrare direttive o modificare la coda devi verificare la sessione."}</span>
    {verified === false && <span id="composer-pairing-instructions">Seleziona il file composer-bootstrap.token nella cartella ~/.local/state/jarvisos.</span>}
    {!verified && <button type="button" className="jarvis-link-button" disabled={verified === null}
      aria-describedby={verified === false ? "composer-pairing-instructions" : undefined}
      onClick={() => picker.current?.click()}>
      Seleziona file
    </button>}
    <input ref={picker} type="file" hidden accept=".token" onChange={event => {
      const file = event.currentTarget.files?.[0];
      event.currentTarget.value = "";
      if (file) void composerHeaders(API_BASE_URL, file);
    }} />
  </div>;
}
