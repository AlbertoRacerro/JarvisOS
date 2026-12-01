import { useState } from "react";
import {
  getDesignVersionEvidenceDistance,
  type DesignVersion,
  type EvidenceDistanceResult,
  type EvidenceReliability,
} from "../../api/designProject";

const show = (value: number) => Number(value.toPrecision(4)).toString();

const RELIABILITY_LABELS: Record<EvidenceReliability, string> = {
  near_validated: "Near validated",
  moderate_extrapolation: "Moderate extrapolation",
  extrapolated: "Extrapolated",
  unvalidated: "Unvalidated",
};

/** Spec 400: dimensionless-group distance from each tubular unit to the nearest accepted passing validated case. Nothing is fetched until "Verifica distanza". */
export default function EvidenceDistance({
  projectId,
  versions,
  activeVersionId,
}: Readonly<{ projectId: string; versions: DesignVersion[]; activeVersionId: string }>) {
  const [versionId, setVersionId] = useState(activeVersionId);
  const [result, setResult] = useState<EvidenceDistanceResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      setResult(await getDesignVersionEvidenceDistance(projectId, versionId || undefined));
    } catch (reason) {
      setResult(null);
      setError(reason instanceof Error ? reason.message : "Evidence distance check failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <details className="design-project__fold" data-evidence-distance>
      <summary>Distanza dalle prove</summary>
      <label htmlFor="evidence-distance-version">Version</label>
      <select
        id="evidence-distance-version"
        value={versionId}
        onChange={(event) => setVersionId(event.target.value)}
      >
        {versions.map((version) => (
          <option key={version.id} value={version.id}>
            {version.label}
          </option>
        ))}
      </select>
      <button type="button" disabled={busy || !versionId} onClick={() => void check()}>
        Verifica distanza
      </button>
      {error ? (
        <p role="alert" className="design-empty">
          {error}
        </p>
      ) : null}
      {result ? (
        <div data-evidence-distance-result>
          <p className="design-project__node-head">
            <span
              data-evidence-reliability={result.overall_reliability}
              className={`stage-verdict stage-verdict--${result.overall_reliability}`}
            >
              {RELIABILITY_LABELS[result.overall_reliability] ?? result.overall_reliability}
            </span>
            <span>
              Validated cases: {result.validated_case_count}
            </span>
          </p>
          <p data-evidence-distance-message>{result.message}</p>
          {result.units.map((unit) => (
            <section key={unit.unit} className="design-project__evidence-card" data-evidence-unit={unit.unit}>
              <div className="design-project__node-head">
                <h4>{unit.unit}</h4>
                <span className={`stage-verdict stage-verdict--${unit.reliability}`}>
                  {RELIABILITY_LABELS[unit.reliability] ?? unit.reliability}
                </span>
              </div>
              <p>{unit.message}</p>
              {unit.nearest_case ? (
                <dl className="design-project__fields">
                  <div>
                    <dt>Nearest case</dt>
                    <dd>
                      {unit.nearest_case.case_id} ({unit.nearest_case.unit} · {unit.nearest_case.workspace_name})
                    </dd>
                  </div>
                  <div>
                    <dt>Score</dt>
                    <dd>{unit.score === null ? "—" : show(unit.score)}</dd>
                  </div>
                  <div>
                    <dt>Effective factor</dt>
                    <dd>{unit.effective_factor === null ? "—" : `${show(unit.effective_factor)}x`}</dd>
                  </div>
                </dl>
              ) : null}
              {unit.group_distances.length ? (
                <table className="design-project__table">
                  <thead>
                    <tr>
                      <th>Group</th>
                      <th>Reference</th>
                      <th>Candidate</th>
                      <th>Ratio</th>
                      <th>Log distance</th>
                    </tr>
                  </thead>
                  <tbody>
                    {unit.group_distances.map((row) => (
                      <tr key={row.group}>
                        <td title={row.formula}>{row.group}</td>
                        <td>
                          {show(row.reference)}
                          {row.reference_regime ? ` (${row.reference_regime})` : ""}
                        </td>
                        <td>
                          {show(row.candidate)}
                          {row.candidate_regime ? ` (${row.candidate_regime})` : ""}
                        </td>
                        <td>{row.ratio === null ? "—" : `${show(row.ratio)}x`}</td>
                        <td data-regime-changed={row.regime_changed}>
                          {row.log_distance === null ? "uncomparable" : show(row.log_distance)}
                          {row.regime_changed ? " (regime changed)" : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
            </section>
          ))}
          {result.invalid_parameters.map((item) => (
            <p key={item.unit}>
              Not evaluated {item.unit}: {item.reason}
            </p>
          ))}
        </div>
      ) : null}
    </details>
  );
}
