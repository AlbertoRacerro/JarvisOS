import { useCallback, useEffect, useMemo, useState } from "react";
import NumericInput from "../ui/NumericInput";
import type { DraftObject } from "../../api/processDraft";
import { KPI_COLUMNS } from "../studio/procedureLogic";
import {
  analyseResiduals, discriminateHypotheses, exportRunRows, failureText, getDynamicLimitChecks, getDynamicManifest, getDynamicSeries, getDynamicShearExposure, getLimitingFactors, listDynamicRuns,
  type DynamicLimitChecksResult, type LimitingFactorResult, type ShearExposureDynamicResult,
} from "./dynamicApi";
import QuantityLimitsPanel from "../process/QuantityLimitsPanel";
import ShearExposureResultsPanel from "../process/ShearExposureResultsPanel";
import {
  buildCsv, channelLabel, chips, defaultChannels, dynamicEventJumps, dynamicWarningJump, ExportRefused, fmtKpi, fmtNum, groupChannelsByUnit, isTerminal, kpis, parseMeasuredRows, parseNoiseRows, provenanceRows, rangeContainingTime, SNAPSHOT_CAVEAT, staleness,
  type DiscriminateResult, type DynRun, type LinkInfo, type Manifest, type ResidualResult, type SeriesData, type WarningJump,
} from "./dynamicLogic";
import { Refusal, SimulationNotice } from "./SimulationNotice";
import { SyncCharts } from "./SyncCharts";

// Spec 173 decisions 9-13 and 15: the single results view. The Dynamic panel and the 191 test bench both render a run through it.
type Problem = { code: string | null; message: string } | null;
type Range = [number, number];
const clockLabel = (hours: number) => {
  const minutes = Math.round(hours * 60) % 1440;
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
};

export type RunResultsViewProps = {
  workspaceId: string; draftId: string; run: DynRun; headSeq: number; link?: LinkInfo | null; onRerun?: () => void;
  onLoaded?: (jobId: string, manifest: Manifest | null, overview: SeriesData | null) => void;
  objects?: readonly DraftObject[]; sharedTimeCursor?: { runId: string; timeS: number } | null;
  onTimeCursorChange?: (runId: string, timeS: number) => void;
  onWarningJump?: (target: WarningJump, key: string, runId: string) => void; selectedWarningKey?: string | null; selectedWarningRunId?: string | null;
};

