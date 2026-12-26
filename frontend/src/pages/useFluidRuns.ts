import { useCallback, useEffect, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import { getComponentCfdRunEvents, listComponentCfdRuns, stopComponentCfdRun, type CfdRun } from "../api/designProject";
import { follow, noFollow, type Follow } from "../components/space3d/fluidRunLogic";
import { isActiveState } from "./cfdRunConsole";

const EVERY_MS = 1000;
export type Past = Readonly<{ follow: Follow; failed: boolean }>;

/**
 * The run being computed on a part, wherever it was started (this page, the chat): its residuals as the solver writes
 * them, one stop, and the list of runs read again when it ends.
 */
export function useFluidRuns(projectId: string | null, versionId: string | null, componentId: string | null, runs: readonly CfdRun[] | null, onRuns: (runs: CfdRun[]) => void) {
  const heard = useRef(onRuns);
  heard.current = onRuns;
  const active = runs?.find((run) => run.component_id === componentId && isActiveState(run.state)) ?? null;
  // The run just followed stays on screen with its curves after it ends, until another one starts.
  const [followed, setFollowed] = useState<string | null>(null);
  const [state, setState] = useState<Follow>(noFollow);
  const [problem, setProblem] = useState<string | null>(null);
  // Kept apart from the reading problem: the next good reading must not hide that the stop was not received.
  const [stopProblem, setStopProblem] = useState<string | null>(null);
  const [past, setPast] = useState<Past>({ follow: noFollow(), failed: false });
  const wanted = useRef<string | null>(null), ended = useRef<string | null>(null);
  const activeId = active?.run_id ?? null;
  const activeStateRef = useRef<string | null>(active?.state ?? null);
  activeStateRef.current = active?.state ?? null;
  useEffect(() => { setFollowed(null); setState(noFollow()); setProblem(null); setStopProblem(null); setPast({ follow: noFollow(), failed: false }); wanted.current = null; }, [componentId, versionId]);
  useEffect(() => { if (activeId) setFollowed(activeId); }, [activeId]);

  const refresh = useCallback(async () => {
    if (!projectId || !versionId || !componentId) return;
    heard.current(await listComponentCfdRuns(projectId, versionId, componentId));
  }, [projectId, versionId, componentId]);

  useEffect(() => {
    if (!followed || !projectId || !versionId || !componentId) return;
    let live = true, cursor = 0, timer: ReturnType<typeof setTimeout> | undefined;
    setState(noFollow(followed)); setProblem(null); setStopProblem(null); ended.current = null;
    const read = async () => {
      try {
        const page = await getComponentCfdRunEvents(projectId, versionId, componentId, followed, cursor);
        if (!live) return;
        cursor = Math.max(cursor, page.cursor);
        setState((current) => follow(current, page)); setProblem(null);
        if (page.live && activeStateRef.current !== null && page.state !== activeStateRef.current) {
          void refresh().catch(() => undefined);
        }
        if (page.events.length >= 500) { void read(); return; }
        if (!page.live) { await refresh(); ended.current = followed; return; }
      } catch { if (live) setProblem("Non riesco a leggere l'avanzamento: riprovo."); }
      if (live) timer = setTimeout(() => void read(), EVERY_MS);
    };
    void read();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [followed, projectId, versionId, componentId, refresh]);

  // An older reading of the list can arrive last and call an ended run "running" again: ask until the list agrees.
  useEffect(() => {
    if (!activeId || ended.current !== activeId) return;
    const timer = setTimeout(() => { void refresh().catch(() => undefined); }, EVERY_MS);
    return () => clearTimeout(timer);
  }, [activeId, runs, refresh]);

  // A run asked for in the chat shows here as one started with the button.
  useEffect(() => listenForJarvisChange(() => { void refresh().catch(() => undefined); }), [refresh]);

  const stop = useCallback(async (keepLastState?: boolean) => {
    if (!activeId || !projectId || !versionId || !componentId) return;
    setStopProblem(null);
    try {
      await stopComponentCfdRun(
        projectId,
        versionId,
        componentId,
        activeId,
        keepLastState !== undefined ? { keep_last_state: keepLastState } : undefined,
      );
      await refresh();
    }
    catch { setStopProblem("La richiesta di fermare il calcolo non è arrivata: riprova."); }
  }, [activeId, projectId, versionId, componentId, refresh]);

  /** Read the curves of a run that already ended, also while another one computes. */
  const look = useCallback(async (runId: string) => {
    if (!projectId || !versionId || !componentId) return;
    wanted.current = runId;
    let read = noFollow(runId), failed = false;
    try {
      for (let cursor = 0; ;) {
        const page = await getComponentCfdRunEvents(projectId, versionId, componentId, runId, cursor);
        read = follow(read, page);
        if (page.events.length < 500 || page.cursor <= cursor) break;
        cursor = page.cursor;
      }
    } catch { failed = true; }
    if (wanted.current === runId) setPast({ follow: read, failed });
  }, [projectId, versionId, componentId]);
  return { active, follow: state, past, problem: stopProblem ?? problem, refresh, stop, look };
}
