import { useEffect, useState } from "react";
import {
  getComponentCfdRun,
  getComponentCfdRunFields3d,
  getComponentGenericCfdRunFields3d,
  type CfdRun,
  type GenericCfdField3d,
  type GenericCfdRun,
} from "../api/designProject";
import FluidDock, { MotionDock, type Shown } from "../components/space3d/FluidDock";
import type { Follow } from "../components/space3d/fluidRunLogic";
import LiveRun from "../components/space3d/LiveRun";
import SpaceCanvas, { type GeometryState } from "../components/space3d/SpaceCanvas";
import type { AvailableGenericField, Lens, Motion } from "../components/space3d/space3dLogic";
import { validField3d, validGenericField3d } from "./cfdField3d";
import { formatStaleReasons } from "./cfdGenericFlowSetup";
import { coverageLabel, newestFirst, notConverged } from "./cfdResultsCompare";
import type { Past } from "./useFluidRuns";
import { shortDigest } from "./studyTemplateForm";

type Read = Readonly<{ shown: Shown | null; state: "none" | "loading" | "ready" | "missing" | "too_large" | "failed" }>;
type GenericShown = Readonly<{ run: GenericCfdRun; field: AvailableGenericField; density: number | null }>;
type GenericRead = Readonly<{
  shown: GenericShown | null;
  raw: GenericCfdField3d | null;
  state: "none" | "loading" | "ready" | "unavailable" | "too_large" | "failed";
  reason?: string;
}>;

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

