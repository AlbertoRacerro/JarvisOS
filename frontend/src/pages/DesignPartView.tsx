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
import SpaceCanvas, { type CameraSyncState, type GeometryState } from "../components/space3d/SpaceCanvas";
import { flowGradient, number, type AvailableGenericField, type Lens, type Motion } from "../components/space3d/space3dLogic";
import { validField3d, validGenericField3d, type GenericFieldKey } from "./cfdField3d";
import { formatStaleReasons } from "./cfdGenericFlowSetup";
import { coverageLabel, newestFirst, notConverged } from "./cfdResultsCompare";
import { compareGenericRuns, defaultGenericComparePair, shouldShowGenericResults } from "./fluidJourney";
import type { Past } from "./useFluidRuns";
import { shortDigest } from "./studyTemplateForm";
import "./fluidJourney.css";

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
export default function DesignPartView({ projectId, versionId, componentId, geometryUrl, geometryState, lens, runs, genericRuns = [], genericRunsLoading = false, genericRefreshKey = "", runsRead, motion, follow, past, problem, onStop, onLook, compareGenericIds = null, onCompareGenericIds, onEditGenericRun, onOpenGenericRun }: Readonly<{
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
  /** Spec 518: side-by-side generic CFD run selection and Edit & Rerun callback. */
  compareGenericIds?: readonly string[] | null;
  onCompareGenericIds?(ids: string[]): void;
  onEditGenericRun?(run: GenericCfdRun): void;
  onOpenGenericRun?(runId: string): void;
}>) {
  const [station, setStation] = useState<number | null>(null);
  const [chosenGenericId, setChosenGenericId] = useState<string | null>(null);
  const [chosenCompareId, setChosenCompareId] = useState<string | null>(null);
  const [sharedFieldName, setSharedFieldName] = useState<GenericFieldKey>("U");
  const [cameraSync, setCameraSync] = useState<CameraSyncState | null>(null);
  const [resultsKind, setResultsKind] = useState<"pipe" | "generic" | null>(null);
  const compareKey = compareGenericIds?.join(",") ?? "";
  useEffect(() => { setStation(null); setChosenGenericId(null); setChosenCompareId(null); setCameraSync(null); setResultsKind(null); }, [componentId]);
  useEffect(() => { setChosenGenericId(null); setChosenCompareId(null); setResultsKind(null); }, [compareKey]);
  const finished = runs.filter((run) => run.state === "finished");
  const orderedGeneric = newestFirst(genericRuns);
  const finishedGeneric = orderedGeneric.filter((r) => r.state === "finished");
  const useGeneric = shouldShowGenericResults({
    pipeRunCount: runs.length,
    genericRuns: orderedGeneric,
    resultsKind,
    compareGenericIds,
  });
  const defaultPair = useGeneric ? defaultGenericComparePair(orderedGeneric, compareGenericIds) : [];
  const primaryId = chosenGenericId ?? defaultPair[0] ?? orderedGeneric[0]?.run_id ?? null;
  const secondaryId = chosenCompareId !== null
    ? (chosenCompareId || null)
    : (compareGenericIds !== null
      ? (defaultPair[1] && defaultPair[1] !== primaryId ? defaultPair[1] : null)
      : (defaultPair[1] && defaultPair[1] !== primaryId ? defaultPair[1] : null));
  const activeGenericRun = useGeneric
    ? (orderedGeneric.find((r) => r.run_id === primaryId)
      ?? orderedGeneric.find((r) => r.state === "finished")
      ?? orderedGeneric[0])
    : undefined;
  const compareGenericRun = useGeneric && secondaryId && secondaryId !== activeGenericRun?.run_id
    ? finishedGeneric.find((r) => r.run_id === secondaryId)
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
  const genericSecond = useGenericRunField(
    projectId,
    versionId,
    componentId,
    compareGenericRun,
    genericRefreshKey,
    genericRunsLoading,
  );
  const waiting = runs[0] && runs[0].state !== "finished" ? runs[0] : null;
  const solver = useRunSolver(projectId, versionId, componentId, runs[0]?.run_id);
  const fluid = lens === "fluid";
  const sideBySide = Boolean(fluid && useGeneric && activeGenericFinished && compareGenericRun);
  const comparison = sideBySide
    ? compareGenericRuns(activeGenericFinished!, genericFirst.raw, compareGenericRun!, genericSecond.raw)
    : null;
  const activeFieldStatus = comparison?.fieldStatuses[sharedFieldName] ?? null;
  const sharedScale = activeFieldStatus?.compatible ? { min: activeFieldStatus.min, max: activeFieldStatus.max } : null;
  const notifyCamera = (sourceId: string) => (state: { position: [number, number, number]; target: [number, number, number] }) => {
    setCameraSync((prev) => ({ position: state.position, target: state.target, sourceId, seq: (prev?.seq ?? 0) + 1 }));
  };
  const choosePrimary = (nextId: string) => {
    const prevPrimary = activeGenericRun?.run_id ?? null;
    const prevSecondary = secondaryId;
    const swapped = Boolean(
      activeGenericFinished
      && prevPrimary
      && prevSecondary
      && nextId === prevSecondary
      && prevPrimary !== nextId,
    );
    const nextSecondary = swapped
      ? prevPrimary
      : (prevSecondary && prevSecondary !== nextId ? prevSecondary : null);
    setChosenGenericId(nextId);
    setChosenCompareId(nextSecondary ?? "");
    onCompareGenericIds?.(nextSecondary ? [nextId, nextSecondary] : [nextId]);
  };
  const chooseSecondary = (nextId: string) => {
    setChosenCompareId(nextId);
    if (activeGenericRun) {
      onCompareGenericIds?.(nextId ? [activeGenericRun.run_id, nextId] : [activeGenericRun.run_id]);
    }
  };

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
    {sideBySide && activeGenericFinished && compareGenericRun && comparison ? (
      <div className="fluid-compare-grid" aria-label="Confronto campi CFD 3D affiancati">
        {([
          { paneId: "run-a", label: "Prova A", run: activeGenericFinished, read: genericFirst },
          { paneId: "run-b", label: "Prova B", run: compareGenericRun, read: genericSecond },
        ] as const).map(({ paneId, label, run, read }) => {
          const paneStaleReasons = Array.from(new Set([...(read.raw?.stale_reasons ?? []), ...(run.stale_reasons ?? [])]));
          const paneStale = Boolean(read.raw?.stale) || Boolean(run.stale);
          const paneNotConv = run.solver_mode !== "twoPhaseEulerFoam" && (
            Boolean(read.raw?.user_stopped_kept) || read.raw?.residual_converged === false
            || Boolean(run.user_stopped_kept) || run.residual_converged === false
          );
          return (
            <div key={paneId} className="fluid-compare-pane" aria-label={`${label}: ${run.run_id.slice(0, 8)}`}>
              <div className="fluid-compare-pane__head">
                <span>
                  <strong>{label}</strong> · {run.run_id.slice(0, 8)} · {run.solver_mode}
                  {run.final_time ? ` · t = ${run.final_time}` : ""}
                  {` · mesh ${run.mesh_run_id.slice(0, 8)}`}
                </span>
                {onEditGenericRun ? (
                  <button type="button" onClick={() => onEditGenericRun(run)}>Modifica e rilancia</button>
                ) : null}
              </div>
              <SpaceCanvas
                paneId={paneId}
                geometryUrl={geometryUrl}
                geometryState={geometryState}
                lens={lens}
                field={null}
                genericField={read.shown?.field ?? null}
                density={read.shown?.density ?? null}
                genericScope={`${run.solver_mode} · ${run.run_id.slice(0, 8)}`}
                genericFieldName={sharedFieldName}
                onGenericFieldNameChange={setSharedFieldName}
                genericScaleRange={sharedScale}
                cameraSync={cameraSync}
                onCameraChange={notifyCamera(paneId)}
                motion={motion}
                station={station}
                onStation={setStation}
              />
              <div className="fluid-compare-pane__warnings">
                {paneStale ? <p role="alert" className="design-project__error space3d-part__message">Obsoleta: {formatStaleReasons(paneStaleReasons)}.</p> : null}
                {paneNotConv ? <p role="status" className="space3d-part__message">Non a convergenza{run.user_stopped_kept ? " (fermata tenendo l'ultimo stato)" : ""}.</p> : null}
                {read.state === "loading" ? <p role="status">Apro il campo 3D…</p>
                  : read.state === "too_large" ? <p role="status">{read.reason ?? "Campo 3D troppo grande"}</p>
                  : read.state === "unavailable" ? <p role="status">{read.reason ?? "Campo 3D non disponibile"}</p>
                  : read.state === "failed" ? <p role="status">Campo 3D non leggibile</p>
                  : null}
                <p className="fluid-journey__meta">
                  {run.started_from_run_id ? `Avviata da ${run.started_from_run_id.slice(0, 8)} · ` : ""}
                  {typeof (read.raw?.rho_ref_kg_m3 ?? run.settings?.values?.rho_ref) === "number"
                    ? `ρ_ref = ${read.raw?.rho_ref_kg_m3 ?? run.settings?.values?.rho_ref} kg/m³`
                    : "ρ_ref non impostata"}
                  {onOpenGenericRun ? <> · <button type="button" onClick={() => onOpenGenericRun(run.run_id)}>Impostazioni e registri</button></> : null}
                </p>
                {(() => {
                  const cov = read.raw?.coverage ?? run.coverage;
                  const unmod = (cov?.unmodelled ?? []).map((u) => u.title ?? u.label ?? u.id);
                  return unmod.length ? (
                    <p className="fluid-journey__meta">Fisica non modellata: {unmod.join(", ")}</p>
                  ) : null;
                })()}
                <details>
                  <summary>Impostazioni e fonti ({Object.keys(run.settings?.values ?? {}).length})</summary>
                  <dl className="design-project__fields">
                    {Object.entries(run.settings?.values ?? {}).map(([k, v]) => (
                      <div key={k}><dt>{k}</dt><dd>{Array.isArray(v) ? v.join(", ") : String(v)} ({run.settings?.sources?.[k] ?? "default"})</dd></div>
                    ))}
                  </dl>
                </details>
              </div>
            </div>
          );
        })}
      </div>
    ) : (
      <SpaceCanvas geometryUrl={geometryUrl} geometryState={geometryState} lens={lens}
        field={useGeneric ? null : (first.shown?.field ?? null)}
        genericField={useGeneric ? (genericFirst.shown?.field ?? null) : null}
        density={useGeneric ? (genericFirst.shown?.density ?? null) : (first.shown?.density ?? null)}
        scope={finished[0] ? coverageLabel(finished[0]) : null}
        genericScope={useGeneric ? genericScopeText : null}
        motion={motion} station={station} onStation={setStation} />
    )}
    {(!sideBySide && fluid && useGeneric && genericStale) || (!sideBySide && message) ? (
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
          <div className="fluid-compare-toolbar">
            <label htmlFor="generic-results-run">Prova 3D</label>{" "}
            <select
              id="generic-results-run"
              value={activeGenericRun?.run_id ?? ""}
              onChange={(event) => choosePrimary(event.target.value)}
            >
              {orderedGeneric.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.solver_mode} · {r.state} · {r.run_id.slice(0, 8)}
                </option>
              ))}
            </select>
            {finishedGeneric.length > 1 ? (
              <>
                <label htmlFor="generic-results-compare">Confronta con</label>
                <select
                  id="generic-results-compare"
                  value={compareGenericRun?.run_id ?? ""}
                  onChange={(event) => chooseSecondary(event.target.value)}
                >
                  <option value="">Nessuna</option>
                  {finishedGeneric
                    .filter((r) => r.run_id !== activeGenericRun?.run_id)
                    .map((r) => (
                      <option key={r.run_id} value={r.run_id}>
                        {r.solver_mode} · {r.run_id.slice(0, 8)}
                      </option>
                    ))}
                </select>
              </>
            ) : null}
          </div>
        ) : null}
        {activeFieldStatus && comparison ? (
          <div className="fluid-compare-scale" aria-label="Scala comune e compatibilità">
            {activeFieldStatus.compatible ? (
              <>
                <strong>Scala comune ({activeFieldStatus.label}):</strong>
                <span>{number(activeFieldStatus.min)}</span>
                <i className="fluid-compare-scale__bar" style={{ background: flowGradient }} />
                <span>{number(activeFieldStatus.max)} {activeFieldStatus.unit}</span>
                {activeFieldStatus.note ? <small>({activeFieldStatus.note})</small> : null}
              </>
            ) : (
              <span role="status">
                <strong>Campo non confrontabile su scala comune ({activeFieldStatus.label}):</strong> {activeFieldStatus.reason}
                {activeFieldStatus.rangeA || activeFieldStatus.rangeB ? (
                  <>
                    {" "}Valori separati:{" "}
                    {activeFieldStatus.rangeA
                      ? `Prova A ${number(activeFieldStatus.rangeA.min)}–${number(activeFieldStatus.rangeA.max)} ${activeFieldStatus.rangeA.unit}`
                      : "Prova A n/d"}
                    {" · "}
                    {activeFieldStatus.rangeB
                      ? `Prova B ${number(activeFieldStatus.rangeB.min)}–${number(activeFieldStatus.rangeB.max)} ${activeFieldStatus.rangeB.unit}`
                      : "Prova B n/d"}
                  </>
                ) : null}
              </span>
            )}
          </div>
        ) : null}
        {comparison ? (
          <>
            <ul className="fluid-compare-compat" aria-label="Compatibilità tra le due prove">
              {comparison.items.map((item) => (
                <li key={item.id} data-status={item.status}>
                  <strong>{item.label}:</strong> {item.detail}
                </li>
              ))}
            </ul>
            {comparison.compatibleObservables.length ? (
              <div className="fluid-compare-table-wrap">
                <table className="design-project__table" aria-label="Confronto osservabili scalari">
                  <thead><tr><th>Grandezza</th><th>Prova A</th><th>Prova B</th><th>Unità</th></tr></thead>
                  <tbody>
                    {comparison.compatibleObservables.map((row) => (
                      <tr key={row.key}><td>{row.label}</td><td>{row.valueA}</td><td>{row.valueB}</td><td>{row.unit}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
            {comparison.incompatibleObservables.length ? (
              <details className="space3d-dock__note" aria-label="Osservabili non confrontabili" open>
                <summary>Osservabili separati / non confrontabili ({comparison.incompatibleObservables.length})</summary>
                <div className="fluid-compare-table-wrap">
                  <table className="design-project__table" aria-label="Tabella osservabili separati">
                    <thead><tr><th>Grandezza</th><th>Prova A</th><th>Prova B</th><th>Motivo</th></tr></thead>
                    <tbody>
                      {comparison.incompatibleObservables.map((row) => (
                        <tr key={row.key}>
                          <td><strong>{row.label}</strong></td>
                          <td>{row.valueA !== null ? `${row.valueA}${row.unitA ? ` ${row.unitA}` : ""}` : "–"}</td>
                          <td>{row.valueB !== null ? `${row.valueB}${row.unitB ? ` ${row.unitB}` : ""}` : "–"}</td>
                          <td>{row.reason}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            ) : null}
          </>
        ) : activeGenericRun ? (
          <p className="space3d-dock__note">
            Prova {activeGenericRun.run_id.slice(0, 8)} · {activeGenericRun.solver_mode}
            {activeGenericRun.final_time ? ` · t = ${activeGenericRun.final_time}` : ""}
            {` · mesh ${activeGenericRun.mesh_run_id.slice(0, 8)}`}
            {genericFirst.raw?.postprocess_setup_digest ? ` · post-process ${shortDigest(genericFirst.raw.postprocess_setup_digest)}` : ""}
            {typeof (genericFirst.raw?.rho_ref_kg_m3 ?? activeGenericRun.settings?.values?.rho_ref) === "number"
              ? ` · ρ_ref = ${genericFirst.raw?.rho_ref_kg_m3 ?? activeGenericRun.settings?.values?.rho_ref} kg/m³`
              : ""}
            {genericFirst.raw?.source_files?.length ? ` · file: ${genericFirst.raw.source_files.join(", ")}` : ""}
            {onEditGenericRun ? <> · <button type="button" onClick={() => onEditGenericRun(activeGenericRun)}>Modifica e rilancia</button></> : null}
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
