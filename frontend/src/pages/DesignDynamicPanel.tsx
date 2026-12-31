import { useCallback, useEffect, useState, type ReactNode } from "react";
import { designTarget } from "../app/designTargets";
import { getDraft, listDrafts, type DraftProjection, type DraftSummary } from "../api/processDraft";
import DynamicPanel from "../components/dynamic/DynamicPanel";
import { isTerminal } from "../components/dynamic/dynamicLogic";
import { useDynamicRuns } from "../components/dynamic/RunsPanel";
import NewTimeRun, { TimeRunLive } from "../components/dynamic/NewTimeRun";
import TimeBar from "../components/dynamic/TimeBar";
import AxialOxygenPanel from "../components/design/AxialOxygenPanel";

type DynamicPanelProps = Readonly<{ workspaceId: string; draft: DraftProjection; onUpdated(next: DraftProjection): void; onValues(values: ReadonlyMap<string, string> | null): void; setup: ReactNode; axialAsk: number }>;

/** The time line of the finished runs, and behind one button everything that prepares, starts and compares them. */
function TimeDock({ workspaceId, draft, onUpdated, onValues, setup, axialAsk }: DynamicPanelProps) {
  const read = useDynamicRuns(workspaceId, draft.draft_id, draft.revision);
  const [sharedTimeCursor, setSharedTimeCursor] = useState<{ runId: string; timeS: number } | null>(null);
  const moveCursor = useCallback((runId: string, timeS: number) => setSharedTimeCursor({ runId, timeS }), []);
  const selectCursorRun = useCallback((runId: string) => setSharedTimeCursor((current) => current?.runId === runId ? current : { runId, timeS: 0 }), []);
  const [choice, setChoice] = useState<boolean | null>(axialAsk > 0 || null);
  // The full settings are read only once asked for.
  const [all, setAll] = useState(axialAsk > 0);
  useEffect(() => { if (axialAsk) { setChoice(true); setAll(true); } }, [axialAsk]);
  const finished = read.runs.some((run) => run.status === "succeeded"), running = read.runs.some((run) => !isTerminal(run.status));
  // Without a run to read, the only useful thing here is preparing one.
  // Once open it stays open: a run finishing meanwhile must not throw away what is being edited.
  useEffect(() => { if (read.loaded && !finished) setChoice((value) => value ?? true); }, [read.loaded, finished]);
  const open = choice ?? false;
  const timeBarCursor = sharedTimeCursor && read.runs.some((run) => run.job_id === sharedTimeCursor.runId && run.status === "succeeded")
    ? sharedTimeCursor : null;
  return <>
    <div className="design-time__head">
      {finished ? <TimeBar workspaceId={workspaceId} draft={draft} runs={read.runs} onValues={onValues} selectedRunId={timeBarCursor?.runId ?? null}
        cursorTimeS={timeBarCursor?.timeS ?? null} onCursorChange={moveCursor} onRunChange={selectCursorRun} />
        : <p role="status">{!read.loaded ? "Cerco le prove nel tempo…" : running ? "La prima prova è in corso." : "Nessuna prova nel tempo: scegli meteo e durata, poi avviala."}</p>}
      <button type="button" className={open ? undefined : "primary-button"} aria-expanded={open} onClick={() => setChoice(!open)} {...designTarget("design.time.setup")}>{open ? "Chiudi" : "Nuova prova"}</button>
    </div>
    <TimeRunLive workspaceId={workspaceId} draftId={draft.draft_id} runs={read.runs} refresh={read.refresh} />
    {open ? <div className="design-time__setup">
      <NewTimeRun key={draft.draft_id} workspaceId={workspaceId} draft={draft} runs={read.runs} onUpdated={onUpdated} refresh={read.refresh} onStarted={() => setChoice(false)} />
      <details className="design-project__fold" open={all} onToggle={(event) => setAll(event.currentTarget.open)}><summary>Tutte le impostazioni, programmi e confronti</summary>
        {all ? <>{setup}<DynamicPanel key={draft.draft_id} workspaceId={workspaceId} draft={draft} guided onUpdated={onUpdated} runsRead={read}
          sharedTimeCursor={sharedTimeCursor} onTimeCursorChange={moveCursor} /></> : null}</details>
    </div> : null}
  </>;
}

