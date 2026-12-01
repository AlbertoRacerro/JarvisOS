import { useCallback, useEffect, useRef, useState } from "react";
import NumericInput from "../ui/NumericInput";
import {
  getKpiPreferences,
  listParetoKpis,
  rankDesignVersions,
  restoreKpiPreferences,
  saveKpiPreferences,
  type KpiPreferenceRevision,
  type KpiPreferencesState,
  type ParetoKpi,
  type ParetoObjective,
  type ParetoRefusal,
  type ParetoResult,
} from "../../api/designProject";

type Row = { include: boolean; sense: "minimize" | "maximize"; weight: string };

function rowsFromPreferences(current: KpiPreferenceRevision | null): Record<string, Row> {
  if (!current) return {};
  const next: Record<string, Row> = {};
  for (const obj of current.objectives) {
    next[obj.kpi] = { include: true, sense: obj.sense, weight: String(obj.weight) };
  }
  return next;
}

/** Compare the project's versions on chosen KPIs: Pareto front and weighted ranking, computed by the backend. */
export function VersionPareto({ projectId }: { projectId: string }) {
  const [kpis, setKpis] = useState<ParetoKpi[] | null>(null);
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [prefs, setPrefs] = useState<KpiPreferencesState | null>(null);
  const [result, setResult] = useState<ParetoResult | ParetoRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (applyStoredRows = true) => {
    try {
      const [answer, prefState] = await Promise.all([listParetoKpis(projectId), getKpiPreferences(projectId)]);
      setKpis(answer.available_kpis);
      setPrefs(prefState);
      if (applyStoredRows && prefState.current) setRows(rowsFromPreferences(prefState.current));
      setError(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  }, [projectId]);

  const computeSeqRef = useRef(0);

  useEffect(() => {
    computeSeqRef.current += 1;
    setBusy(false); setKpis(null); setRows({}); setPrefs(null); setResult(null); setError(null);
    void load(true);
  }, [load]);

  useEffect(() => {
    const onWorkspaceAction = (event: Event) => {
      const detail = (event as CustomEvent<{ workspaceId?: string; surface?: string }>).detail;
      if (detail?.workspaceId === projectId && detail?.surface === "versions") {
        computeSeqRef.current += 1;
        setBusy(false);
        setResult(null);
        void load(true);
      }
    };
    window.addEventListener("jarvis:workspace-action", onWorkspaceAction);
    return () => window.removeEventListener("jarvis:workspace-action", onWorkspaceAction);
  }, [load, projectId]);

  const rowOf = (name: string): Row => rows[name] ?? { include: false, sense: "minimize", weight: "1" };
  const patch = (name: string, change: Partial<Row>) => setRows((current) => ({ ...current, [name]: { ...rowOf(name), ...change } }));
  const chosen = (kpis ?? []).filter((kpi) => rowOf(kpi.name).include);

  const selectedObjectives = (): ParetoObjective[] | null => {
    if (chosen.some((kpi) => !Number.isFinite(Number(rowOf(kpi.name).weight)) || rowOf(kpi.name).weight.trim() === "" || Number(rowOf(kpi.name).weight) < 0)) {
      setError("Each weight must be a number, zero or more.");
      return null;
    }
    return chosen.map((kpi) => ({
      kpi: kpi.name, sense: rowOf(kpi.name).sense, weight: Number(rowOf(kpi.name).weight),
    }));
  };

  // Rows equal to the saved set are sent as "use saved preferences", so the result names the stored revision.
  const sameAsSaved = (objectives: ParetoObjective[]): boolean => {
    const saved = prefs?.current?.objectives;
    if (!saved || saved.length !== objectives.length) return false;
    return saved.every((item) => objectives.some((o) => o.kpi === item.kpi && o.sense === item.sense && o.weight === item.weight));
  };

  const compute = async () => {
    const objectives = chosen.length > 0 ? selectedObjectives() : null;
    if (chosen.length > 0 && !objectives) return;
    const seq = ++computeSeqRef.current;
    setBusy(true); setError(null);
    try {
      const answer = await rankDesignVersions(projectId, objectives && sameAsSaved(objectives) ? null : objectives);
      if (seq !== computeSeqRef.current) return;
      setKpis(answer.available_kpis); setResult(answer);
    } catch (reason) {
      if (seq === computeSeqRef.current) setError(reason instanceof Error ? reason.message : String(reason));
    }
    finally {
      if (seq === computeSeqRef.current) setBusy(false);
    }
  };

  const savePreferences = async () => {
    const objectives = selectedObjectives();
    if (!objectives || objectives.length === 0) return;
    computeSeqRef.current += 1;
    setBusy(true); setError(null);
    try {
      const next = await saveKpiPreferences(projectId, objectives);
      setPrefs(next);
      setRows(rowsFromPreferences(next.current));
      setResult(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };

  const restoreRevision = async (revision: number) => {
    computeSeqRef.current += 1;
    setBusy(true); setError(null);
    try {
      const next = await restoreKpiPreferences(projectId, revision);
      setPrefs(next);
      setRows(rowsFromPreferences(next.current));
      setResult(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };

  const shown = result?.status === "ok" ? result : null;
  const originLabel = (origin: "user" | "chat") => (origin === "chat" ? "chat" : "utente");

  return <details className="design-project__pareto" onToggle={(event) => { if ((event.currentTarget as HTMLDetailsElement).open) void load(false); }}>
    <summary>Confronta versioni</summary>
    {prefs?.current ? <p className="design-project__pareto-note" role="status">
      Pesi salvati: rev {prefs.current.revision} ({originLabel(prefs.current.origin)}, {prefs.current.created_at.slice(0, 10)})
    </p> : prefs ? <p className="design-project__pareto-note">Nessuna preferenza KPI salvata.</p> : null}
    {kpis === null ? <p className="design-empty">Loading KPIs…</p>
      : kpis.length === 0 ? <p className="design-empty">No version has a stored KPI yet; run a simulation first.</p>
        : <table className="design-project__pareto-kpis" aria-label="KPIs to compare">
          <thead><tr><th>Include</th><th>KPI</th><th>Goal</th><th>Weight</th></tr></thead>
          <tbody>{kpis.map((kpi) => {
            const row = rowOf(kpi.name);
            return <tr key={kpi.name} data-kpi={kpi.name}>
              <td><input type="checkbox" aria-label={`Include ${kpi.name}`} checked={row.include} onChange={(event) => patch(kpi.name, { include: event.target.checked })} /></td>
              <td>{kpi.name} <span className="design-project__pareto-unit">{kpi.unit}</span></td>
              <td><select aria-label={`Goal for ${kpi.name}`} value={row.sense} onChange={(event) => patch(kpi.name, { sense: event.target.value as Row["sense"] })}>
                <option value="minimize">Minimise</option><option value="maximize">Maximise</option></select></td>
              <td><NumericInput min={0} aria-label={`Weight for ${kpi.name}`} value={row.weight} onValueChange={(text) => patch(kpi.name, { weight: text })} /></td>
            </tr>;
          })}</tbody>
        </table>}
    <div className="design-project__pareto-actions">
      <button type="button" disabled={busy || (chosen.length === 0 && !prefs?.current)} onClick={() => void compute()}>Calcola fronte</button>
      <button type="button" disabled={busy || chosen.length === 0} onClick={() => void savePreferences()}>Salva come preferenze</button>
    </div>
    {prefs && prefs.history.length > 0 ? <details className="design-project__pareto-history">
      <summary>Cronologia pesi</summary>
      <ul aria-label="Cronologia pesi">
        {prefs.history.map((item) => <li key={item.revision}>
          <strong>rev {item.revision}</strong> ({originLabel(item.origin)}, {item.created_at.slice(0, 10)}) · {item.change_summary}
          {item.restored_from_revision !== null ? ` (ripristinata da rev ${item.restored_from_revision})` : ""}
          {" "}
          <button type="button" disabled={busy || item.revision === prefs.current?.revision} onClick={() => void restoreRevision(item.revision)}>Ripristina</button>
        </li>)}
      </ul>
    </details> : null}
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    {result?.status === "refused" ? <p role="status" className="design-project__pareto-message">{result.reason}</p> : null}
    {shown ? <>
      <p role="status" className="design-project__pareto-message">{shown.message}</p>
      <p className="design-project__pareto-note">{shown.weights_source.kind === "stored"
        ? `Scores use your saved weights (rev ${shown.weights_source.revision}); they are a ranking aid.`
        : "Scores use the weights in this request; they are a ranking aid."}</p>
      <table className="design-project__pareto-table" aria-label="Version comparison">
        <thead><tr><th>Version</th><th>Front</th><th>Score</th>{shown.objectives.map((o) => <th key={o.kpi}>{o.kpi} ({shown.units[o.kpi]})</th>)}</tr></thead>
        <tbody>{shown.ranking.map((row) => <tr key={row.id}>
          <td>{row.label}</td>
          <td>{row.on_front ? "On front" : `Dominated by ${row.dominated_by.map((d) => d.label).join(", ")}`}</td>
          <td>{row.score.toFixed(2)}</td>
          {shown.objectives.map((o) => <td key={o.kpi}>{Number(row.values[o.kpi].toPrecision(6))}</td>)}
        </tr>)}</tbody>
      </table>
      {shown.incomplete.length ? <ul className="design-project__pareto-incomplete" aria-label="Versions without a comparable KPI">
        {shown.incomplete.map((item) => <li key={item.id}>{item.label}: {item.missing.map((m) => m.reason === "missing" ? `no ${m.kpi}` : `${m.kpi} in ${m.unit} instead of ${m.expected_unit}`).join("; ")}</li>)}
      </ul> : null}
    </> : null}
  </details>;
}
