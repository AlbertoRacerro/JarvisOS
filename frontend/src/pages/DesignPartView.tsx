import { useEffect, useState } from "react";
import { getComponentCfdRun, getComponentCfdRunFields3d, type CfdRun } from "../api/designProject";
import FluidDock, { MotionDock, type Shown } from "../components/space3d/FluidDock";
import type { Follow } from "../components/space3d/fluidRunLogic";
import LiveRun from "../components/space3d/LiveRun";
import SpaceCanvas, { type GeometryState } from "../components/space3d/SpaceCanvas";
import type { Lens, Motion } from "../components/space3d/space3dLogic";
import { validField3d } from "./cfdField3d";
import { coverageLabel, notConverged } from "./cfdResultsCompare";
import type { Past } from "./useFluidRuns";

type Read = Readonly<{ shown: Shown | null; state: "none" | "loading" | "ready" | "missing" | "too_large" | "failed" }>;

/** The computed field of one finished run, with the density it was solved for (it turns the solver's pressure into Pa). */
function useRunField(projectId: string, versionId: string, componentId: string, run: CfdRun | undefined): Read {
  const [read, setRead] = useState<Read & { id?: string }>({ shown: null, state: "none" });
  const id = run?.state === "finished" ? run.run_id : undefined;
  useEffect(() => {
    if (!id || !run) return;
    let live = true;
    setRead({ shown: null, state: "loading", id });
    void Promise.all([getComponentCfdRunFields3d(projectId, versionId, componentId, id), getComponentCfdRun(projectId, versionId, componentId, id).catch(() => null)])
      .then(([field, detail]) => {
        if (!live) return;
        if (field.status !== "available") setRead({ id, state: field.status === "too_large" ? "too_large" : "missing", shown: null });
        else if (!validField3d(field)) setRead({ id, state: "failed", shown: null });
        else setRead({ id, state: "ready", shown: { run, field, density: detail?.contract?.fluid.density_kg_m3 ?? null } });
      }).catch(() => { if (live) setRead({ id, state: "failed", shown: null }); });
    return () => { live = false; };
  }, [projectId, versionId, componentId, id]); // eslint-disable-line react-hooks/exhaustive-deps
  return id && read.id === id ? read : { shown: null, state: id ? "loading" : "none" };
}

/** What the run was asked to reach: the target its residuals are read against, and where it gives up. */
function useRunSolver(projectId: string, versionId: string, componentId: string, runId: string | undefined) {
  const [read, setRead] = useState<{ id: string; target: number; maxIterations: number } | null>(null);
  useEffect(() => {
    if (!runId) return;
    let live = true;
    void getComponentCfdRun(projectId, versionId, componentId, runId).then((run) => {
      if (live && run.contract) setRead({ id: runId, target: run.contract.solver.residual_target, maxIterations: run.contract.solver.max_iterations });
    }).catch(() => undefined);
    return () => { live = false; };
  }, [projectId, versionId, componentId, runId]);
  return read && read.id === runId ? read : null;
}

/** The part, whatever the physics: one 3D view that keeps its place while the lens changes, and the charts tied to it. */
export default function DesignPartView({ projectId, versionId, componentId, geometryUrl, geometryState, lens, runs, runsRead, motion, follow, past, problem, onStop, onLook }: Readonly<{
  projectId: string; versionId: string; componentId: string; geometryUrl: string | null; geometryState: GeometryState; lens: Lens;
  /** The runs chosen in the inspector: the first is painted on the part, the second is the "before" of the charts. */
  runs: readonly CfdRun[];
  /** Until the list of runs is read, nothing can be said about them. */
  runsRead: "loading" | "failed" | "ready"; motion: Motion | null;
  /** The run being followed, and the ways to stop it or read an older one's residuals. */
  follow: Follow; past: Past; problem: string | null; onStop(keepLastState?: boolean): Promise<void>; onLook(runId: string): void;
}>) {
  const [station, setStation] = useState<number | null>(null);
  useEffect(() => { setStation(null); }, [componentId]);
  const finished = runs.filter((run) => run.state === "finished");
  const first = useRunField(projectId, versionId, componentId, finished[0]);
  const second = useRunField(projectId, versionId, componentId, finished[1]);
  const waiting = runs[0] && runs[0].state !== "finished" ? runs[0] : null;
  const solver = useRunSolver(projectId, versionId, componentId, runs[0]?.run_id);
  const fluid = lens === "fluid";
  const message = !fluid ? null : waiting ? (first.shown ? waiting.live ? "In attesa del risultato: sul pezzo vedi la prova di prima" : "Sul pezzo vedi la prova di prima" : null) : first.state === "loading" ? "Apro il campo calcolato…" : first.state === "missing" ? "Questa simulazione non ha un campo 3D da mostrare" : first.state === "too_large" ? "Il campo 3D di questa simulazione è troppo grande per la vista" : first.state === "failed" ? "Il campo 3D di questa simulazione non si è letto"
    : first.state === "none" ? (runsRead === "ready" ? "Nessuna simulazione finita scelta per questo pezzo" : runsRead === "failed" ? "Le simulazioni di questo pezzo non si sono lette" : "Cerco le simulazioni…") : finished[0] && finished[0].user_stopped_kept ? "Fermata da te tenendo l'ultimo stato (non a convergenza)" : finished[0] && notConverged(finished[0]) ? "Non a convergenza: valori dell'ultima iterazione" : null;
  return <div className="space3d-part">
    <SpaceCanvas geometryUrl={geometryUrl} geometryState={geometryState} lens={lens} field={first.shown?.field ?? null} density={first.shown?.density ?? null}
      scope={finished[0] ? coverageLabel(finished[0]) : null} motion={motion} station={station} onStation={setStation} />
    {message ? <p role="status" className="space3d-part__message">{message}</p> : null}
    {fluid && waiting ? <LiveRun run={waiting} follow={follow} target={solver?.target ?? null} maxIterations={solver?.maxIterations ?? null} problem={problem} onStop={onStop} />
      : fluid ? <FluidDock run={finished[0]} previous={finished[1]} shown={first.shown} before={second.shown} station={station} onStation={setStation} follow={follow.runId === finished[0]?.run_id && follow.points.length ? follow : past.follow} failed={past.failed} target={solver?.target ?? null} onLook={onLook} /> : null}
    {lens === "structure" ? <MotionDock motion={motion} /> : null}
  </div>;
}
