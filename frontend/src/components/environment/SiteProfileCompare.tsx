import { useEffect, useRef, useState } from "react";
import { compareSiteProfiles, errorMessage } from "./api";
import type { Profile, SiteProfileCompareResponse } from "./types";

type Props = {
  workspaceId: string;
  profiles: Profile[];
};

const STAGE_LABELS: Array<{ key: string; label: string }> = [
  { key: "forcing", label: "Forzanti" },
  { key: "process", label: "Processo" },
  { key: "economics", label: "Economia" },
  { key: "cfd", label: "CFD" },
  { key: "fem", label: "FEM" },
];

const formatNumber = (value: number | null | undefined, digits = 3) => {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
};

export function SiteProfileCompare({ workspaceId, profiles }: Props) {
  const [selection, setSelection] = useState<{ baselineId: string; candidateId: string }>({
    baselineId: "",
    candidateId: "",
  });
  const { baselineId, candidateId } = selection;
  const setBaselineId = (value: string) => setSelection((prev) => ({ ...prev, baselineId: value }));
  const setCandidateId = (value: string) => setSelection((prev) => ({ ...prev, candidateId: value }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<SiteProfileCompareResponse | null>(null);
  const seqRef = useRef(0);

  useEffect(() => {
    seqRef.current += 1;
    setResult(null);
    setError("");
    setBusy(false);
  }, [workspaceId]);

  useEffect(() => {
    setSelection((prev) => {
      if (profiles.length >= 2) {
        const nextCand = profiles.some((p) => p.digest === prev.candidateId)
          ? prev.candidateId
          : profiles[0].digest;
        const nextBase = profiles.some((p) => p.digest === prev.baselineId)
          ? prev.baselineId
          : (profiles.find((p) => p.digest !== nextCand)?.digest ?? profiles[1].digest);
        return { baselineId: nextBase, candidateId: nextCand };
      }
      if (profiles.length === 1) {
        return { baselineId: "", candidateId: profiles[0].digest };
      }
      return { baselineId: "", candidateId: "" };
    });
  }, [profiles]);

  const handleCompare = async () => {
    if (!baselineId || !candidateId) return;
    const reqSeq = ++seqRef.current;
    setBusy(true);
    setError("");
    try {
      const response = await compareSiteProfiles(workspaceId, baselineId, candidateId);
      if (seqRef.current !== reqSeq) return;
      setResult(response);
    } catch (reason) {
      if (seqRef.current !== reqSeq) return;
      setError(errorMessage(reason));
    } finally {
      if (seqRef.current === reqSeq) {
        setBusy(false);
      }
    }
  };

  const canCompare =
    !busy && profiles.length >= 2 && Boolean(baselineId) && Boolean(candidateId) && baselineId !== candidateId;

  return (
    <details className="environment-card environment-compare">
      <summary>Confronto profili sito</summary>
      {profiles.length < 2 ? (
        <p className="environment-help">
          Servono almeno due profili ambiente per confrontare lo spostamento di sito.
        </p>
      ) : (
        <div className="environment-compare-body">
          <div className="environment-compare-controls">
            <label>
              Profilo base
              <select
                aria-label="Profilo base"
                value={baselineId}
                onChange={(event) => setBaselineId(event.target.value)}
                disabled={busy}
              >
                {profiles.map((profile) => (
                  <option key={profile.digest} value={profile.digest}>
                    {profile.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Profilo candidato
              <select
                aria-label="Profilo candidato"
                value={candidateId}
                onChange={(event) => setCandidateId(event.target.value)}
                disabled={busy}
              >
                {profiles.map((profile) => (
                  <option key={profile.digest} value={profile.digest}>
                    {profile.name}
                  </option>
                ))}
              </select>
            </label>
            <button type="button" disabled={!canCompare} onClick={() => void handleCompare()}>
              {busy ? "Confronto..." : "Confronta profili"}
            </button>
          </div>
          {baselineId && candidateId && baselineId === candidateId && (
            <p className="environment-help">Seleziona due profili diversi per il confronto.</p>
          )}
          {error && (
            <p className="environment-error" role="alert">
              {error}
            </p>
          )}
          {result && (
            <div className="environment-compare-results">
              <p className="environment-compare-summary">{result.summary}</p>
              <div className="environment-compare-chain">
                {STAGE_LABELS.map(({ key, label }) => {
                  const stage = result.chain_status[key];
                  return (
                    <span
                      key={key}
                      className="environment-chain-badge"
                      data-status={stage?.status ?? "unknown"}
                      title={stage?.detail ?? ""}
                    >
                      {label}: {stage?.status ?? "unknown"}
                    </span>
                  );
                })}
              </div>
              {result.site_changes.length > 0 && (
                <div className="environment-compare-site-changes">
                  <h4>Variazioni sito</h4>
                  <ul>
                    {result.site_changes.map((change) => (
                      <li key={change.field}>
                        <strong>{change.field}</strong>: {String(change.baseline ?? "—")} →{" "}
                        {String(change.candidate ?? "—")}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {result.ranked_deltas.length > 0 && (
                <table className="environment-compare-table">
                  <thead>
                    <tr>
                      <th>Dominio</th>
                      <th>Metrica</th>
                      <th>Base</th>
                      <th>Candidato</th>
                      <th>Delta</th>
                      <th>Delta %</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.ranked_deltas.map((row) => (
                      <tr key={`${row.domain}:${row.metric}`}>
                        <td>{row.domain}</td>
                        <td>
                          {row.metric}
                          {row.unit ? ` (${row.unit})` : ""}
                        </td>
                        <td>{formatNumber(row.baseline)}</td>
                        <td>{formatNumber(row.candidate)}</td>
                        <td>{formatNumber(row.delta)}</td>
                        <td>
                          {row.relative_delta_pct !== null
                            ? `${row.relative_delta_pct >= 0 ? "+" : ""}${row.relative_delta_pct.toFixed(2)}%`
                            : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>
      )}
    </details>
  );
}
