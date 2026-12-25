import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listenForJarvisChange } from "../app/workspaceActionSurface";
import {
  getComponentLightHistoryRun,
  getComponentLightHistoryRunEvents,
  getComponentLightHistorySchema,
  getComponentLightHistorySetup,
  listComponentLightHistoryRuns,
  rerunComponentLightHistoryThreshold,
  setComponentLightHistorySetup,
  startComponentLightHistoryRun,
  stopComponentLightHistoryRun,
  undoComponentLightHistorySetup,
  type DesignComponent,
  type GenericCfdCoverage,
  type GenericCfdRun,
  type LightHistoryRun,
  type LightHistorySchema,
  type LightHistorySetup,
  type LightTrackFull,
  type MeshSetup,
  type Sourced,
} from "../api/designProject";
import { Empty } from "../components/design/DesignStatus";
import { readableProse } from "../components/design/designText";
import {
  eligibleFlowRunsForLight,
  formatLightStaleReasons,
  hasLightChatAttribution,
  lightDraftDiffers,
  lightDraftFrom,
  lightDraftFromRun,
  lightDraftProblems,
  lightRunBlocked,
  lightSetupPayload,
  mappedPatchesForLight,
  type LightHistoryDraft,
} from "./cfdLightHistorySetup";
import { formatObservableValue } from "./cfdGenericFlowSetup";
import { flatRows, logNotice, refusalOf, valueText, type Refusal } from "./cfdMeshSetup";
import { applyEvents, canStop, emptyConsole, isActiveState, runStateText, type ConsoleState } from "./cfdRunConsole";
import { shortDigest } from "./studyTemplateForm";

type Props = {
  projectId: string;
  versionId: string;
  component: DesignComponent;
  flowRuns: GenericCfdRun[];
  meshSetup: MeshSetup | null;
  anyRunActive: boolean;
  onChanged?: () => Promise<void> | void;
};

const ACTIVE = new Set(["queued", "running", "stopping"]);
const TABLE_SCROLL = { overflowX: "auto", overflowWrap: "normal" } as const;
const RELOAD_CODES = new Set(["revision_changed", "source_mismatch"]);
const POLL_MS = 1500;

const errorText = (cause: unknown, fallback: string) => refusalOf(cause, fallback).text;

function LightIrradiancePlot({
  track,
  threshold,
}: {
  track: LightTrackFull;
  threshold: number | null;
}) {
  const times = track.times ?? [];
  const gAll = track.g_w_m2 ?? [];
  const n = Math.min(times.length, gAll.length);
  if (n < 2) {
    return (
      <p className="draft-hint">
        {track.g_w_m2 ? "Fewer than 2 timed samples; plot omitted." : "No light G(t) computed for this track."}
      </p>
    );
  }
  const g = gAll.slice(0, n);
  const tMin = times[0];
  const tMax = times[n - 1];
  const dt = Math.max(tMax - tMin, 1e-12);
  let peakG = 0;
  for (let i = 0; i < g.length; i++) {
    if (g[i] > peakG) peakG = g[i];
  }
  const gMax = Math.max(peakG, threshold ?? 0, 1e-6);
  const w = 420;
  const h = 130;
  const pad = 16;
  const xOf = (t: number) => pad + ((t - tMin) / dt) * (w - 2 * pad);
  const yOf = (val: number) => h - pad - (val / gMax) * (h - 2 * pad);
  const pts = times
    .slice(0, n)
    .map((t, idx) => `${xOf(t).toFixed(1)},${yOf(g[idx]).toFixed(1)}`)
    .join(" ");
  const threshY = threshold != null ? yOf(threshold) : null;

  return (
    <figure aria-label="Track irradiance G(t) plot" style={{ margin: "0.5rem 0" }}>
      <svg viewBox={`0 0 ${w} ${h}`} width="100%" style={{ maxWidth: 440, border: "1px solid var(--border, #ccc)" }}>
        {threshY != null ? (
          <line
            x1={pad}
            y1={threshY}
            x2={w - pad}
            y2={threshY}
            stroke="#c0392b"
            strokeDasharray="4 3"
            strokeWidth={1.2}
          />
        ) : null}
        <polyline fill="none" stroke="#1f6feb" strokeWidth={1.8} points={pts} />
      </svg>
      <figcaption className="draft-hint">
        G(t) from t = {formatObservableValue(tMin)} s to {formatObservableValue(tMax)} s (peak{" "}
        {formatObservableValue(peakG)} W/m²
        {threshold != null ? `; dark threshold ${formatObservableValue(threshold)} W/m² dashed` : ""}).
      </figcaption>
    </figure>
  );
}

function LightCoverageBlock({
  coverage,
  notIncluded,
  notes,
}: {
  coverage?: GenericCfdCoverage;
  notIncluded?: string[];
  notes?: string[];
}) {
  return (
    <details open aria-label="Light history Spec 470 omissions and coverage">
      <summary>Physical scope, turbulence caveat &amp; Spec 470 omissions</summary>
      {notes?.map((note) => (
        <p key={note} className="draft-hint" role="note">
          {note}
        </p>
      ))}
      {notIncluded?.length ? (
        <p className="draft-hint">
          <strong>Not included:</strong> {notIncluded.join("; ")}.
        </p>
      ) : null}
      {coverage?.entries?.length ? (
        <dl className="design-project__fields">
          {coverage.entries.map((entry) => (
            <div key={entry.id} title={entry.source}>
              <dt>
                {entry.label} · {readableProse(entry.status)}
              </dt>
              <dd>{entry.detail}</dd>
            </div>
          ))}
        </dl>
      ) : null}
    </details>
  );
}

