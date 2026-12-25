import { useEffect, useState } from "react";
import { getComponentCfdRun, getComponentCfdRunFields3d, type CfdRun } from "../api/designProject";
import FluidDock, { MotionDock, type Shown } from "../components/space3d/FluidDock";
import SpaceCanvas, { type GeometryState } from "../components/space3d/SpaceCanvas";
import type { Lens, Motion } from "../components/space3d/space3dLogic";
import { validField3d } from "./cfdField3d";
import { coverageLabel, notConverged } from "./cfdResultsCompare";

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

/** The part, whatever the physics: one 3D view that keeps its place while the lens changes, and the charts tied to it. */
export default function DesignPartView({ projectId, versionId, componentId, geometryUrl, geometryState, lens, runs, runsRead, motion }: Readonly<{
  projectId: string; versionId: string; componentId: string; geometryUrl: string | null; geometryState: GeometryState; lens: Lens;
  /** The runs chosen in the inspector: the first is painted on the part, the second is the "before" of the charts. */
  runs: readonly CfdRun[];
  /** Until the list of runs is read, nothing can be said about them. */
  runsRead: "loading" | "failed" | "ready"; motion: Motion | null;
}>) {
  const [station, setStation] = useState<number | null>(null);
  useEffect(() => { setStation(null); }, [componentId]);
  const finished = runs.filter((run) => run.state === "finished");
  const first = useRunField(projectId, versionId, componentId, finished[0]);
  const second = useRunField(projectId, versionId, componentId, finished[1]);
  const fluid = lens === "fluid";
  const message = !fluid ? null : first.state === "loading" ? "Apro il campo calcolato…" : first.state === "missing" ? "Questa simulazione non ha un campo 3D da mostrare" : first.state === "too_large" ? "Il campo 3D di questa simulazione è troppo grande per la vista" : first.state === "failed" ? "Il campo 3D di questa simulazione non si è letto"
    : first.state === "none" ? (runsRead === "ready" ? "Nessuna simulazione finita scelta per questo pezzo" : runsRead === "failed" ? "Le simulazioni di questo pezzo non si sono lette" : "Cerco le simulazioni…") : finished[0] && notConverged(finished[0]) ? "Non a convergenza: valori dell'ultima iterazione" : null;
  return <div className="space3d-part">
    <SpaceCanvas geometryUrl={geometryUrl} geometryState={geometryState} lens={lens} field={first.shown?.field ?? null} density={first.shown?.density ?? null}
      scope={finished[0] ? coverageLabel(finished[0]) : null} motion={motion} station={station} onStation={setStation} />
    {message ? <p role="status" className="space3d-part__message">{message}</p> : null}
    {fluid ? <FluidDock run={finished[0]} previous={finished[1]} shown={first.shown} before={second.shown} station={station} onStation={setStation} /> : null}
    {lens === "structure" ? <MotionDock motion={motion} /> : null}
  </div>;
}
