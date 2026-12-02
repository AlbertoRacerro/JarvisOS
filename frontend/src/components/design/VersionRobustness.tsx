import { useEffect, useRef, useState } from "react";
import {
  evaluateVersionRobustness,
  type RobustnessRefusal,
  type RobustnessResult,
} from "../../api/designProject";

const METRIC_OPTIONS = [
  { value: "volumetric_productivity", label: "Volumetric productivity (kg/m3/day)" },
  { value: "harvest_kg", label: "Harvested biomass (kg)" },
  { value: "areal_productivity", label: "Areal productivity (kg/m2/day)" },
  { value: "campaign_net_productivity", label: "Campaign net productivity (kg/m3/day)" },
] as const;

const fmt = (value: number) => Number(value.toPrecision(5));

/** Scenario-envelope robustness across Design versions, computed deterministically by the backend. */
export function VersionRobustness({ projectId }: { projectId: string }) {
  const [metric, setMetric] = useState<string>("volumetric_productivity");
  const [requireCommon, setRequireCommon] = useState<boolean>(true);
  const [result, setResult] = useState<RobustnessResult | RobustnessRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  useEffect(() => {
    seqRef.current += 1;
    setBusy(false);
    setResult(null);
    setError(null);
  }, [projectId]);

  const evaluate = async () => {
    const seq = ++seqRef.current;
    setBusy(true);
    setError(null);
    try {
      const answer = await evaluateVersionRobustness(projectId, {
        metric,
        sense: "maximize",
        require_common_scenarios: requireCommon,
      });
      if (seq === seqRef.current) setResult(answer);
    } catch (reason) {
      if (seq === seqRef.current) setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      if (seq === seqRef.current) setBusy(false);
    }
  };

  const shown = result?.status === "ok" ? result : null;

  return (
    <details className="design-project__robustness">
      <summary>Robustezza sugli scenari</summary>
      <div className="design-project__robustness-controls">
        <label>
          Metric{" "}
          <select
            aria-label="Robustness metric"
            value={metric}
            onChange={(event) => setMetric(event.target.value)}
          >
            {METRIC_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <input
            type="checkbox"
            checked={requireCommon}
            onChange={(event) => setRequireCommon(event.target.checked)}
          />{" "}
          Richiedi scenari comuni
        </label>
        <button type="button" disabled={busy} onClick={() => void evaluate()}>
          Valuta robustezza
        </button>
      </div>
      {error ? (
        <p role="alert" className="design-project__error">
          {error}
        </p>
      ) : null}
      {result?.status === "refused" ? (
        <p role="status" className="design-project__robustness-message">
          {result.reason}
        </p>
      ) : null}
      {shown ? (
        <>
          <p role="status" className="design-project__robustness-message">
            {shown.message}
          </p>
          {shown.fragile_best.detected ? (
            <div role="alert" className="design-project__robustness-fragile">
              <strong>Fragile best-day winner:</strong> {shown.fragile_best.summary}
            </div>
          ) : null}
          <table className="design-project__robustness-table" aria-label="Scenario robustness">
            <thead>
              <tr>
                <th>Version</th>
                <th>Worst-case</th>
                <th>p10</th>
                <th>p50</th>
                <th>p90</th>
                <th>Best-case</th>
                <th>Mean</th>
              </tr>
            </thead>
            <tbody>
              {shown.ranking.map((row) => (
                <tr key={row.id}>
                  <td>{row.label}</td>
                  <td>
                    {fmt(row.worst_case)} ({row.worst_scenario_id})
                  </td>
                  <td>{fmt(row.p10)}</td>
                  <td>{fmt(row.p50)}</td>
                  <td>{fmt(row.p90)}</td>
                  <td>
                    {fmt(row.best_case)} ({row.best_scenario_id})
                  </td>
                  <td>{fmt(row.mean)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {shown.incomplete.length > 0 ? (
            <ul
              className="design-project__robustness-incomplete"
              aria-label="Versions with incomplete scenario coverage"
            >
              {shown.incomplete.map((item) => (
                <li key={item.id}>
                  {item.label}: missing {item.missing_scenarios.join(", ")}
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </details>
  );
}