// Spec 396: measured values pasted for one channel; the backend computes residuals against the run and names the input they follow.
function ResidualSection({ workspaceId, draftId, jobId, units }: { workspaceId: string; draftId: string; jobId: string; units: Record<string, string> }) {
  const channels = Object.keys(units).filter((name) => name !== "t_s").sort();
  const [channel, setChannel] = useState("");
  const [text, setText] = useState("");
  const [offset, setOffset] = useState("0");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ResidualResult | null>(null);
  const [problem, setProblem] = useState<Problem>(null);
  const chosen = channel || defaultChannels(units)[0] || channels[0] || "";
  const analyse = async () => {
    const parsed = parseMeasuredRows(text);
    const hours = Number(offset);
    setResult(null);
    if (parsed.error) { setProblem({ code: "invalid_rows", message: parsed.error }); return; }
    if (!Number.isFinite(hours) || hours < -14 || hours > 14) { setProblem({ code: "invalid_offset", message: "The UTC offset must be a number of hours between -14 and 14." }); return; }
    setBusy(true); setProblem(null);
    try { setResult(await analyseResiduals(workspaceId, draftId, jobId, { channel: chosen, measured: parsed.rows, utc_offset_hours: hours })); }
    catch (cause) { setProblem(failureText(cause)); }
    finally { setBusy(false); }
  };
  return <details className="dyn-residuals" data-residuals><summary>Residui rispetto alle misure</summary>
    <p className="dyn-hint">Paste measured rows as t_s, value (comma, semicolon or tab; a header line is optional). Values must be in the channel's unit{units[chosen] ? ` (${units[chosen]})` : ""}. Nothing is stored.</p>
    <label>Channel <select value={chosen} onChange={(event) => setChannel(event.target.value)} aria-label="Residual channel">{channels.map((name) => <option key={name} value={name}>{channelLabel(name, units[name])}</option>)}</select></label>
    <label>Measured rows <textarea value={text} rows={6} onChange={(event) => setText(event.target.value)} aria-label="Measured rows" placeholder={"t_s,value\n3600,0.52"} /></label>
    <label>UTC offset [h] <NumericInput min={-14} max={14} value={offset} onValueChange={setOffset} aria-label="UTC offset hours" /></label>
    <button type="button" onClick={() => void analyse()} disabled={busy || !chosen || !text.trim()}>Analizza</button>
    {problem ? <Refusal code={problem.code} message={problem.message} /> : null}
    {result ? <div data-residual-result>
      <p role="status" data-residual-message><strong>{result.message}</strong></p>
      <p data-residual-summary>{result.summary.n_used} points used ({result.summary.n_dropped_outside} outside the run, {result.summary.n_dropped_nonfinite} not finite) · bias {fmtNum(result.summary.bias)} · RMSE {fmtNum(result.summary.rmse)} · MAE {fmtNum(result.summary.mae)} · relative bias {result.summary.relative_bias === null ? "n/a" : fmtNum(result.summary.relative_bias)} · lag-1 autocorrelation {result.summary.lag1_autocorrelation === null ? "n/a" : fmtNum(result.summary.lag1_autocorrelation)}{result.unit ? ` · unit ${result.unit}` : ""}</p>
      <div className="dyn-table-scroll"><table aria-label="Residuals by driver"><thead><tr><th scope="col">Driver</th><th scope="col">Spearman ρ</th><th scope="col">Mean residual by bin (driver range)</th><th scope="col">Flagged</th></tr></thead>
        <tbody>{result.drivers.map((row) => <tr key={row.driver} data-driver={row.driver} data-flagged={row.flagged}><td>{row.driver}</td><td>{row.spearman_rho === null ? "n/a" : fmtNum(row.spearman_rho)}</td>
          <td>{row.bins.map((bin) => `${bin.label}: ${bin.mean_residual === null ? "n/a" : fmtNum(bin.mean_residual)}${bin.driver_min === null ? "" : ` (${fmtNum(bin.driver_min)} to ${fmtNum(bin.driver_max)})`}`).join(" · ")}</td>
          <td>{row.flagged ? `yes · ${row.hint ?? ""}` : "no"}</td></tr>)}</tbody></table></div>
      <p className="dyn-hint">A screening aid on the sampled rows: it says where to check, not that the model is wrong.</p></div> : null}
  </details>;
}