function useGenericRunField(
  projectId: string,
  versionId: string,
  componentId: string,
  run: GenericCfdRun | undefined,
  refreshKey = "",
  runsLoading = false,
): GenericRead {
  const [read, setRead] = useState<GenericRead & { key?: string }>({ shown: null, raw: null, state: "none" });
  const id = run?.state === "finished" ? run.run_id : undefined;
  const ppDigest = run?.postprocess_setup_digest ?? "";
  const exportValid = run?.postprocess_export_valid;
  const runStale = run?.stale ? "1" : "0";
  const fieldKey = id
    ? `${projectId}:${versionId}:${componentId}:${id}:${ppDigest}:${exportValid ?? ""}:${runStale}:${refreshKey}`
    : "";
  useEffect(() => {
    if (runsLoading || !id || !run || !fieldKey) return;
    let live = true;
    setRead({ shown: null, raw: null, state: "loading", key: fieldKey });
    void getComponentGenericCfdRunFields3d(projectId, versionId, componentId, id)
      .then((payload) => {
        if (!live) return;
        const rawRho = payload.rho_ref_kg_m3 ?? run.settings?.values?.rho_ref;
        const density = typeof rawRho === "number" && Number.isFinite(rawRho) ? rawRho : null;
        if (payload.status === "too_large") {
          setRead({ key: fieldKey, state: "too_large", shown: null, raw: payload, reason: payload.reason });
        } else if (payload.status === "unavailable") {
          setRead({ key: fieldKey, state: "unavailable", shown: null, raw: payload, reason: payload.reason });
        } else if (!validGenericField3d(payload)) {
          setRead({ key: fieldKey, state: "failed", shown: null, raw: payload });
        } else {
          setRead({ key: fieldKey, state: "ready", shown: { run, field: payload, density }, raw: payload });
        }
      })
      .catch(() => {
        if (live) setRead({ key: fieldKey, state: "failed", shown: null, raw: null });
      });
    return () => {
      live = false;
    };
  }, [projectId, versionId, componentId, id, fieldKey, runsLoading]); // eslint-disable-line react-hooks/exhaustive-deps
  return !runsLoading && id && read.key === fieldKey ? read : { shown: null, raw: null, state: id ? "loading" : "none" };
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
export default function DesignPartView({ projectId, versionId, componentId, geometryUrl, geometryState, lens, runs, genericRuns = [], genericRunsLoading = false, genericRefreshKey = "", runsRead, motion, follow, past, problem, onStop, onLook }: Readonly<{
  projectId: string; versionId: string; componentId: string; geometryUrl: string | null; geometryState: GeometryState; lens: Lens;
  /** The runs chosen in the inspector: the first is painted on the part, the second is the "before" of the charts. */
  runs: readonly CfdRun[];
  genericRuns?: readonly GenericCfdRun[];
  genericRunsLoading?: boolean;
  genericRefreshKey?: string;
  /** Until the list of runs is read, nothing can be said about them. */
  runsRead: "loading" | "failed" | "ready"; motion: Motion | null;
  /** The run being followed, and the ways to stop it or read an older one's residuals. */
  follow: Follow; past: Past; problem: string | null; onStop(keepLastState?: boolean): Promise<void>; onLook(runId: string): void;
}>) {
  const [station, setStation] = useState<number | null>(null);
  const [chosenGenericId, setChosenGenericId] = useState<string | null>(null);
  const [resultsKind, setResultsKind] = useState<"pipe" | "generic" | null>(null);
  useEffect(() => { setStation(null); setChosenGenericId(null); setResultsKind(null); }, [componentId]);
  const finished = runs.filter((run) => run.state === "finished");
  const orderedGeneric = newestFirst(genericRuns);
  const useGeneric = orderedGeneric.length > 0 && (runs.length === 0 || resultsKind === "generic");
  const activeGenericRun = useGeneric
    ? (orderedGeneric.find((r) => r.run_id === chosenGenericId)
      ?? orderedGeneric.find((r) => r.state === "finished")
      ?? orderedGeneric[0])
    : undefined;
  const activeGenericFinished = activeGenericRun?.state === "finished" ? activeGenericRun : undefined;

  const first = useRunField(projectId, versionId, componentId, finished[0]);
  const second = useRunField(projectId, versionId, componentId, finished[1]);
  const genericFirst = useGenericRunField(
    projectId,
    versionId,
    componentId,
    activeGenericFinished,
    genericRefreshKey,
    genericRunsLoading,
  );
  const waiting = runs[0] && runs[0].state !== "finished" ? runs[0] : null;
  const solver = useRunSolver(projectId, versionId, componentId, runs[0]?.run_id);
  const fluid = lens === "fluid";

  const genericStaleReasons = Array.from(new Set([
    ...(genericFirst.raw?.stale_reasons ?? []),
    ...(activeGenericRun?.stale_reasons ?? []),
  ]));
  const genericStale = Boolean(genericFirst.raw?.stale) || Boolean(activeGenericRun?.stale);
  const genericNotConverged = Boolean(
    activeGenericFinished
    && activeGenericFinished.solver_mode !== "twoPhaseEulerFoam"
    && (genericFirst.raw?.user_stopped_kept
      || genericFirst.raw?.residual_converged === false
      || activeGenericFinished.user_stopped_kept
      || activeGenericFinished.residual_converged === false),
  );
  const genericCoverage = genericFirst.raw?.coverage ?? activeGenericRun?.coverage;
  const genericUnmodelled = [
    ...(genericCoverage?.unmodelled ?? []).map((u) => ({
      id: u.id,
      label: u.title ?? u.label ?? u.id,
      detail: u.detail ?? "",
    })),
    ...(genericCoverage?.entries ?? [])
      .filter((e) => e.category === "unmodelled_physics" || e.status === "skipped")
      .map((e) => ({ id: e.id, label: e.label, detail: e.detail })),
  ];
  const genericScopeText = activeGenericRun
    ? `${activeGenericRun.solver_mode}${genericUnmodelled.length ? ` · non modellato: ${genericUnmodelled.map((u) => u.label).join(", ")}` : ""}`
    : null;

  const genericMessage = !fluid || !useGeneric ? null
    : genericFirst.state === "loading" ? "Apro il campo 3D calcolato…"
    : genericFirst.state === "too_large" ? (genericFirst.reason ?? "Il campo 3D di questa simulazione è troppo grande per la vista")
    : genericFirst.state === "unavailable" ? (genericFirst.reason ?? "Questa simulazione non ha un campo 3D da mostrare")
    : genericFirst.state === "failed" ? "Il campo 3D di questa simulazione non si è letto"
    : genericNotConverged ? "Non a convergenza: valori dell'ultima iterazione"
    : null;

  const message = !fluid ? null
    : useGeneric ? genericMessage
    : waiting ? (first.shown ? waiting.live ? "In attesa del risultato: sul pezzo vedi la prova di prima" : "Sul pezzo vedi la prova di prima" : null) : first.state === "loading" ? "Apro il campo calcolato…" : first.state === "missing" ? "Questa simulazione non ha un campo 3D da mostrare" : first.state === "too_large" ? "Il campo 3D di questa simulazione è troppo grande per la vista" : first.state === "failed" ? "Il campo 3D di questa simulazione non si è letto"
    : first.state === "none" ? (runsRead === "ready" ? "Nessuna simulazione finita scelta per questo pezzo" : runsRead === "failed" ? "Le simulazioni di questo pezzo non si sono lette" : "Cerco le simulazioni…") : finished[0] && finished[0].user_stopped_kept ? "Fermata da te tenendo l'ultimo stato (non a convergenza)" : finished[0] && notConverged(finished[0]) ? "Non a convergenza: valori dell'ultima iterazione" : null;
  return <div className="space3d-part">
    {fluid && runs.length > 0 && orderedGeneric.length > 0 ? (
      <div className="space3d-dock__note">
        <label htmlFor="cfd-results-kind">Risultati CFD</label>{" "}
        <select id="cfd-results-kind" value={useGeneric ? "generic" : "pipe"}
          onChange={(event) => setResultsKind(event.target.value === "generic" ? "generic" : "pipe")}
        >
          <option value="pipe">Simulazione tubo</option>
          <option value="generic">Campo CFD 3D</option>
        </select>
      </div>
    ) : null}
    <SpaceCanvas geometryUrl={geometryUrl} geometryState={geometryState} lens={lens}
      field={useGeneric ? null : (first.shown?.field ?? null)}
      genericField={useGeneric ? (genericFirst.shown?.field ?? null) : null}
      density={useGeneric ? (genericFirst.shown?.density ?? null) : (first.shown?.density ?? null)}
      scope={finished[0] ? coverageLabel(finished[0]) : null}
      genericScope={useGeneric ? genericScopeText : null}
      motion={motion} station={station} onStation={setStation} />
    {(fluid && useGeneric && genericStale) || message ? (
      <div className="space3d-part__messages">
        {fluid && useGeneric && genericStale ? (
          <p role="alert" className="design-project__error space3d-part__message">
            Campo 3D obsoleto: {formatStaleReasons(genericStaleReasons)}.
          </p>
        ) : null}
        {message ? <p role="status" className="space3d-part__message">{message}</p> : null}
      </div>
    ) : null}
    {fluid && useGeneric ? (
      <section className="space3d-dock" aria-label="Risultati CFD 3D">
        {orderedGeneric.length > 1 ? (
          <div className="space3d-dock__note">
            <label htmlFor="generic-results-run">Prova 3D</label>{" "}
            <select
              id="generic-results-run"
              value={activeGenericRun?.run_id ?? ""}
              onChange={(event) => setChosenGenericId(event.target.value)}
            >
              {orderedGeneric.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.solver_mode} · {r.state} · {r.run_id.slice(0, 8)}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        {activeGenericRun ? (
          <p className="space3d-dock__note">
            Prova {activeGenericRun.run_id.slice(0, 8)} · {activeGenericRun.solver_mode}
            {activeGenericRun.final_time ? ` · t = ${activeGenericRun.final_time}` : ""}
            {` · mesh ${activeGenericRun.mesh_run_id.slice(0, 8)}`}
            {genericFirst.raw?.postprocess_setup_digest ? ` · post-process ${shortDigest(genericFirst.raw.postprocess_setup_digest)}` : ""}
            {typeof (genericFirst.raw?.rho_ref_kg_m3 ?? activeGenericRun.settings?.values?.rho_ref) === "number"
              ? ` · ρ_ref = ${genericFirst.raw?.rho_ref_kg_m3 ?? activeGenericRun.settings?.values?.rho_ref} kg/m³`
              : ""}
            {genericFirst.raw?.source_files?.length ? ` · file: ${genericFirst.raw.source_files.join(", ")}` : ""}
          </p>
        ) : null}
        {genericUnmodelled.length ? (
          <details className="space3d-dock__note" aria-label="Fisica non modellata (Spec 470)">
            <summary>Fisica non modellata ({genericUnmodelled.length})</summary>
            <ul>
              {genericUnmodelled.map((u) => (
                <li key={u.id}>
                  <strong>{u.label}</strong>
                  {u.detail ? `: ${u.detail}` : ""}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </section>
    ) : fluid && waiting ? <LiveRun run={waiting} follow={follow} target={solver?.target ?? null} maxIterations={solver?.maxIterations ?? null} problem={problem} onStop={onStop} />
      : fluid ? <FluidDock run={finished[0]} previous={finished[1]} shown={first.shown} before={second.shown} station={station} onStation={setStation} follow={follow.runId === finished[0]?.run_id && follow.points.length ? follow : past.follow} failed={past.failed} target={solver?.target ?? null} onLook={onLook} /> : null}
    {lens === "structure" ? <MotionDock motion={motion} /> : null}
  </div>;
}