function SourcedGroupSummary({ title, part }: { title: string; part: Sourced | null | undefined }) {
  if (!part) return null;
  const keys = Object.keys(part.values ?? {});
  return (
    <div style={TABLE_SCROLL}>
      <table className="design-project__table" aria-label={title}>
        <thead>
          <tr>
            <th>Setting</th>
            <th>Value</th>
            <th>Source</th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => (
            <tr key={key}>
              <td>{key}</td>
              <td>{valueText(part.values[key]) || <Empty />}</td>
              <td>{part.sources[key] ?? "default"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function LightHistoryRunEvidence({
  run,
  busy,
  onThresholdRerun,
  onEditAndRerun,
}: {
  run: LightHistoryRun;
  busy: boolean;
  onThresholdRerun: (runId: string, threshold: number) => Promise<void>;
  onEditAndRerun: (run: LightHistoryRun) => void;
}) {
  const tracks: LightTrackFull[] = run.results?.tracks ?? [];
  const summaryTracks = run.track_summaries ?? [];
  const [selectedSeedIdx, setSelectedSeedIdx] = useState<number | null>(
    tracks[0]?.seed_index ?? summaryTracks[0]?.seed_index ?? null,
  );
  const currentThreshold =
    typeof run.settings?.exposure?.values?.dark_threshold_w_m2 === "number"
      ? String(run.settings.exposure.values.dark_threshold_w_m2)
      : "10";
  const [rerunThreshold, setRerunThreshold] = useState<string>(currentThreshold);
  const [thresholdError, setThresholdError] = useState<string | null>(null);
  useEffect(() => {
    setRerunThreshold(currentThreshold);
    setThresholdError(null);
    setSelectedSeedIdx(tracks[0]?.seed_index ?? summaryTracks[0]?.seed_index ?? null);
  }, [run.run_id, currentThreshold]); // eslint-disable-line react-hooks/exhaustive-deps

  const selectedTrack = tracks.find((t) => t.seed_index === selectedSeedIdx) ?? tracks[0] ?? null;
  const dist = run.results?.distribution ?? run.distribution ?? null;
  const fieldSum = run.results?.field ?? run.field_summary ?? null;
  const dropped = run.results?.dropped_seeds ?? run.dropped_seeds ?? [];
  const thresholdNum =
    typeof run.settings?.exposure?.values?.dark_threshold_w_m2 === "number"
      ? run.settings.exposure.values.dark_threshold_w_m2
      : null;

  return (
    <details open aria-label="Light history run results">
      <summary>
        Light history results {run.run_id.slice(0, 8)} · {readableProse(run.state)}
        {run.threshold_rerun_of ? ` · threshold rerun of ${run.threshold_rerun_of.slice(0, 8)}` : ""}
      </summary>
      <p className="draft-hint" title={`${run.setup_digest} ${run.velocity?.sha256 ?? ""}`}>
        Algorithm {run.algorithm} · flow {run.flow_run_id.slice(0, 8)} · U {shortDigest(run.velocity?.sha256 ?? "")} ·
        mesh {run.mesh_run_id.slice(0, 8)} · tracks {shortDigest(run.tracks_digest)}
        {run.light_digest ? ` · light ${shortDigest(run.light_digest)}` : " · tracks only"}
        {run.exposure_digest ? ` · exposure ${shortDigest(run.exposure_digest)}` : ""}
        {run.stagnation_floor_m_s != null
          ? ` · stagnation floor ${formatObservableValue(run.stagnation_floor_m_s)} m/s`
          : ""}
      </p>
      {run.stale ? (
        <p role="alert" className="design-project__error">
          Stale stages — tracks: {run.stage_stale.tracks ? "stale" : "current"}, light:{" "}
          {run.stage_stale.light ? "stale" : "current"}, exposure:{" "}
          {run.stage_stale.exposure ? "stale" : "current"} ({formatLightStaleReasons(run.stale_reasons)}).
        </p>
      ) : null}
      <p className="design-project__context-links">
        <button type="button" onClick={() => onEditAndRerun(run)}>
          Edit &amp; Rerun
        </button>
      </p>
      {run.state === "finished" && run.light_digest ? (
        <div className="design-project__fold" aria-label="Threshold-only rerun">
          <label htmlFor={`light-threshold-rerun-${run.run_id}`}>Threshold-only rerun (dark_threshold_w_m2, W/m²)</label>{" "}
          <input
            id={`light-threshold-rerun-${run.run_id}`}
            aria-label="New dark threshold (W/m2)"
            value={rerunThreshold}
            onChange={(e) => {
              setRerunThreshold(e.target.value);
              setThresholdError(null);
            }}
            style={{ width: "8rem" }}
          />{" "}
          <button
            type="button"
            disabled={busy || run.stage_stale.tracks || run.stage_stale.light}
            onClick={() => {
              const trimmed = rerunThreshold.trim();
              const val = Number(trimmed);
              if (!trimmed || !Number.isFinite(val) || val < 0) {
                setThresholdError("Enter a finite non-negative dark threshold (W/m²).");
                return;
              }
              setThresholdError(null);
              void onThresholdRerun(run.run_id, val);
            }}
          >
            Rerun threshold only
          </button>
          {thresholdError ? (
            <p role="alert" className="design-project__error">
              {thresholdError}
            </p>
          ) : null}
          <p className="draft-hint">
            Recomputes dose, dark time, longest dark spell, and transitions while keeping tracks and G(t) untouched.
          </p>
        </div>
      ) : null}

      {run.reasons?.length ? (
        <p role="alert" className="design-project__error">
          Reasons: {run.reasons.join("; ")}
        </p>
      ) : null}
      {run.limit ? (
        <dl className="design-project__fields" aria-label="Run limit reached">
          {flatRows(run.limit).map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {dist ? (
        <>
          <h4>Equal-weight distribution over complete tracks</h4>
          <p className="draft-hint">
            Included (complete outlet tracks): <strong>{dist.included}</strong> · Excluded:{" "}
            <strong>{dist.excluded}</strong>
            {Object.keys(dist.excluded_reasons ?? {}).length
              ? ` (${Object.entries(dist.excluded_reasons)
                  .map(([why, n]) => `${why}: ${n}`)
                  .join(", ")})`
              : ""}
          </p>
          <div style={TABLE_SCROLL}>
            <table className="design-project__table" aria-label="Exposure distribution">
              <thead>
                <tr>
                  <th>Metric</th>
                  <th>Mean</th>
                  <th>Min</th>
                  <th>Median</th>
                  <th>Max</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(dist.metrics ?? {}).map(([metric, stats]) => (
                  <tr key={metric}>
                    <td>{metric}</td>
                    <td>{formatObservableValue(stats.mean) || <Empty />}</td>
                    <td>{formatObservableValue(stats.min) || <Empty />}</td>
                    <td>{formatObservableValue(stats.median) || <Empty />}</td>
                    <td>{formatObservableValue(stats.max) || <Empty />}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      {fieldSum ? (
        <div className="design-project__fold" aria-label="Cell-centre irradiance field">
          <h4>Cell-centre irradiance field G</h4>
          {fieldSum.available ? (
            <p className="draft-hint">
              Cells: {fieldSum.count} ({fieldSum.field_rays} rays) · min {formatObservableValue(fieldSum.min_w_m2)} W/m² ·
              mean {formatObservableValue(fieldSum.mean_w_m2)} W/m² · max {formatObservableValue(fieldSum.max_w_m2)}{" "}
              W/m² · shadowed cells (G = 0): {fieldSum.shadow_count ?? 0}
            </p>
          ) : (
            <p role="status" className="draft-hint">
              Cell-centre field unavailable: {fieldSum.field_refusal ?? "not computed"}
            </p>
          )}
        </div>
      ) : null}

      {dropped.length ? (
        <p role="status" className="draft-hint">
          Dropped seeds ({dropped.length}):{" "}
          {dropped.map((d) => `#${d.seed_index} (${d.seed.join(", ")})`).join("; ")}
        </p>
      ) : null}

      <h4>Particle tracks ({tracks.length || summaryTracks.length})</h4>
      {(tracks.length || summaryTracks.length) ? (
        <div style={TABLE_SCROLL}>
          <table className="design-project__table" aria-label="Particle tracks">
            <thead>
              <tr>
                <th>Seed #</th>
                <th>End</th>
                <th>Status</th>
                <th>Samples</th>
                <th>Residence time (s)</th>
                <th>Dose (J/m²)</th>
                <th>Mean G (W/m²)</th>
                <th>Dark time (s)</th>
                <th>Longest dark (s)</th>
                <th>Transitions</th>
              </tr>
            </thead>
            <tbody>
              {(tracks.length ? tracks : summaryTracks).map((t) => (
                <tr
                  key={t.seed_index}
                  onClick={() => setSelectedSeedIdx(t.seed_index)}
                  style={{
                    cursor: "pointer",
                    fontWeight: selectedSeedIdx === t.seed_index ? 600 : undefined,
                  }}
                >
                  <td>
                    <button
                      type="button"
                      aria-pressed={selectedSeedIdx === t.seed_index}
                      onClick={() => setSelectedSeedIdx(t.seed_index)}
                    >
                      #{t.seed_index}
                    </button>
                  </td>
                  <td>
                    {t.end}
                    {t.end_patch ? ` (${t.end_patch})` : ""}
                  </td>
                  <td>{t.complete ? "complete" : "partial"}</td>
                  <td>
                    {t.timed_samples}/{t.retained_samples}
                  </td>
                  <td>{formatObservableValue(t.duration_s) || <Empty />}</td>
                  <td>{formatObservableValue(t.exposure?.dose_j_m2) || <Empty />}</td>
                  <td>{formatObservableValue(t.exposure?.mean_w_m2) || <Empty />}</td>
                  <td>{formatObservableValue(t.exposure?.dark_time_s) || <Empty />}</td>
                  <td>{formatObservableValue(t.exposure?.longest_dark_s) || <Empty />}</td>
                  <td>{t.exposure ? String(t.exposure.transitions) : <Empty />}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="draft-hint">No tracks returned.</p>
      )}

      {selectedTrack ? (
        <div className="design-project__fold" aria-label="Selected particle track history">
          <h5>
            Track #{selectedTrack.seed_index} · seed ({selectedTrack.seed.join(", ")}) ·{" "}
            {selectedTrack.complete ? "complete" : `partial (${selectedTrack.end})`}
          </h5>
          <LightIrradiancePlot track={selectedTrack} threshold={thresholdNum} />
          <div style={{ ...TABLE_SCROLL, maxHeight: "14rem", overflowY: "auto" }}>
            <table className="design-project__table" aria-label="Track samples">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Position (m)</th>
                  <th>Speed (m/s)</th>
                  <th>Time (s)</th>
                  <th>G (W/m²)</th>
                  <th>Cumulative (J/m²)</th>
                </tr>
              </thead>
              <tbody>
                {selectedTrack.points.slice(0, 200).map((pt, i) => {
                  const timed = i < selectedTrack.times.length;
                  const cum = selectedTrack.exposure?.cumulative_j_m2;
                  return (
                    <tr key={i}>
                      <td>{i}</td>
                      <td>{pt.map((v) => formatObservableValue(v)).join(", ")}</td>
                      <td>{formatObservableValue(selectedTrack.speeds[i])}</td>
                      <td>{timed ? formatObservableValue(selectedTrack.times[i]) : "untimed (< floor)"}</td>
                      <td>
                        {selectedTrack.g_w_m2 ? formatObservableValue(selectedTrack.g_w_m2[i]) : <Empty />}
                      </td>
                      <td>
                        {timed && cum && i < cum.length ? formatObservableValue(cum[i]) : <Empty />}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {selectedTrack.points.length > 200 ? (
              <p className="draft-hint">Showing first 200 of {selectedTrack.points.length} samples.</p>
            ) : null}
          </div>
        </div>
      ) : null}

      <LightCoverageBlock
        coverage={run.coverage}
        notIncluded={run.not_included}
        notes={run.notes}
      />

      <h4>Settings used</h4>
      <SourcedGroupSummary title="Tracker settings used" part={run.settings?.tracks} />
      <SourcedGroupSummary title="Light settings used" part={run.settings?.light} />
      <SourcedGroupSummary title="Exposure settings used" part={run.settings?.exposure} />
      <SourcedGroupSummary title="Resource limits used" part={run.settings?.limits} />

      <details>
        <summary>Tool versions, runs &amp; generated files · {run.tool_runs?.length ?? 0} tool runs</summary>
        <dl className="design-project__fields">
          {flatRows(run.tool_versions).map(([k, v]) => (
            <div key={k}>
              <dt>{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
        <dl className="design-project__fields">
          {Object.entries(run.files ?? {}).map(([path, sha]) => (
            <div key={path}>
              <dt>{path}</dt>
              <dd title={sha}>{shortDigest(sha)}</dd>
            </div>
          ))}
        </dl>
      </details>
    </details>
  );
}

/** Spec 504: Particle tracks, collimated light rays, and radiant exposure history section inside Physics. */
export default function CfdLightHistorySection({
  projectId,
  versionId,
  component,
  flowRuns,
  meshSetup,
  anyRunActive,
  onChanged,
}: Props) {
  const componentId = component.id;
  const [schema, setSchema] = useState<LightHistorySchema | null>(null);
  const [saved, setSaved] = useState<LightHistorySetup | null>(null);
  const [draft, setDraft] = useState<LightHistoryDraft | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<Refusal | null>(null);
  const [reloads, setReloads] = useState(0);
  const [busy, setBusy] = useState(false);
  const [undoTokenInput, setUndoTokenInput] = useState("");
  const [undoNotice, setUndoNotice] = useState<string | null>(null);
  const [editNotice, setEditNotice] = useState<string | null>(null);

  const [runs, setRuns] = useState<LightHistoryRun[]>([]);
  const [runError, setRunError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<LightHistoryRun | null>(null);
  const [logRunId, setLogRunId] = useState<string | null>(null);
  const [consoleState, setConsoleState] = useState<ConsoleState>(emptyConsole);
  const [consoleError, setConsoleError] = useState<string | null>(null);

  const alive = useRef(true);
  const scopeRef = useRef(0);
  const jarvisChanged = useRef(false);
  const dirtyRef = useRef(false);
  const savedRef = useRef(saved);
  savedRef.current = saved;
  const cursorRef = useRef(0);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      scopeRef.current += 1;
    };
  }, []);

  useEffect(() => {
    scopeRef.current += 1;
    jarvisChanged.current = false;
    setSchema(null);
    setSaved(null);
    setDraft(null);
    setUndoTokenInput("");
    setBusy(false);
    setSelectedRunId(null);
    setRunDetail(null);
    setLogRunId(null);
    setRuns([]);
    setRunError(null);
    setSaveError(null);
    setUndoNotice(null);
    setEditNotice(null);
    setConsoleError(null);
    setConsoleState(emptyConsole(null));
  }, [projectId, versionId, componentId]);

  useEffect(() => {
    let active = true;
    const byJarvis = jarvisChanged.current;
    jarvisChanged.current = false;
    setLoadError(null);
    Promise.all([
      getComponentLightHistorySchema(projectId, versionId, componentId),
      getComponentLightHistorySetup(projectId, versionId, componentId),
    ])
      .then(([loadedSchema, loadedSetup]) => {
        if (!active) return;
        if (byJarvis && dirtyRef.current) {
          if (JSON.stringify(loadedSetup) !== JSON.stringify(savedRef.current))
            setEditNotice("Jarvis changed this setup while something here is still to be saved.");
          return;
        }
        setSchema(loadedSchema);
        setSaved(loadedSetup);
        setDraft(lightDraftFrom(loadedSetup, flowRuns));
      })
      .catch((cause: unknown) => {
        if (active) setLoadError(errorText(cause, "Light history schema or setup is unavailable."));
      });
    return () => {
      active = false;
    };
  }, [projectId, versionId, componentId, reloads]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadRuns = useCallback(() => {
    const scope = scopeRef.current;
    return listComponentLightHistoryRuns(projectId, versionId, componentId)
      .then((items) => {
        if (alive.current && scopeRef.current === scope) setRuns(items);
      })
      .catch((cause: unknown) => {
        if (alive.current && scopeRef.current === scope) {
          setRunError(errorText(cause, "Light history runs are unavailable."));
        }
      });
  }, [projectId, versionId, componentId]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  const live = runs.some((run) => ACTIVE.has(run.state));
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => {
      void loadRuns();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [live, loadRuns]);

  const selectedRun = runs.find((r) => r.run_id === selectedRunId);
  const selectedState = selectedRun?.state;
  const selectedStaleKey = selectedRun?.stale_reasons.join(",") ?? "";
  useEffect(() => {
    if (!selectedRunId) {
      setRunDetail(null);
      return;
    }
    let active = true;
    getComponentLightHistoryRun(projectId, versionId, componentId, selectedRunId)
      .then((detail) => {
        if (active) setRunDetail(detail);
      })
      .catch((cause: unknown) => {
        if (active) setRunError(errorText(cause, "Light history results are unavailable."));
      });
    return () => {
      active = false;
    };
  }, [projectId, versionId, componentId, selectedRunId, selectedState, selectedStaleKey, reloads]);

  useEffect(() => {
    cursorRef.current = 0;
    setConsoleState(emptyConsole(logRunId));
    setConsoleError(null);
    if (!logRunId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const page = await getComponentLightHistoryRunEvents(
          projectId,
          versionId,
          componentId,
          logRunId,
          cursorRef.current,
        );
        if (!active) return;
        cursorRef.current = Math.max(cursorRef.current, page.cursor);
        setConsoleState((current) => applyEvents(current, page));
        if (!page.live) {
          void loadRuns();
          return;
        }
      } catch (cause) {
        if (active) setConsoleError(errorText(cause, "Light history run events are unavailable."));
        return;
      }
      if (active) timer = setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [projectId, versionId, componentId, logRunId, loadRuns]);

  const eligibleFlows = useMemo(() => eligibleFlowRunsForLight(flowRuns), [flowRuns]);
  useEffect(() => {
    if (!eligibleFlows.length) return;
    setDraft((prev) => (prev && !prev.flowRunId ? { ...prev, flowRunId: eligibleFlows[0].run_id } : prev));
  }, [eligibleFlows]);
  const selectedFlow = useMemo(
    () => flowRuns.find((r) => r.run_id === draft?.flowRunId),
    [flowRuns, draft?.flowRunId],
  );
  const patchChoices = useMemo(
    () => mappedPatchesForLight(selectedFlow, meshSetup, saved),
    [selectedFlow, meshSetup, saved],
  );
  const savedDraft = useMemo(() => (schema ? lightDraftFrom(saved, flowRuns) : null), [schema, saved, flowRuns]);
  const dirty = !!(saved && draft && savedDraft && schema && lightDraftDiffers(draft, savedDraft, schema));
  dirtyRef.current = dirty;
  useEffect(
    () =>
      listenForJarvisChange(() => {
        void loadRuns();
        jarvisChanged.current = true;
        setReloads((c) => c + 1);
      }),
    [loadRuns],
  );
  const problems = draft ? lightDraftProblems(draft) : [];
  const blocked = lightRunBlocked(saved, dirty, live || anyRunActive);

  const save = async () => {
    if (!draft || !schema || problems.length) return;
    const scope = scopeRef.current;
    setBusy(true);
    setSaveError(null);
    setUndoNotice(null);
    setEditNotice(null);
    try {
      const result = await setComponentLightHistorySetup(
        projectId,
        versionId,
        component,
        lightSetupPayload(draft, schema),
      );
      if (!alive.current || scopeRef.current !== scope) return;
      setSaved(result);
      setDraft(lightDraftFrom(result, flowRuns));
      void loadRuns();
      await onChanged?.();
    } catch (cause) {
      if (alive.current && scopeRef.current === scope) {
        setSaveError(refusalOf(cause, "The light history setup was refused."));
      }
    } finally {
      if (alive.current && scopeRef.current === scope) setBusy(false);
    }
  };

  const handleUndo = async (token: string) => {
    const trimmed = token.trim();
    if (!trimmed) return;
    const scope = scopeRef.current;
    setBusy(true);
    setSaveError(null);
    setUndoNotice(null);
    try {
      const res = await undoComponentLightHistorySetup(projectId, versionId, componentId, trimmed);
      if (!alive.current || scopeRef.current !== scope) return;
      setSaved(res.setup);
      setDraft(lightDraftFrom(res.setup, flowRuns));
      setUndoTokenInput("");
      setUndoNotice(
        res.setup
          ? `Assistant light setup change undone (revision ${res.revision}).`
          : `Assistant light setup change undone and cleared (revision ${res.revision}).`,
      );
      void loadRuns();
      await onChanged?.();
    } catch (cause) {
      if (alive.current && scopeRef.current === scope) {
        setSaveError(refusalOf(cause, "Could not undo assistant light setup change."));
      }
    } finally {
      if (alive.current && scopeRef.current === scope) setBusy(false);
    }
  };

  const startRun = async () => {
    const scope = scopeRef.current;
    setRunError(null);
    setBusy(true);
    try {
      const started = await startComponentLightHistoryRun(projectId, versionId, componentId);
      if (!alive.current || scopeRef.current !== scope) return;
      setSelectedRunId(started.run_id);
      setLogRunId(started.run_id);
      void loadRuns();
    } catch (cause) {
      if (alive.current && scopeRef.current === scope) {
        setRunError(errorText(cause, "The light history run was refused."));
      }
    } finally {
      if (alive.current && scopeRef.current === scope) setBusy(false);
    }
  };

  const stopRun = async (runId: string) => {
    const scope = scopeRef.current;
    setRunError(null);
    try {
      await stopComponentLightHistoryRun(projectId, versionId, componentId, runId);
    } catch (cause) {
      if (alive.current && scopeRef.current === scope) {
        setRunError(errorText(cause, "The light history run could not be stopped."));
      }
    }
    if (alive.current && scopeRef.current === scope) void loadRuns();
  };

  const handleThresholdRerun = async (runId: string, threshold: number) => {
    const scope = scopeRef.current;
    setRunError(null);
    setBusy(true);
    try {
      const rerun = await rerunComponentLightHistoryThreshold(projectId, versionId, componentId, runId, threshold);
      if (!alive.current || scopeRef.current !== scope) return;
      setSelectedRunId(rerun.run_id);
      setRunDetail(rerun);
      setReloads((c) => c + 1);
      void loadRuns();
      await onChanged?.();
    } catch (cause) {
      if (alive.current && scopeRef.current === scope) {
        setRunError(errorText(cause, "Threshold-only rerun was refused."));
      }
    } finally {
      if (alive.current && scopeRef.current === scope) setBusy(false);
    }
  };

  const handleEditAndRerun = (run: LightHistoryRun) => {
    setDraft(lightDraftFromRun(run, flowRuns));
    setSaveError(null);
    setEditNotice(
      `Loaded light history settings from ${run.run_id.slice(0, 8)}. Save and run to update.`,
    );
  };

  const directUndoToken = saved?.undo_token ?? saved?.active_undo_token ?? "";
  const chatAttributed = hasLightChatAttribution(saved);
  const logRun = runs.find((r) => r.run_id === logRunId);
  const logLive = !!logRun && isActiveState(logRun.state);
  const notice = logNotice(logRun);

  return (
    <section aria-label="Light exposure along CFD particle paths">
      <h3>Particle tracks &amp; light history</h3>
      {loadError ? (
        <p role="alert" className="design-project__error">
          {loadError}
        </p>
      ) : null}
      {saved?.stale ? (
        <p role="alert" className="design-project__error">
          Saved light history setup is stale: {formatLightStaleReasons(saved.stale_reasons)}.
        </p>
      ) : null}
      {undoNotice ? <p role="status">{undoNotice}</p> : null}
      {editNotice ? <p role="status">{editNotice}</p> : null}
      {chatAttributed ? (
        <div role="status" aria-label="Assistant light setup attribution" className="design-costs__assistant-banner">
          <span className="design-costs__assistant-badge">chat</span>
          <span>
            Assistant-written light settings are marked <code>chat</code>.
          </span>
          {directUndoToken ? (
            <button type="button" disabled={busy} onClick={() => void handleUndo(directUndoToken)}>
              Undo assistant write
            </button>
          ) : (
            <details>
              <summary>Undo with token</summary>
              <input
                aria-label="Light undo token"
                value={undoTokenInput}
                onChange={(e) => setUndoTokenInput(e.target.value)}
              />{" "}
              <button
                type="button"
                disabled={busy || !undoTokenInput.trim()}
                onClick={() => void handleUndo(undoTokenInput)}
              >
                Undo assistant write
              </button>
            </details>
          )}
        </div>
      ) : null}

      {schema && draft ? (
        <>
          <div className="design-project__fold">
            <label htmlFor="light-history-flow-run">Source single-phase flow run</label>{" "}
            <select
              id="light-history-flow-run"
              aria-label="Source single-phase flow run"
              value={draft.flowRunId}
              onChange={(e) => setDraft({ ...draft, flowRunId: e.target.value })}
            >
              <option value="">
                {eligibleFlows.length ? "Select a finished converged flow run" : "No eligible flow run available"}
              </option>
              {draft.flowRunId && !eligibleFlows.some((r) => r.run_id === draft.flowRunId) ? (
                <option value={draft.flowRunId}>{draft.flowRunId.slice(0, 8)} (stale or unavailable)</option>
              ) : null}
              {eligibleFlows.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.run_id.slice(0, 8)} · {r.solver_mode} · t={r.final_time ?? "?"} · U{" "}
                  {shortDigest(r.velocity?.sha256 ?? "")}
                </option>
              ))}
            </select>
          </div>

          <div className="design-project__fold">
            <h4>Tracker settings</h4>
            <div style={TABLE_SCROLL}>
              <table className="design-project__table" aria-label="Tracker settings">
                <thead>
                  <tr>
                    <th>Setting</th>
                    <th>Value</th>
                    <th>Default</th>
                    <th>Unit</th>
                    <th>Allowed</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>seeds</td>
                    <td>
                      <textarea
                        aria-label="seeds"
                        rows={3}
                        placeholder="0.01, 0.02, 0.02"
                        value={draft.seedsText}
                        onChange={(e) =>
                          setDraft({ ...draft, seedsText: e.target.value, seedsSource: "user" })
                        }
                      />
                    </td>
                    <td>required</td>
                    <td>{schema.fields.seeds.unit}</td>
                    <td>{schema.fields.seeds.domain}</td>
                    <td>
                      <span>{draft.seedsSource}</span>
                    </td>
                  </tr>
                  <tr>
                    <td>nSubCycle</td>
                    <td>
                      <input
                        aria-label="nSubCycle"
                        value={draft.nSubCycle.text}
                        placeholder={valueText(schema.fields.nSubCycle.default)}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            nSubCycle: {
                              text: e.target.value,
                              source: e.target.value.trim() ? "user" : "default",
                            },
                          })
                        }
                      />
                    </td>
                    <td>{valueText(schema.fields.nSubCycle.default)}</td>
                    <td>{schema.fields.nSubCycle.unit}</td>
                    <td>{schema.fields.nSubCycle.domain}</td>
                    <td>
                      <span>{draft.nSubCycle.source}</span>{" "}
                      {draft.nSubCycle.source !== "default" ? (
                        <button
                          type="button"
                          onClick={() =>
                            setDraft({ ...draft, nSubCycle: { text: "", source: "default" } })
                          }
                        >
                          Reset
                        </button>
                      ) : null}
                    </td>
                  </tr>
                  <tr>
                    <td>lifeTime</td>
                    <td>
                      <input
                        aria-label="lifeTime"
                        value={draft.lifeTime.text}
                        placeholder={valueText(schema.fields.lifeTime.default)}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            lifeTime: {
                              text: e.target.value,
                              source: e.target.value.trim() ? "user" : "default",
                            },
                          })
                        }
                      />
                    </td>
                    <td>{valueText(schema.fields.lifeTime.default)}</td>
                    <td>{schema.fields.lifeTime.unit}</td>
                    <td>{schema.fields.lifeTime.domain}</td>
                    <td>
                      <span>{draft.lifeTime.source}</span>{" "}
                      {draft.lifeTime.source !== "default" ? (
                        <button
                          type="button"
                          onClick={() =>
                            setDraft({ ...draft, lifeTime: { text: "", source: "default" } })
                          }
                        >
                          Reset
                        </button>
                      ) : null}
                    </td>
                  </tr>
                  <tr>
                    <td>interpolationScheme</td>
                    <td>
                      <select
                        aria-label="interpolationScheme"
                        value={draft.interpolationScheme.text || "cellPoint"}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            interpolationScheme:
                              draft.interpolationScheme.source === "default" && e.target.value === "cellPoint"
                                ? { text: "", source: "default" }
                                : { text: e.target.value, source: "user" },
                          })
                        }
                      >
                        <option value="cellPoint">cellPoint</option>
                        <option value="cell">cell</option>
                      </select>
                    </td>
                    <td>{valueText(schema.fields.interpolationScheme.default)}</td>
                    <td>{schema.fields.interpolationScheme.unit}</td>
                    <td>{schema.fields.interpolationScheme.domain}</td>
                    <td>
                      <span>{draft.interpolationScheme.source}</span>{" "}
                      {draft.interpolationScheme.source !== "default" ? (
                        <button
                          type="button"
                          onClick={() =>
                            setDraft({
                              ...draft,
                              interpolationScheme: { text: "", source: "default" },
                            })
                          }
                        >
                          Reset
                        </button>
                      ) : null}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div className="design-project__fold">
            <h4>Light &amp; exposure settings (optional for tracks-only run)</h4>
            <div style={TABLE_SCROLL}>
              <table className="design-project__table" aria-label="Light and exposure settings">
                <thead>
                  <tr>
                    <th>Setting</th>
                    <th>Value</th>
                    <th>Unit</th>
                    <th>Allowed</th>
                    <th>Source</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <td>window_patches</td>
                    <td>
                      {patchChoices.length ? (
                        patchChoices.map((p) => {
                          const checked = draft.windowPatches.includes(p.name);
                          return (
                            <label key={p.name} style={{ display: "block" }}>
                              <input
                                type="checkbox"
                                disabled={p.opaque}
                                checked={checked}
                                onChange={(e) => {
                                  const next = e.target.checked
                                    ? [...draft.windowPatches, p.name]
                                    : draft.windowPatches.filter((item) => item !== p.name);
                                  setDraft({
                                    ...draft,
                                    windowPatches: next,
                                    windowPatchesSource: next.length ? "user" : "default",
                                  });
                                }}
                              />{" "}
                              {p.name} ({p.role}
                              {p.opaque ? " — opaque internal body, refused" : ""})
                            </label>
                          );
                        })
                      ) : (
                        <input
                          aria-label="window_patches"
                          placeholder="inlet"
                          value={draft.windowPatches.join(", ")}
                          onChange={(e) => {
                            const next = e.target.value
                              .split(",")
                              .map((s) => s.trim())
                              .filter(Boolean);
                            setDraft({
                              ...draft,
                              windowPatches: next,
                              windowPatchesSource: next.length ? "user" : "default",
                            });
                          }}
                        />
                      )}
                    </td>
                    <td>{schema.fields.window_patches.unit}</td>
                    <td>{schema.fields.window_patches.domain}</td>
                    <td>{draft.windowPatchesSource}</td>
                  </tr>
                  <tr>
                    <td>beams</td>
                    <td>
                      {draft.beams.map((beam, idx) => (
                        <div key={idx} style={{ marginBottom: "0.35rem" }}>
                          <input
                            aria-label={`Beam ${idx + 1} direction`}
                            placeholder="1, 0, 0"
                            value={beam.directionText}
                            onChange={(e) => {
                              const next = draft.beams.map((b, i) =>
                                i === idx ? { ...b, directionText: e.target.value } : b,
                              );
                              setDraft({ ...draft, beams: next, beamsSource: "user" });
                            }}
                            style={{ width: "8rem" }}
                          />{" "}
                          <input
                            aria-label={`Beam ${idx + 1} flux (W/m2)`}
                            placeholder="flux W/m2"
                            value={beam.fluxText}
                            onChange={(e) => {
                              const next = draft.beams.map((b, i) =>
                                i === idx ? { ...b, fluxText: e.target.value } : b,
                              );
                              setDraft({ ...draft, beams: next, beamsSource: "user" });
                            }}
                            style={{ width: "7rem" }}
                          />{" "}
                          {draft.beams.length > 1 ? (
                            <button
                              type="button"
                              onClick={() =>
                                setDraft({
                                  ...draft,
                                  beams: draft.beams.filter((_, i) => i !== idx),
                                  beamsSource: "user",
                                })
                              }
                            >
                              Remove
                            </button>
                          ) : null}
                        </div>
                      ))}
                      {draft.beams.length < 8 ? (
                        <button
                          type="button"
                          onClick={() =>
                            setDraft({
                              ...draft,
                              beams: [...draft.beams, { directionText: "1, 0, 0", fluxText: "" }],
                              beamsSource: "user",
                            })
                          }
                        >
                          Add beam
                        </button>
                      ) : null}
                    </td>
                    <td>{schema.fields.beams.unit}</td>
                    <td>{schema.fields.beams.domain}</td>
                    <td>{draft.beamsSource}</td>
                  </tr>
                  <tr>
                    <td>
                      absorption_coefficient_1_m <small className="draft-hint">(k, 1/m)</small>
                    </td>
                    <td>
                      <input
                        aria-label="absorption_coefficient_1_m"
                        placeholder="0 to 10000"
                        value={draft.absorptionK.text}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            absorptionK: {
                              text: e.target.value,
                              source: e.target.value.trim() ? "user" : "default",
                            },
                          })
                        }
                      />
                    </td>
                    <td>{schema.fields.absorption_coefficient_1_m.unit}</td>
                    <td>{schema.fields.absorption_coefficient_1_m.domain}</td>
                    <td>{draft.absorptionK.source}</td>
                  </tr>
                  <tr>
                    <td>dark_threshold_w_m2</td>
                    <td>
                      <input
                        aria-label="dark_threshold_w_m2"
                        placeholder="0 to 5000"
                        value={draft.darkThreshold.text}
                        onChange={(e) =>
                          setDraft({
                            ...draft,
                            darkThreshold: {
                              text: e.target.value,
                              source: e.target.value.trim() ? "user" : "default",
                            },
                          })
                        }
                      />
                    </td>
                    <td>{schema.fields.dark_threshold_w_m2.unit}</td>
                    <td>{schema.fields.dark_threshold_w_m2.domain}</td>
                    <td>{draft.darkThreshold.source}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          {Object.keys(schema.limits ?? {}).length ? (
            <details className="design-project__fold" aria-label="Light history resource limits">
              <summary>Resource limits ({Object.keys(schema.limits).length})</summary>
              <table className="design-project__table">
                <thead>
                  <tr>
                    <th>Limit</th>
                    <th>Value</th>
                    <th>Unit</th>
                    <th>Bounds / host ceiling</th>
                    <th>Source</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(schema.limits).map(([key, info]) => {
                    const entry = draft.limits[key] ?? { text: "", source: "default" };
                    const ceiling = schema.host_ceilings?.[key];
                    return (
                      <tr key={key}>
                        <td>{key}</td>
                        <td>
                          <input
                            aria-label={`Light limit ${key}`}
                            placeholder={`default ${valueText(info.default)}`}
                            value={entry.text}
                            onChange={(e) =>
                              setDraft({
                                ...draft,
                                limits: {
                                  ...draft.limits,
                                  [key]: {
                                    text: e.target.value,
                                    source: e.target.value.trim() ? "user" : "default",
                                  },
                                },
                              })
                            }
                          />
                        </td>
                        <td>{info.unit}</td>
                        <td>
                          {info.minimum} to {info.maximum}
                          {ceiling != null ? ` (host ${ceiling})` : ""}
                        </td>
                        <td>{entry.source}</td>
                        <td>
                          <button
                            type="button"
                            disabled={entry.source === "default" && !entry.text}
                            onClick={() =>
                              setDraft({
                                ...draft,
                                limits: { ...draft.limits, [key]: { text: "", source: "default" } },
                              })
                            }
                          >
                            Reset
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </details>
          ) : null}

          <details className="design-project__fold" aria-label="Read-only ray and tracker settings">
            <summary>
              Read-only ray &amp; tracker settings ({Object.keys(schema.read_only_settings).length})
            </summary>
            <dl className="design-project__fields">
              {Object.entries(schema.read_only_settings).map(([key, info]) => (
                <div key={key}>
                  <dt>{key}</dt>
                  <dd>
                    <code>{valueText(info.value) || "null"}</code> — {info.reason}
                  </dd>
                </div>
              ))}
            </dl>
          </details>

          {problems.map((text) => (
            <p key={text} role="status" className="design-project__error">
              {text}
            </p>
          ))}
          <p className="design-project__context-links">
            <button type="button" disabled={busy || problems.length > 0} onClick={() => void save()}>
              Save light history setup
            </button>
            {dirty && saved ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  setDraft(lightDraftFrom(saved, flowRuns));
                  setSaveError(null);
                  setEditNotice(null);
                }}
              >
                Discard edits
              </button>
            ) : null}
          </p>
          {saveError ? (
            <p role="alert" className="design-project__error">
              {saveError.text}
              {saveError.code && RELOAD_CODES.has(saveError.code) ? (
                <>
                  {" "}
                  <button type="button" onClick={() => setReloads((c) => c + 1)}>
                    Reload
                  </button>
                </>
              ) : null}
            </p>
          ) : null}
        </>
      ) : !loadError ? (
        <p>Loading…</p>
      ) : null}

      <div className="design-project__fold" aria-label="Light history runs">
        <h4>Light history runs</h4>
        <p>
          <button type="button" disabled={busy || !!blocked} title={blocked ?? undefined} onClick={() => void startRun()}>
            Run light history
          </button>
          {blocked ? <span role="status"> {blocked}</span> : null}
        </p>
        {runError ? (
          <p role="alert" className="design-project__error">
            {runError}
          </p>
        ) : null}
        <div style={TABLE_SCROLL}>
          <table className="design-project__table" aria-label="Light history runs table">
            <thead>
              <tr>
                <th>Run</th>
                <th>State</th>
                <th>Stages</th>
                <th>Flow</th>
                <th>Threshold</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {!runs.length ? (
                <tr>
                  <td colSpan={6}>
                    <Empty />
                  </td>
                </tr>
              ) : (
                runs.map((item) => (
                  <tr key={item.run_id} title={item.run_id}>
                    <td>
                      {item.queued_at}
                      {item.threshold_rerun_of ? (
                        <small className="draft-hint"> (threshold rerun of {item.threshold_rerun_of.slice(0, 8)})</small>
                      ) : null}
                    </td>
                    <td>{readableProse(item.state)}</td>
                    <td>
                      {item.stale
                        ? `Stale (${formatLightStaleReasons(item.stale_reasons)})`
                        : item.tracks_only
                          ? "Current (tracks only)"
                          : "Current"}
                    </td>
                    <td>{item.flow_run_id.slice(0, 8)}</td>
                    <td>
                      {typeof item.settings?.exposure?.values?.dark_threshold_w_m2 === "number"
                        ? `${item.settings.exposure.values.dark_threshold_w_m2} W/m²`
                        : "—"}
                    </td>
                    <td>
                      {canStop(item.state) || item.state === "stopping" ? (
                        <button
                          type="button"
                          disabled={item.state === "stopping"}
                          onClick={() => void stopRun(item.run_id)}
                        >
                          {item.state === "stopping" ? "Stopping…" : "Stop"}
                        </button>
                      ) : null}{" "}
                      <button
                        type="button"
                        aria-pressed={selectedRunId === item.run_id}
                        onClick={() => setSelectedRunId(item.run_id)}
                      >
                        Results
                      </button>{" "}
                      <button type="button" onClick={() => setLogRunId(item.run_id)}>
                        Logs
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {logRunId ? (
          <section className={`solver-console solver-console--${logRun?.state ?? "unknown"}`} aria-label="Light history run console">
            <header>
              <strong>Light run {logRunId.slice(0, 8)}</strong>
              {logRun ? (
                <span role="status" aria-live="polite" className="solver-console-state">
                  {runStateText(logRun)}
                </span>
              ) : null}
            </header>
            {consoleError ? (
              <p role="alert" className="design-project__error">
                {consoleError}
              </p>
            ) : null}
            {notice ? <p role="status">{notice}</p> : null}
            <details open aria-label="Light history run log">
              <summary>
                Log of {logRunId.slice(0, 8)}
                {logLive ? " · refreshing while active" : ""}
              </summary>
              <pre style={{ maxHeight: "12rem", overflow: "auto", whiteSpace: "pre-wrap" }}>
                {consoleState.lines.length
                  ? consoleState.lines.map((entry) => `${entry.stream}: ${entry.line.replace(/\r?\n$/, "")}`).join("\n")
                  : logLive
                    ? "Waiting for output…"
                    : "No log lines."}
              </pre>
            </details>
          </section>
        ) : null}

        {runDetail && runDetail.run_id === selectedRunId ? (
          <LightHistoryRunEvidence
            run={runDetail}
            busy={busy}
            onThresholdRerun={handleThresholdRerun}
            onEditAndRerun={handleEditAndRerun}
          />
        ) : null}
      </div>
    </section>
  );
}