// Impianto › Nel tempo: the time simulation of the flowsheet above it, never a screen of its own. It works on the draft
// the flowsheet shows; another draft of the version is one choice away and the choice lives in the URL (&draft=<id>).
export default function DesignDynamicPanel({ workspaceId, plantDraftIds, requestedDraftId, flow, onChooseDraft, onOpenPlant, onValues, axialAsk = 0 }: Readonly<{
  workspaceId: string; plantDraftIds: readonly string[]; requestedDraftId: string | null;
  /** The draft on the flowsheet and its revision: an edit there is read again here before anything is saved. */
  flow: Readonly<{ draftId: string; revision: string }> | null;
  onChooseDraft(draftId: string | null, replace?: boolean): void; onOpenPlant(): void;
  onValues(values: ReadonlyMap<string, string> | null): void;
  /** Counts the requests for the oxygen along the tube: each one opens it again. */
  axialAsk?: number;
}>) {
  const [drafts, setDrafts] = useState<DraftSummary[] | null>(null);
  const [draft, setDraft] = useState<DraftProjection | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [linkMissed, setLinkMissed] = useState(false);

  // A flowsheet created in the editor after the list was read: read the list again.
  const unlisted = flow && drafts && !drafts.some((row) => row.draft_id === flow.draftId) ? flow.draftId : null;
  useEffect(() => {
    let live = true;
    setError(null);
    void listDrafts(workspaceId).then((rows) => { if (live) setDrafts(rows); })
      .catch((cause: unknown) => { if (live) setError(cause instanceof Error ? cause.message : "Process drafts are unavailable."); });
    return () => { live = false; };
  }, [workspaceId, unlisted]);
  const known = (id: string | null | undefined) => (id && drafts?.some((row) => row.draft_id === id) ? id : undefined);
  // The Plant flowsheet shows the bound draft, or the first one while no component binds a draft.
  const plantIds = plantDraftIds.length ? plantDraftIds : drafts?.length ? [drafts[0].draft_id] : [];
  const chosenId = drafts ? known(requestedDraftId) ?? known(flow?.draftId) ?? plantIds.map(known).find(Boolean) ?? drafts[0]?.draft_id : undefined;
  // A draft in the URL that is not in this version (a stale link, another version's choice) is corrected in place, and the screen says so.
  useEffect(() => {
    if (drafts && requestedDraftId && requestedDraftId !== flow?.draftId && !known(requestedDraftId)) { setLinkMissed(true); onChooseDraft(null, true); }
  }, [drafts, requestedDraftId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    let live = true;
    setDraft(null);
    if (chosenId) {
      setError(null);
      void getDraft(workspaceId, chosenId).then((next) => { if (live) setDraft(next); })
        .catch((cause: unknown) => { if (live) setError(cause instanceof Error ? cause.message : "The Process draft is unavailable."); });
    }
    return () => { live = false; };
  }, [workspaceId, chosenId]);
  const flowRevision = flow && flow.draftId === chosenId ? flow.revision : null;
  useEffect(() => {
    if (!flowRevision || !chosenId || !draft || draft.revision === flowRevision) return;
    let live = true;
    void getDraft(workspaceId, chosenId).then((next) => { if (live) setDraft(next); }).catch(() => undefined);
    return () => { live = false; };
  }, [flowRevision]); // eslint-disable-line react-hooks/exhaustive-deps
  const nameOf = (id: string | undefined) => drafts?.find((row) => row.draft_id === id)?.name ?? "un altro";

  const setup = <>
    {drafts && drafts.length > 1 ? <div className="design-project__dynamic-draft">
      <label htmlFor="design-dynamic-draft">Flowsheet da simulare</label>
      <select id="design-dynamic-draft" value={chosenId ?? ""} onChange={(event) => { setLinkMissed(false); onChooseDraft(event.target.value); }} {...designTarget("design.dynamic.draft")}>
        {drafts.map((row) => <option key={row.draft_id} value={row.draft_id}>{row.name}{plantIds.includes(row.draft_id) ? " · Plant" : ""}</option>)}
      </select>
    </div> : null}
    <AxialOxygenPanel key={`axial-${chosenId ?? "default"}-${axialAsk}`} workspaceId={workspaceId} draft={draft} initialOpen={axialAsk > 0} />
  </>;
  return <section className="design-time" aria-label="Nel tempo" {...designTarget("design.panel.dynamic")}>
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    {drafts === null && !error ? <p role="status">Apro il flowsheet…</p> : null}
    {drafts && !drafts.length ? <p>Non c'è ancora un flowsheet da simulare.{" "}<button type="button" onClick={onOpenPlant}>Disegnalo in Regime</button></p> : null}
    {linkMissed ? <p role="status">Il flowsheet richiesto non è in questa versione; mostro {nameOf(chosenId)}.</p> : null}
    {draft ? <TimeDock key={draft.draft_id} workspaceId={workspaceId} draft={draft} onValues={onValues} setup={setup} axialAsk={axialAsk}
      onUpdated={(next) => setDraft((current) => (current?.draft_id === next.draft_id ? next : current))} /> : null}
  </section>;
}