function DiscriminatingSection({ workspaceId, draftId, run, units }: { workspaceId: string; draftId: string; run: DynRun; units: Record<string, string> }) {
  const [available, setAvailable] = useState<DynRun[] | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [defaultPercent, setDefaultPercent] = useState("5");
  const [noiseText, setNoiseText] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<DiscriminateResult | null>(null);
  const [problem, setProblem] = useState<Problem>(null);
  const others = (available ?? []).filter((item) => item.status === "succeeded" && item.job_id !== run.job_id);
  useEffect(() => {
    let alive = true;
    void listDynamicRuns(workspaceId, draftId, 100).then((rows) => { if (alive) setAvailable(rows); })
      .catch((cause) => { if (alive) setProblem(failureText(cause)); });
    return () => { alive = false; };
  }, [workspaceId, draftId]);
  const compare = async () => {
    const percent = Number(defaultPercent);
    const parsedNoise = parseNoiseRows(noiseText);
    setResult(null);
    if (!defaultPercent.trim() || !Number.isFinite(percent) || percent < 0 || percent > 100) {
      setProblem({ code: "invalid_default_noise", message: "Default relative noise must be a percentage between 0 and 100." }); return;
    }
    if (parsedNoise.error) { setProblem({ code: "invalid_noise_rows", message: parsedNoise.error }); return; }
    setBusy(true); setProblem(null);
    try {
      const hypotheses = [run, ...others.filter((item) => selected.includes(item.job_id))];
      setResult(await discriminateHypotheses(workspaceId, draftId, {
        runs: hypotheses.map((item) => ({ job_id: item.job_id, label: labels[item.job_id]?.trim() || undefined })),
        noise: parsedNoise.noise, default_rel: percent / 100, utc_offset_hours: 0,
      }));
    } catch (cause) { setProblem(failureText(cause)); }
    finally { setBusy(false); }
  };
  return <details className="dyn-discriminating" data-discriminating><summary>Esperimento discriminante</summary>
    <p className="dyn-hint">Choose succeeded runs of this draft. The default relative noise is a percentage; channel noise uses absolute values in the channel unit and relative fractions from 0 to 1.</p>
    <label>Label for this run (optional) <input value={labels[run.job_id] ?? ""} onChange={(event) => setLabels({ ...labels, [run.job_id]: event.target.value })} /></label>
    {available === null ? <p role="status">Loading succeeded runs…</p> : others.length ? <fieldset>
      <legend>Other succeeded runs</legend>
      {others.map((item) => <div key={item.job_id}>
        <label><input type="checkbox" checked={selected.includes(item.job_id)} aria-label={`Compare run ${item.job_id.slice(0, 8)}`}
          onChange={(event) => setSelected(event.target.checked ? [...selected, item.job_id] : selected.filter((id) => id !== item.job_id))} />
          {item.scenario_id} · {item.job_id.slice(0, 8)}</label>{" "}
        <label>Label (optional) <input value={labels[item.job_id] ?? ""} onChange={(event) => setLabels({ ...labels, [item.job_id]: event.target.value })} /></label>
      </div>)}
    </fieldset> : <p className="dyn-hint">No other succeeded runs are available in this draft.</p>}
    <label>Default relative noise [%] <NumericInput min={0} max={100} value={defaultPercent} onValueChange={setDefaultPercent} aria-label="Default relative noise percent" /></label>
    <label>Channel noise (channel,abs[,rel]) <textarea value={noiseText} rows={4} onChange={(event) => setNoiseText(event.target.value)} aria-label="Channel noise" placeholder={"PBR_X,0.02,0.05"} /></label>
    <button type="button" onClick={() => void compare()} disabled={busy || selected.length === 0 || available === null}>Trova la misura</button>
    {problem ? <Refusal code={problem.code} message={problem.message} /> : null}
    {result ? <div data-discriminating-result>
      <p role="status" data-discriminating-message><strong>{result.ranking.message}</strong></p>
      <p data-discriminating-verdict>Verdict: {result.ranking.verdict} · repeats needed: {result.ranking.repeats_needed ?? "not required"}.</p>
      <div className="dyn-table-scroll"><table aria-label="Measurement candidates"><thead><tr><th scope="col">Channel</th><th scope="col">Time [elapsed / clock UTC]</th>
        {result.runs.map((item) => <th scope="col" key={item.job_id}>{item.label}</th>)}<th scope="col">σ</th><th scope="col">Score</th></tr></thead>
        <tbody>{result.ranking.candidates.map((candidate) => <tr key={candidate.channel} data-candidate={candidate.channel}>
          <td>{channelLabel(candidate.channel, result.units[candidate.channel] ?? units[candidate.channel])}</td><td>{fmtNum(candidate.elapsed_h)} h · {clockLabel(candidate.clock_h)}</td>
          {result.runs.map((item) => <td key={item.job_id}>{fmtNum(candidate.values.find((value) => value.job_id === item.job_id)?.value ?? null)}</td>)}
          <td>{fmtNum(candidate.sigma)}</td><td>{fmtNum(candidate.score)}</td></tr>)}</tbody></table></div>
      <div className="dyn-table-scroll"><table aria-label="Pair separation"><thead><tr><th scope="col">Hypotheses</th><th scope="col">Best channel</th><th scope="col">Time [s]</th><th scope="col">Separation [σ]</th><th scope="col">Separable</th></tr></thead>
        <tbody>{result.ranking.pairs.map((pair) => <tr key={`${pair.run_a}:${pair.run_b}`}><td>{pair.run_a} · {pair.run_b}</td><td>{pair.channel ?? "n/a"}</td>
          <td>{pair.t_s === null ? "n/a" : fmtNum(pair.t_s)}</td><td>{fmtNum(pair.separation)}</td><td>{pair.separable ? "yes" : "no"}</td></tr>)}</tbody></table></div>
    </div> : null}
  </details>;
}

const FACTOR_LABEL_IT: Record<string, string> = {
  light: "Luce",
  temperature: "Temperatura",
  nitrogen: "Azoto",
  co2: "CO2",
  none: "Nessuno",
  dark: "Buio",
  o2_inhibition: "Inibizione O2",
};

const SHARE_ROWS: readonly { key: "light" | "temperature" | "nitrogen" | "co2" | "none"; label: string }[] = [
  { key: "light", label: "Luce" },
  { key: "temperature", label: "Temperatura" },
  { key: "nitrogen", label: "Azoto" },
  { key: "co2", label: "CO2" },
  { key: "none", label: "Nessuno" },
];

