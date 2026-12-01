import { useState } from "react";
import NumericInput from "../ui/NumericInput";
import { listParetoKpis, rankDesignVersions, type ParetoKpi, type ParetoRefusal, type ParetoResult } from "../../api/designProject";

type Row = { include: boolean; sense: "minimize" | "maximize"; weight: string };

/** Compare the project's versions on chosen KPIs: Pareto front and weighted ranking, computed by the backend. */
export function VersionPareto({ projectId }: { projectId: string }) {
  const [kpis, setKpis] = useState<ParetoKpi[] | null>(null);
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [result, setResult] = useState<ParetoResult | ParetoRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    try {
      const answer = await listParetoKpis(projectId);
      setKpis(answer.available_kpis); setError(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  };
  const rowOf = (name: string): Row => rows[name] ?? { include: false, sense: "minimize", weight: "1" };
  const patch = (name: string, change: Partial<Row>) => setRows((current) => ({ ...current, [name]: { ...rowOf(name), ...change } }));
  const chosen = (kpis ?? []).filter((kpi) => rowOf(kpi.name).include);

  const compute = async () => {
    if (chosen.some((kpi) => !Number.isFinite(Number(rowOf(kpi.name).weight)) || rowOf(kpi.name).weight.trim() === "")) {
      setError("Each weight must be a number, zero or more."); return;
    }
    setBusy(true); setError(null);
    try {
      const answer = await rankDesignVersions(projectId, chosen.map((kpi) => ({
        kpi: kpi.name, sense: rowOf(kpi.name).sense, weight: Number(rowOf(kpi.name).weight),
      })));
      setKpis(answer.available_kpis); setResult(answer);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
    finally { setBusy(false); }
  };
  const shown = result?.status === "ok" ? result : null;

  return <details className="design-project__pareto" onToggle={(event) => { if ((event.currentTarget as HTMLDetailsElement).open) void load(); }}>
    <summary>Confronta versioni</summary>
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
    <button type="button" disabled={busy || chosen.length === 0} onClick={() => void compute()}>Calcola fronte</button>
    {error ? <p role="alert" className="design-project__error">{error}</p> : null}
    {result?.status === "refused" ? <p role="status" className="design-project__pareto-message">{result.reason}</p> : null}
    {shown ? <>
      <p role="status" className="design-project__pareto-message">{shown.message}</p>
      <p className="design-project__pareto-note">Scores use the weights entered here; they are a ranking aid, not stored.</p>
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
