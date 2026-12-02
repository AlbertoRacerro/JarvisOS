import { useState } from "react";
import NumericInput from "./ui/NumericInput";
import {
  getRuntimeEstimate,
  type RuntimeEstimateResult,
  type RuntimeSchedulingHint,
  type RuntimeSolverKind,
} from "../api/benchRuns";

const HINT_LABELS: Record<RuntimeSchedulingHint, string> = {
  interactive: "Interattivo",
  short_background: "In background",
  overnight: "Notturno",
};

function formatRangeSeconds(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "—";
  if (seconds < 1) return "< 1 s";
  if (seconds < 90) return `~${Math.round(seconds)} s`;
  if (seconds < 5400) return `~${(seconds / 60).toFixed(1)} min`;
  return `~${(seconds / 3600).toFixed(1)} h`;
}

/** Spec 402: deterministic runtime estimator panel. Fetches only when "Stima tempo" is clicked. */
export default function RuntimeEstimatorPanel({
  workspaceId,
}: Readonly<{ workspaceId: string | null }>) {
  const [solverKind, setSolverKind] = useState<RuntimeSolverKind>("cfd");
  const [physicsKey, setPhysicsKey] = useState("");
  const [targetSize, setTargetSize] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RuntimeEstimateResult | null>(null);

  const visibleResult = result && result.workspace_id === workspaceId ? result : null;

  const handleEstimate = async () => {
    if (!workspaceId) return;
    const trimmedSize = targetSize.trim();
    let parsedSize: number | undefined;
    if (trimmedSize !== "") {
      parsedSize = Number(trimmedSize);
      if (!Number.isFinite(parsedSize) || parsedSize <= 0) {
        setError("La dimensione deve essere un numero positivo.");
        setResult(null);
        return;
      }
    }
    setBusy(true);
    setError(null);
    try {
      const response = await getRuntimeEstimate(workspaceId, {
        solver_kind: solverKind,
        physics_key: physicsKey.trim() || undefined,
        target_size: parsedSize,
      });
      setResult(response);
    } catch (reason) {
      setResult(null);
      setError(reason instanceof Error ? reason.message : "Stima tempi non disponibile.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="runtime-estimator" data-runtime-estimator>
      <summary>Stima tempi di calcolo</summary>
      <div className="runtime-estimator__body">
        <div className="runtime-estimator__controls">
          <label htmlFor="runtime-estimator-solver">
            Tipo risolutore
            <select
              id="runtime-estimator-solver"
              value={solverKind}
              onChange={(event) => setSolverKind(event.target.value as RuntimeSolverKind)}
            >
              <option value="cfd">cfd</option>
              <option value="dynamic">dynamic</option>
              <option value="fem">fem</option>
              <option value="runner">runner</option>
            </select>
          </label>
          <label htmlFor="runtime-estimator-physics">
            Regime / fisica
            <input
              id="runtime-estimator-physics"
              type="text"
              value={physicsKey}
              onChange={(event) => setPhysicsKey(event.target.value)}
              placeholder="opzionale (es. laminar)"
            />
          </label>
          <label htmlFor="runtime-estimator-size">
            Dimensione (celle / ore×unità)
            <NumericInput
              id="runtime-estimator-size"
              min={0}
              minExclusive
              value={targetSize}
              onValueChange={setTargetSize}
              placeholder="opzionale"
            />
          </label>
          <button type="button" disabled={busy || !workspaceId} onClick={() => void handleEstimate()}>
            {busy ? "Stima in corso…" : "Stima tempo"}
          </button>
        </div>
        {error ? (
          <p role="alert" className="runs-inline-error">
            {error}
          </p>
        ) : null}
        {visibleResult ? (
          <div className="runtime-estimator__result" data-runtime-estimate-result>
            <p data-runtime-estimate-message>{visibleResult.message}</p>
            <dl className="run-facts">
              <div>
                <dt>Durata stimata</dt>
                <dd>{visibleResult.formatted ?? "—"}</dd>
              </div>
              <div>
                <dt>Intervallo</dt>
                <dd>
                  {visibleResult.low_seconds !== null && visibleResult.high_seconds !== null
                    ? `${formatRangeSeconds(visibleResult.low_seconds)} – ${formatRangeSeconds(visibleResult.high_seconds)}`
                    : "—"}
                </dd>
              </div>
              <div>
                <dt>Pianificazione</dt>
                <dd>
                  {visibleResult.scheduling_hint ? (
                    <span
                      className={`runtime-estimator__badge runtime-estimator__badge--${visibleResult.scheduling_hint}`}
                      data-scheduling-hint={visibleResult.scheduling_hint}
                    >
                      {HINT_LABELS[visibleResult.scheduling_hint] ?? visibleResult.scheduling_hint}
                    </span>
                  ) : (
                    "—"
                  )}
                </dd>
              </div>
              <div>
                <dt>Campioni</dt>
                <dd>{visibleResult.sample_count}</dd>
              </div>
            </dl>
            {visibleResult.extrapolated ? (
              <p className="runs-note" data-runtime-extrapolated>
                Stima estrapolata oltre l&apos;intervallo delle dimensioni osservate.
              </p>
            ) : null}
          </div>
        ) : null}
      </div>
    </details>
  );
}