const FACTOR_ROWS: readonly { key: "light" | "temperature" | "nitrogen" | "co2" | "o2_inhibition"; label: string }[] = [
  { key: "light", label: "Luce" },
  { key: "temperature", label: "Temperatura" },
  { key: "nitrogen", label: "Azoto" },
  { key: "co2", label: "CO2" },
  { key: "o2_inhibition", label: "Inibizione O2" },
];

// Spec 401: deterministic read-only limiting-factor map over the dynamic solver's exact growth terms; fetched only on click.
function LimitingFactorsSection({ workspaceId, draftId, jobId, objects, selectedWarningKey, onWarningJump }: {
  workspaceId: string; draftId: string; jobId: string; objects: readonly DraftObject[]; selectedWarningKey: string | null;
  onWarningJump?: (target: WarningJump, key: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<LimitingFactorResult | null>(null);
  const [problem, setProblem] = useState<Problem>(null);

  const compute = async () => {
    setBusy(true); setProblem(null);
    try {
      setResult(await getLimitingFactors(workspaceId, draftId, jobId));
    } catch (cause) {
      setProblem(failureText(cause));
    } finally {
      setBusy(false);
    }
  };

  return <details className="dyn-limiting" data-limiting-factors><summary>Fattori limitanti della crescita</summary>
    <p className="dyn-hint">Analisi deterministica in sola lettura sui termini di crescita del solver dinamico. Nessun dato viene salvato.</p>
    <button type="button" onClick={() => void compute()} disabled={busy}>{busy ? "Calcolo…" : "Calcola mappa"}</button>
    {problem ? <Refusal code={problem.code} message={problem.message} /> : null}
    {result ? <div data-limiting-result>
      <p role="status" data-limiting-headline><strong>{result.headline}</strong></p>
      {result.units.map((unit) => {
        const warningKey = `limiting-${unit.tag}`;
        const warningTarget = dynamicWarningJump({ unit: unit.tag }, objects);
        const warningText = `Attenzione sovrasaturazione O2: picco ${fmtNum(unit.o2_diagnostic.max_o2)} kg/m³ (${fmtNum(unit.o2_diagnostic.max_saturation_ratio)}× saturazione); inibizione da O2 non modellata nella cinetica T1.`;
        return <div key={unit.tag} data-limiting-unit={unit.tag}>
          <p>
            <strong>{unit.tag}</strong> · fattore dominante diurno:{" "}
            <span className="dyn-chip" data-dominant-factor={unit.dominant_daytime_factor}>
              {FACTOR_LABEL_IT[unit.dominant_daytime_factor] ?? unit.dominant_daytime_factor}
            </span>{" "}
            · luce {fmtNum(unit.daytime_hours)} h · buio {fmtNum(unit.dark_hours)} h · μ/μ_max medio {fmtNum(unit.mean_daytime_mu_fraction)}
          </p>
          <p data-limiting-shares>
            Quote diurne: {SHARE_ROWS.map((item) => `${item.label} ${fmtNum((unit.daytime_shares[item.key] ?? 0) * 100)} %`).join(" · ")}
          </p>
          {unit.o2_diagnostic.supersaturated ? <p className="dyn-warning" role="status" data-o2-supersaturated>
            {onWarningJump && warningTarget.equipmentId !== null ? <button type="button" className="dyn-warning-jump" aria-label={`Go to warning for ${unit.tag}: ${warningText}`}
              aria-pressed={selectedWarningKey === warningKey} onClick={() => onWarningJump(warningTarget, warningKey)}>{warningText}</button> : warningText}
          </p> : null}
          <div className="dyn-table-scroll"><table aria-label={`Fattori limitanti ${unit.tag}`}>
            <thead><tr><th scope="col">Fattore</th><th scope="col">Stato</th><th scope="col">Media diurna</th><th scope="col">Min diurno</th><th scope="col">Max diurno</th><th scope="col">Min a [h]</th></tr></thead>
            <tbody>{FACTOR_ROWS.map((row) => {
              const stat = unit.factors[row.key];
              const modeled = stat && stat.status === "active";
              return <tr key={row.key} data-factor={row.key} data-factor-status={stat?.status ?? "not_modeled"}>
                <td>{row.label}</td>
                <td>{modeled ? "attivo" : "non modellato"}</td>
                <td>{modeled ? fmtNum(stat.daytime_mean) : "non modellato"}</td>
                <td>{modeled ? fmtNum(stat.daytime_min) : "non modellato"}</td>
                <td>{modeled ? fmtNum(stat.daytime_max) : "non modellato"}</td>
                <td>{modeled ? fmtNum(stat.min_at_h) : "non modellato"}</td>
              </tr>;
            })}</tbody>
          </table></div>
        </div>;
      })}
      {result.skipped_units.length ? <p className="dyn-hint" data-limiting-skipped>
        Unità escluse (buie): {result.skipped_units.map((u) => `${u.tag} (${u.unit_type})`).join(", ")}.
      </p> : null}
    </div> : null}
  </details>;
}

export default function RunResultsView({ workspaceId, draftId, run, headSeq, link, onRerun, onLoaded, objects = [], sharedTimeCursor = null, onTimeCursorChange, onWarningJump, selectedWarningKey, selectedWarningRunId }: RunResultsViewProps) {
  const [manifest, setManifest] = useState<Manifest | null>(null);
  const [limitChecks, setLimitChecks] = useState<DynamicLimitChecksResult | null>(null);
  const [limitChecksError, setLimitChecksError] = useState<string | null>(null);
  const [shearExposure, setShearExposure] = useState<ShearExposureDynamicResult | null>(null);
  const [shearExposureError, setShearExposureError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [overview, setOverview] = useState<SeriesData | null>(null);
  const [view, setView] = useState<SeriesData | null>(null);
  const [range, setRange] = useState<Range | null>(null);
  const [problem, setProblem] = useState<Problem>(null);
  const [exporting, setExporting] = useState<string | null>(null);
  const terminal = isTerminal(run.status);
  const state = staleness(run, headSeq);
  const units = useMemo(() => manifest?.channels ?? {}, [manifest]);
  const names = useMemo(() => picked ?? defaultChannels(units), [picked, units]);
  const unitTags = useMemo(() => (manifest?.units ?? []).map((unit) => unit.tag), [manifest]);
  const wanted = useMemo(() => {
    const extra = [...unitTags.map((tag) => `${tag}_X`), "harvest_X_kg"].filter((name) => name in units);
    return [...new Set([...names, ...extra])];
  }, [names, unitTags, units]);

  useEffect(() => {
    let alive = true; setManifest(null); setLimitChecks(null); setLimitChecksError(null); setShearExposure(null); setShearExposureError(null); setPicked(null); setOverview(null); setView(null); setRange(null); setProblem(null);
    if (!terminal) return;
    void getDynamicManifest(workspaceId, draftId, run.job_id).then((next) => { if (alive) setManifest(next); }).catch((cause) => {
      // A failed or cancelled run may keep only partial series; the manifest can be absent. Say so instead of hiding it.
      if (alive) setProblem(run.status === "succeeded" ? failureText(cause) : null);
    });
    if (run.status === "succeeded") {
      void getDynamicLimitChecks(workspaceId, draftId, run.job_id).then((next) => { if (alive) setLimitChecks(next); }).catch((cause) => { if (alive) setLimitChecksError(failureText(cause).message); });
      void getDynamicShearExposure(workspaceId, draftId, run.job_id).then((next) => { if (alive) setShearExposure(next); }).catch((cause) => { if (alive) setShearExposureError(failureText(cause).message); });
    }
    return () => { alive = false; };
  }, [workspaceId, draftId, run.job_id, run.status, terminal]);

  useEffect(() => {
    if (!terminal || !wanted.length) return;
    let alive = true;
    void getDynamicSeries(workspaceId, draftId, run.job_id, { channels: wanted, max_points: 5000 }).then((next) => { if (alive) setOverview(next); }).catch((cause) => { if (alive) setProblem(failureText(cause)); });
    return () => { alive = false; };
  }, [workspaceId, draftId, run.job_id, terminal, wanted]);

  useEffect(() => { if (overview) onLoaded?.(run.job_id, manifest, overview); }, [overview, manifest, run.job_id, onLoaded]);

  useEffect(() => {
    if (!overview) { setView(null); return; }
    if (!range) { setView(overview); return; }
    let alive = true;
    const timer = window.setTimeout(() => {
      void getDynamicSeries(workspaceId, draftId, run.job_id, { channels: names, start_s: range[0], end_s: range[1], max_points: 5000 })
        .then((next) => { if (alive) setView(next); }).catch((cause) => { if (alive) setProblem(failureText(cause)); });
    }, 250);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [overview, range, workspaceId, draftId, run.job_id, names]);

  const bounds = useMemo<Range>(() => { const t = overview?.channels.t_s ?? [0, 1]; return [t[0] ?? 0, t[t.length - 1] ?? 1]; }, [overview]);
  const jumpTo = (target: WarningJump, key: string) => {
    if (target.timeS !== null) {
      const timeS = target.timeS;
      setRange((current) => overview ? rangeContainingTime(current, bounds, timeS) : current);
      onTimeCursorChange?.(run.job_id, timeS);
    }
    onWarningJump?.(target, key, run.job_id);
  };
  const exportCsv = useCallback(async () => {
    setExporting("Reading every row of the run…"); setProblem(null);
    try {
      const channels = Object.keys(units).filter((name) => name !== "t_s");
      const { columns, rows } = await exportRunRows(workspaceId, draftId, run.job_id, channels);
      const text = buildCsv({ jobId: run.job_id, snapshotDigest: manifest?.snapshot_digest ?? run.snapshot_digest ?? "n/a", fidelity: manifest?.fidelity ?? "T1", scenarioId: run.scenario_id, channels, units, columns });
      const url = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
      const anchor = document.createElement("a");
      anchor.href = url; anchor.download = `dynamic-${run.scenario_id}-${run.job_id.slice(0, 8)}.csv`; anchor.click();
      URL.revokeObjectURL(url);
      setExporting(`Exported ${rows} rows by ${channels.length + 1} columns to ${anchor.download}.`);
    } catch (cause) {
      setExporting(null);
      setProblem(cause instanceof ExportRefused ? { code: "export_refused", message: cause.message } : failureText(cause));
    }
  }, [workspaceId, draftId, run, manifest, units]);

  const chipRows = chips(manifest, run);
  const cards = kpis(manifest, overview);
  const actionEvents = (manifest?.event_log ?? []).filter((entry) => entry.type === "actions");
  const aggregateBalances = manifest?.balances?.aggregate ?? {};
  const failedAggregateKeys = Object.entries(aggregateBalances)
    .filter(([, row]) => row.residual_rel > 1e-3 && row.residual_abs_kg > 1e-9)
    .map(([key]) => key);
  const hasOpenActionEvent = actionEvents.some(
    (entry) => (entry.balance as { closed?: boolean } | undefined)?.closed === false,
  );
  const dynamicBalanceFlagged = failedAggregateKeys.length > 0 || hasOpenActionEvent;
  const partial = run.status !== "succeeded" && terminal;
  const groups = groupChannelsByUnit(units);
  const campaign = manifest?.campaign?.loops ?? {};

  return <section className="dyn-results" data-job={run.job_id} data-run-status={run.status} data-staleness={state.state} aria-label={`Results of run ${run.job_id.slice(0, 8)}`}>
    <h4>Run {run.job_id.slice(0, 8)} · scenario {run.scenario_id} · {run.status}</h4>
    <SimulationNotice />
    <p className={`dyn-stale dyn-stale--${state.state}`} role="status" data-staleness-label={state.state}><strong>{state.label}.</strong> {state.detail}{" "}
      {state.state === "stale" && onRerun ? <button type="button" onClick={onRerun}>Re-run this scenario</button> : null}</p>
    <p className="dyn-hint">{SNAPSHOT_CAVEAT}</p>
    {link ? <p className="studio-link-provenance dyn-link">Procedure {link.version_label} · schedule {link.schedule_id} · {link.state === "modified" ? "modified, no longer the pinned procedure" : link.state}</p> : null}
    {run.error ? <Refusal code={run.error.code} message={run.error.message ?? "The run failed."} /> : null}
    {partial ? <p className="dyn-warning" role="status">Partial data: this run {run.status === "failed" ? "failed" : run.status}; any series below is what was computed before it stopped and is not a complete result.</p> : null}
    {problem ? <Refusal code={problem.code} message={problem.message} /> : null}
    {!terminal ? <p role="status">The run is {run.status}{typeof run.progress === "number" ? ` (${Math.round(run.progress * 100)} %)` : ""}. Results appear when it settles.</p> : null}

    <ul className="dyn-chips" aria-label="Run checks">{chipRows.map((chip) => <li key={chip.id} className={`dyn-chip dyn-chip--${chip.tone}`} data-chip={chip.id}><strong>{chip.label}:</strong> {chip.text}</li>)}</ul>
    {dynamicBalanceFlagged ? (
      <div role="alert" className="dyn-warning" data-testid="dynamic-balance-closure-banner">
        <strong>Bilancio non chiuso — verificare prima di usare i risultati.</strong>{" "}
        {failedAggregateKeys.length ? `Residui oltre tolleranza su: ${failedAggregateKeys.join(", ")}.` : ""}
        {hasOpenActionEvent ? " Almeno un evento di azione presenta bilancio aperto." : ""}
      </div>
    ) : null}
    <h5>Key figures</h5>
    <ul className="dyn-kpis" aria-label="Key figures">{cards.map((card) => <li key={card.id} data-kpi={card.id} className={card.value === null ? "is-missing" : ""}><span>{card.label}</span><strong>{fmtKpi(card)}</strong></li>)}</ul>
    {overview && overview.stride > 1 ? <p className="dyn-hint">Mean biomass is computed from the {overview.returned_points} sampled points of {overview.total_points}.</p> : null}
    {limitChecks && limitChecks.checks.length > 0 ? (
      <QuantityLimitsPanel checks={limitChecks.checks} title="Limiti di tolleranza e processo" testId="dynamic-limit-checks"
        warningTargetFor={(check) => dynamicWarningJump(check, objects)} onWarningJump={onWarningJump ? jumpTo : undefined}
        selectedWarningKey={selectedWarningRunId === run.job_id ? selectedWarningKey : null} />
    ) : null}
    {limitChecksError && <p role="alert" data-testid="dynamic-limit-checks-error">Limit checks unavailable: {limitChecksError}</p>}
    {shearExposure && Object.keys(shearExposure.units).length > 0 ? (
      <ShearExposureResultsPanel
        units={shearExposure.units}
        combinedSurvival={shearExposure.summary.combined_culture_surviving_fraction}
        exposureHours={shearExposure.exposure_hours}
        title="Esposizione meccanica dinamica"
        testId="dynamic-shear-exposure"
      />
    ) : null}
    {shearExposureError && <p role="alert" data-testid="dynamic-shear-exposure-error">Shear exposure unavailable: {shearExposureError}</p>}
    <details className="dyn-provenance"><summary>Provenance and model-card qualification</summary>
      <dl>{provenanceRows(manifest, run).map((row) => <div key={row.label}><dt>{row.label}</dt><dd>{row.value}</dd></div>)}</dl>
      <p className="dyn-hint">Profile and model-card digests are shown as the run used them. Whether they changed since is not claimed here.</p></details>

    {terminal && Object.keys(units).length ? <>
      <h5>Time series</h5>
      <fieldset className="dyn-channels"><legend>Series channels, grouped by unit</legend>
        {groups.map((group) => <div key={group.unit} role="group" aria-label={`Channels in ${group.unit}`}><strong>{group.unit}</strong>
          {group.names.map((name) => <label key={name}><input type="checkbox" aria-label={`Channel ${name}`} checked={names.includes(name)}
            onChange={(event) => setPicked(event.target.checked ? [...names, name] : names.filter((item) => item !== name))} />{channelLabel(name, group.unit)}</label>)}</div>)}</fieldset>
      {view ? <>
        <p className="dyn-hint" data-series-note={view.stride > 1 ? "strided" : "full"}>{view.stride > 1
          ? `Strided view: every ${view.stride}th of ${view.total_points} points in this range is drawn. Narrow the range to read every point.`
          : `All ${view.total_points} points in this range are drawn${range ? "" : ` (${view.returned_points} returned)`}.`}</p>
        <SyncCharts series={view} units={units} names={names} range={range} onRange={setRange} bounds={bounds}
          cursorTimeS={sharedTimeCursor?.runId === run.job_id ? sharedTimeCursor.timeS : null}
          onCursorTimeS={(timeS) => onTimeCursorChange?.(run.job_id, timeS)} />
      </> : <p role="status">Loading series…</p>}
      <div className="dyn-actions"><button type="button" onClick={() => void exportCsv()} disabled={exporting !== null && exporting.startsWith("Reading")}>Export CSV</button>
        {exporting ? <span role="status" data-export-status>{exporting}</span> : null}</div>
      <p className="dyn-hint">The export reads every row in windows of at most 5000 points and carries job id, snapshot digest, fidelity and the Unqualified notice. A strided or truncated export is refused.</p>
      {run.status === "succeeded" ? <>
        <ResidualSection key={run.job_id} workspaceId={workspaceId} draftId={draftId} jobId={run.job_id} units={units} />
        <DiscriminatingSection key={`discriminate-${run.job_id}`} workspaceId={workspaceId} draftId={draftId} run={run} units={units} />
        <LimitingFactorsSection key={`limiting-${run.job_id}`} workspaceId={workspaceId} draftId={draftId} jobId={run.job_id} objects={objects}
          selectedWarningKey={selectedWarningRunId === run.job_id ? selectedWarningKey ?? null : null}
          onWarningJump={onWarningJump ? (target, key) => jumpTo(target, key) : undefined} />
      </> : null}
    </> : null}

    {manifest ? <>
      <h5>Event log ({manifest.event_log?.length ?? 0} events, {actionEvents.length} action events)</h5>
      <div className="dyn-table-scroll"><table aria-label="Event log"><thead><tr><th scope="col">#</th><th scope="col">Time [s]</th><th scope="col">Type</th><th scope="col">What happened</th><th scope="col">Balance</th></tr></thead>
        <tbody>{(manifest.event_log ?? []).map((entry, index) => {
          const jumps = dynamicEventJumps(entry, objects, index);
          const multipleTargets = jumps.length > 1;
          const singleJump = jumps[0];
          const singleActionable = !multipleTargets && singleJump && run.status === "succeeded" && singleJump.timeS !== null && Boolean(onWarningJump);
          const rowSelected = selectedWarningRunId === run.job_id && jumps.some((jump) => selectedWarningKey === jump.key);
          const summaryText = Array.isArray(entry.actions)
            ? (entry.actions as Record<string, unknown>[]).map((record) => record.tank ? `${String(record.type)} (${String(record.tank)})` : String(record.type)).join(", ")
            : String(entry.target ?? entry.observed ?? "");
          return <tr key={index} data-selected={rowSelected}><td>{index + 1}</td><td>{singleActionable ? <button type="button" className="dyn-warning-jump"
            aria-label={singleJump.ariaLabel} aria-pressed={selectedWarningRunId === run.job_id && selectedWarningKey === singleJump.key} onClick={() => jumpTo(singleJump, singleJump.key)}>{fmtNum(entry.time_s)}</button> : fmtNum(entry.time_s)}</td>
          <td>{String(entry.type ?? "")}{entry.conditional ? " (state-triggered)" : ""}</td>
          <td>{multipleTargets && run.status === "succeeded" && onWarningJump
            ? <span className="dyn-actions">{jumps.map((jump) => <button key={jump.key} type="button" className="dyn-warning-jump"
              aria-label={jump.ariaLabel} aria-pressed={selectedWarningRunId === run.job_id && selectedWarningKey === jump.key}
              onClick={() => jumpTo(jump, jump.key)}>{jump.label}</button>)}</span>
            : summaryText}</td>
          <td>{(entry.balance as { closed?: boolean } | undefined)?.closed === false ? "OPEN" : entry.type === "actions" ? "closed" : "n/a"}</td></tr>;
        })}</tbody></table></div>
      <p>Balances: {chipRows.find((chip) => chip.id === "balance")?.text}</p>
      {Object.entries(campaign).map(([loop, data]) => <div key={loop}><h5>Per-cycle KPIs · loop {loop} · {String(data.summary.periodicity ?? "")}</h5>
        <div className="dyn-table-scroll"><table aria-label={`Per-cycle KPIs of loop ${loop}`}><thead><tr>{KPI_COLUMNS.map(([, title]) => <th scope="col" key={title}>{title}</th>)}</tr></thead>
          <tbody>{data.cycles.map((cycle, i) => <tr key={i}>{KPI_COLUMNS.map(([key]) => <td key={key}>{fmtNum(cycle[key])}</td>)}</tr>)}</tbody></table></div>
        <p>Draws {fmtNum(data.summary.draws)} · harvested {fmtNum(data.summary.harvested_biomass_kg)} kg · mean last-{fmtNum(data.summary.last_k)} productivity {fmtNum(data.summary.mean_last_k_net_volumetric_productivity_kg_m3_day)} kg/m3/d</p></div>)}
    </> : null}
  </section>;
}
