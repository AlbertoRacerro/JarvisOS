import type { ProcessSurface } from "../components/ai/workspaceActionPresentation";

// ADR-061 observe slot: every published surface carries an epoch that moves exactly when a published field changes,
// so a pointer or plan step computed at one epoch can be refused at another. Republishing identical content keeps it.
type Unstamped<T> = Omit<T, "epoch">;
function stamper<T extends { epoch: number }>() {
  let epoch = 0, last: string | null = null;
  const stamp = (next: Unstamped<T>): T => {
    const content = JSON.stringify(next);
    if (content !== last) { epoch += 1; last = content; }
    return { ...next, epoch } as T;
  };
  stamp.invalidate = () => { last = null; };
  return stamp;
}

const SURFACE_EVENT = "jarvis:workspace-surface";
const stampProcess = stamper<ProcessSurface>();
let processSurface: ProcessSurface = stampProcess({ draft_id: null, revision: null, process_selection: [] });

export function publishProcessSurface(next: Unstamped<ProcessSurface>): void {
  processSurface = stampProcess(next);
  window.dispatchEvent(new CustomEvent(SURFACE_EVENT, { detail: processSurface }));
}

export function currentProcessSurface(): ProcessSurface { return processSurface; }

export function listenForProcessSurface(listener: (next: ProcessSurface) => void): () => void {
  const receive = (event: Event) => listener((event as CustomEvent<ProcessSurface>).detail);
  window.addEventListener(SURFACE_EVENT, receive);
  return () => window.removeEventListener(SURFACE_EVENT, receive);
}

// Spec 229 acceptance 6: read-only Design state for later guidance (224/225). It stays in the page beside the
// Process surface: nothing here is sent to the backend or a model, and nothing reads it to act.
export type DesignPanelState = "available" | "empty" | "loading" | "unavailable" | "not_checked";
// `disabled` maps a registered target the owner currently disables to the owner's reason (ADR-061 cluster 4).
export type DesignSurface = Readonly<{
  route_id: "design-project";
  epoch: number;
  workspace_id: string | null;
  example: boolean;
  version_id: string | null;
  version_label: string | null;
  stage: string;
  component_id: string | null;
  component_name: string | null;
  node: string | null;
  panels: Readonly<Record<string, DesignPanelState>>;
  disabled: Readonly<Record<string, string>>;
}>;
const DESIGN_SURFACE_EVENT = "jarvis:design-surface";
const stampDesign = stamper<DesignSurface>();
let designSurface: DesignSurface | null = null;

export function publishDesignSurface(next: Unstamped<DesignSurface> | null): void {
  if (next === null && designSurface !== null) stampDesign.invalidate();
  designSurface = next ? stampDesign(next) : null;
  window.dispatchEvent(new CustomEvent(DESIGN_SURFACE_EVENT, { detail: designSurface }));
}

// Before any project is open the Design landing has no surface of its own; the shell publishes the workspace list's
// state in the same shape so "not yet" (loading) is distinguishable from "not there" (ADR-061 R07).
export function publishWorkspaceListSurface(state: "loading" | "unavailable"): void {
  publishDesignSurface({ route_id: "design-project", workspace_id: null, example: false, version_id: null, version_label: null,
    stage: "", component_id: null, component_name: null, node: null, panels: { workspaces: state }, disabled: {} });
}

export function currentDesignSurface(): DesignSurface | null { return designSurface; }

export function listenForDesignSurface(listener: (next: DesignSurface | null) => void): () => void {
  const receive = (event: Event) => listener((event as CustomEvent<DesignSurface | null>).detail);
  window.addEventListener(DESIGN_SURFACE_EVENT, receive);
  return () => window.removeEventListener(DESIGN_SURFACE_EVENT, receive);
}

// While Jarvis works on an answer the open page follows what it does: its edits, and the calculations it starts.
let jarvisWorking = false;
const WORKING_EVENT = "jarvis:working";
export function publishJarvisWorking(next: boolean): void {
  if (next === jarvisWorking) return;
  jarvisWorking = next;
  window.dispatchEvent(new CustomEvent(WORKING_EVENT, { detail: next }));
}
export function listenForJarvisWorking(listener: (working: boolean) => void): () => void {
  const receive = (event: Event) => listener((event as CustomEvent<boolean>).detail);
  listener(jarvisWorking);
  window.addEventListener(WORKING_EVENT, receive);
  return () => window.removeEventListener(WORKING_EVENT, receive);
}

// "Let me see": the page Jarvis is working on opens by itself.
const SCREEN_EVENT = "jarvis:screen";
export function publishJarvisScreen(href: string): void { window.dispatchEvent(new CustomEvent(SCREEN_EVENT, { detail: href })); }
export function listenForJarvisScreen(listener: (href: string) => void): () => void {
  const receive = (event: Event) => listener((event as CustomEvent<string>).detail);
  window.addEventListener(SCREEN_EVENT, receive);
  return () => window.removeEventListener(SCREEN_EVENT, receive);
}

// Jarvis changed something of the project: an open page reads itself again, and the boxes that changed are pointed at.
const CHANGE_EVENT = "jarvis:change";
export function publishJarvisChange(): void { window.dispatchEvent(new Event(CHANGE_EVENT)); }
export function listenForJarvisChange(listener: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, listener);
  return () => window.removeEventListener(CHANGE_EVENT, listener);
}

export type WorkspaceActionEvent = {
  workspaceId: string; surface: "process" | "bluecad" | "studio" | "versions" | "environment" | "development" | "decisions" | "queue" | "memory" | "local_files" | "local_shell"; state: "applied" | "undone";
  draftId?: string | null; resultRevision?: string | null; candidateId?: string | null; childCandidateId?: string | null;
};

export function publishWorkspaceAction(event: WorkspaceActionEvent): void {
  window.dispatchEvent(new CustomEvent("jarvis:workspace-action", { detail: event }));
}
