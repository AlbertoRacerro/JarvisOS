import { useCallback, useEffect, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import { getComponentCfdRunEvents, listComponentCfdRuns, stopComponentCfdRun, type CfdRun } from "../api/designProject";
import { follow, noFollow, type Follow } from "../components/space3d/fluidRunLogic";
import { isActiveState } from "./cfdRunConsole";

const EVERY_MS = 1000;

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
  const activeId = active?.run_id ?? null;
  useEffect(() => { setFollowed(null); setState(noFollow()); setProblem(null); }, [componentId, versionId]);
  useEffect(() => { if (activeId) setFollowed(activeId); }, [activeId]);

  const refresh = useCallback(async () => {
    if (!projectId || !versionId || !componentId) return;
    heard.current(await listComponentCfdRuns(projectId, versionId, componentId));
  }, [projectId, versionId, componentId]);

  useEffect(() => {
    if (!followed || !projectId || !versionId || !componentId) return;
    let live = true, cursor = 0, timer: ReturnType<typeof setTimeout> | undefined;
    setState(noFollow(followed)); setProblem(null);
    const read = async () => {
      try {
        const page = await getComponentCfdRunEvents(projectId, versionId, componentId, followed, cursor);
        if (!live) return;
        cursor = Math.max(cursor, page.cursor);
        setState((current) => follow(current, page)); setProblem(null);
        if (page.events.length >= 500) { void read(); return; }
        if (!page.live) { await refresh(); return; }
      } catch { if (live) setProblem("Non riesco a leggere l'avanzamento: riprovo."); }
      if (live) timer = setTimeout(() => void read(), EVERY_MS);
    };
    void read();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [followed, projectId, versionId, componentId, refresh]);

  // A run asked for in the chat shows here as one started with the button.
  useEffect(() => listenForJarvisChange(() => { void refresh().catch(() => undefined); }), [refresh]);

  const stop = useCallback(async () => {
    if (!activeId || !projectId || !versionId || !componentId) return;
    try { await stopComponentCfdRun(projectId, versionId, componentId, activeId); await refresh(); }
    catch { setProblem("La richiesta di fermare il calcolo non è arrivata: riprova."); }
  }, [activeId, projectId, versionId, componentId, refresh]);

  /** Read the curves of a run that already ended. */
  const look = useCallback((runId: string) => { if (!activeId) setFollowed(runId); }, [activeId]);
  return { active, follow: state, problem, refresh, stop, look };
}
