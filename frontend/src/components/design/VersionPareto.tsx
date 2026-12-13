import { useCallback, useEffect, useRef, useState } from "react";
import NumericInput from "../ui/NumericInput";
import {
  compareVersionsByPrimaryKpi,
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
  type PrimaryKpiEntry,
  type PrimaryKpiRefusal,
  type PrimaryKpiResponse,
  type PrimaryKpiVersionRow,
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

function formatNumber(value: number): string {
  return Number(value.toPrecision(6)).toString();
}

function formatConditions(conditions: Record<string, unknown> | undefined): string {
  if (!conditions) return "";
  const entries = Object.entries(conditions);
  if (entries.length === 0) return "";
  return entries.map(([k, v]) => `${k}=${String(v)}`).join(", ");
}

function ProvenanceDetail({ entry }: { entry: PrimaryKpiEntry | undefined }) {
  if (!entry) return <span className="design-project__pareto-note">provenienza non disponibile</span>;
  const prov = entry.provenance;
  const condText = formatConditions(entry.conditions);
  if (prov?.source_reference_label) {
    return (
      <div className="design-project__primary-provenance">
        <span className="design-project__badge-warn">{prov.source_reference_label}</span>
        {entry.status ? <span> · {entry.status}</span> : null}
        {prov.created_at ? <span> · {prov.created_at.slice(0, 19).replace("T", " ")}</span> : null}
        {condText ? <div>Condizioni: {condText}</div> : null}
      </div>
    );
  }
  const refParts: string[] = [];
  if (prov?.run_id) refParts.push(`run:${prov.run_id.slice(0, 8)}`);
  if (prov?.batch_id) refParts.push(`batch:${prov.batch_id.slice(0, 8)}`);
  if (prov?.job_id) refParts.push(`job:${prov.job_id.slice(0, 8)}`);
  if (prov?.scenario_id) refParts.push(`scenario:${prov.scenario_id}`);
  const digest = prov?.source_payload_digest ?? prov?.manifest_digest;
  if (digest) refParts.push(`digest:${digest.slice(0, 10)}`);
  return (
    <div className="design-project__primary-provenance">
      <span>{entry.status ?? "—"}</span>
      {prov?.created_at ? <span> · {prov.created_at.slice(0, 19).replace("T", " ")}</span> : null}
      {refParts.length > 0 ? <div title={digest ?? undefined}>{refParts.join(" · ")}</div> : null}
      {condText ? <div>Condizioni: {condText}</div> : null}
    </div>
  );
}

function CostCell({ row }: { row: PrimaryKpiVersionRow }) {
  const { cost } = row;
  if (!cost.available && cost.cost_per_kg_dry_weight === null) {
    return (
      <div className="design-project__cost-cell">
        <span className="design-project__badge-warn">Non disponibile</span>
        {cost.missing_drivers.length > 0 ? (
          <div className="design-project__pareto-note">{cost.missing_drivers[0]}</div>
        ) : null}
      </div>
    );
  }
  return (
    <div className="design-project__cost-cell">
      <div>
        {cost.cost_per_kg_dry_weight !== null ? (
          <strong>
            {formatNumber(cost.cost_per_kg_dry_weight)} {cost.unit ?? ""}
          </strong>
        ) : (
          <span className="design-project__badge-warn">Driver mancanti</span>
        )}
        {" "}
        <span className={cost.is_complete ? "design-project__badge-ok" : "design-project__badge-warn"}>
          {cost.is_complete ? "Completo" : "Incompleto"}
        </span>
      </div>
      {cost.missing_drivers.length > 0 ? (
        <div className="design-project__pareto-note">{cost.missing_drivers.join("; ")}</div>
      ) : null}
      <details className="design-project__cost-detail">
        <summary>Dettaglio costi</summary>
        <div>
          {cost.annualized_cost !== null ? (
            <div>
              Costo annualizzato: {formatNumber(cost.annualized_cost)} {cost.annualized_unit ?? ""}
            </div>
          ) : null}
          {cost.effective_annual_cost !== null ? (
            <div>
              Costo annuo effettivo: {formatNumber(cost.effective_annual_cost)} {cost.annualized_unit ?? ""}
            </div>
          ) : null}
          {cost.annual_dry_kg !== null ? <div>Produzione annua: {formatNumber(cost.annual_dry_kg)} kg/yr</div> : null}
        </div>
      </details>
    </div>
  );
}

/** Compare the project's versions by an engineer-selected primary KPI with Spec 484 cost alongside, plus secondary Pareto analysis. */
export function VersionPareto({ projectId }: { projectId: string }) {
  const [selectedKpiId, setSelectedKpiId] = useState<string>("");
  const [primarySense, setPrimarySense] = useState<"maximize" | "minimize">("maximize");
  const [referenceUnit, setReferenceUnit] = useState<string>("");
  const [primaryData, setPrimaryData] = useState<PrimaryKpiResponse | PrimaryKpiRefusal | null>(null);
  const [primaryBusy, setPrimaryBusy] = useState(false);
  const [primaryError, setPrimaryError] = useState<string | null>(null);

  const [kpis, setKpis] = useState<ParetoKpi[] | null>(null);
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [prefs, setPrefs] = useState<KpiPreferencesState | null>(null);
  const [result, setResult] = useState<ParetoResult | ParetoRefusal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const primarySeqRef = useRef(0);
  const computeSeqRef = useRef(0);

  const loadPrimary = useCallback(
    async (kpiId: string, sense: "maximize" | "minimize", refUnit: string) => {
      const seq = ++primarySeqRef.current;
      setPrimaryBusy(true);
      setPrimaryError(null);
      try {
        const answer = await compareVersionsByPrimaryKpi(projectId, {
          primary_kpi: kpiId || null,
          sense: kpiId ? sense : null,
          reference_unit: refUnit || null,
        });
        if (seq !== primarySeqRef.current) return;
        setPrimaryData(answer);
      } catch (reason) {
        if (seq === primarySeqRef.current) {
          setPrimaryError(reason instanceof Error ? reason.message : String(reason));
        }
      } finally {
        if (seq === primarySeqRef.current) setPrimaryBusy(false);
      }
    },
    [projectId],
  );

  const load = useCallback(async (applyStoredRows = true) => {
    try {
      const [answer, prefState] = await Promise.all([listParetoKpis(projectId), getKpiPreferences(projectId)]);
      setKpis(answer.available_kpis);
      setPrefs(prefState);
      if (applyStoredRows && prefState.current) setRows(rowsFromPreferences(prefState.current));
      setError(null);
    } catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
  }, [projectId]);

  useEffect(() => {
    primarySeqRef.current += 1;
    computeSeqRef.current += 1;
    setSelectedKpiId("");
    setPrimarySense("maximize");
    setReferenceUnit("");
    setPrimaryData(null);
    setPrimaryBusy(false);
    setPrimaryError(null);
    setBusy(false); setKpis(null); setRows({}); setPrefs(null); setResult(null); setError(null);
    void load(true);
    void loadPrimary("", "maximize", "");
  }, [load, loadPrimary]);

  useEffect(() => {
    const onWorkspaceAction = (event: Event) => {
      const detail = (event as CustomEvent<{ workspaceId?: string; surface?: string }>).detail;
      if (detail?.workspaceId === projectId && detail?.surface === "versions") {
        computeSeqRef.current += 1;
        setBusy(false);
        setResult(null);
        void load(true);
        void loadPrimary(selectedKpiId, primarySense, referenceUnit);
      }
    };
    window.addEventListener("jarvis:workspace-action", onWorkspaceAction);
    return () => window.removeEventListener("jarvis:workspace-action", onWorkspaceAction);
  }, [load, loadPrimary, primarySense, projectId, referenceUnit, selectedKpiId]);

  const onPrimaryKpiChange = (nextKpiId: string) => {
    setSelectedKpiId(nextKpiId);
    setReferenceUnit("");
    void loadPrimary(nextKpiId, primarySense, "");
  };

  const onPrimarySenseChange = (nextSense: "maximize" | "minimize") => {
    setPrimarySense(nextSense);
    if (selectedKpiId) {
      void loadPrimary(selectedKpiId, nextSense, referenceUnit);
    }
  };

  const onReferenceUnitChange = (nextUnit: string) => {
    setReferenceUnit(nextUnit);
    if (selectedKpiId) {
      void loadPrimary(selectedKpiId, primarySense, nextUnit);
    }
  };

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
  const primaryOk = primaryData && primaryData.status === "ok" ? primaryData : null;
  const availableKpis = primaryData?.available_kpis ?? [];
  const showUnitSelect =
    primaryData &&
    primaryData.status !== "refused" &&
    (primaryData.status === "unit_selection_required" || primaryData.available_units.length > 1);

  return (
    <details className="design-project__pareto" onToggle={(event) => {
      if ((event.currentTarget as HTMLDetailsElement).open) {
        void load(false);
        void loadPrimary(selectedKpiId, primarySense, referenceUnit);
      }
    }}>
      <summary>Confronta versioni</summary>

      <section className="design-project__primary-comparison" aria-label="Confronto per KPI principale">
        <div className="design-project__primary-controls">
          <label htmlFor={`primary-kpi-select-${projectId}`}>KPI principale</label>
          <select
            id={`primary-kpi-select-${projectId}`}
            aria-label="KPI principale"
            disabled={primaryBusy}
            value={selectedKpiId}
            onChange={(event) => onPrimaryKpiChange(event.target.value)}
          >
            <option value="">— Seleziona KPI principale —</option>
            {availableKpis.map((kpi) => (
              <option key={kpi.kpi_id} value={kpi.kpi_id}>
                {kpi.output_name} ({kpi.source === "process_dynamic" ? "processo dinamico" : "simulazione"}
                {kpi.quantity && kpi.quantity !== kpi.output_name ? ` · ${kpi.quantity}` : ""}) [{kpi.units.join(", ")}]
              </option>
            ))}
          </select>

          <label htmlFor={`primary-sense-select-${projectId}`}>Senso</label>
          <select
            id={`primary-sense-select-${projectId}`}
            aria-label="Senso KPI principale"
            disabled={primaryBusy}
            value={primarySense}
            onChange={(event) => onPrimarySenseChange(event.target.value as "maximize" | "minimize")}
          >
            <option value="maximize">Massimizza</option>
            <option value="minimize">Minimizza</option>
          </select>

          {showUnitSelect ? (
            <>
              <label htmlFor={`primary-unit-select-${projectId}`}>Unità di riferimento</label>
              <select
                id={`primary-unit-select-${projectId}`}
                aria-label="Unità di riferimento"
                disabled={primaryBusy}
                value={referenceUnit}
                onChange={(event) => onReferenceUnitChange(event.target.value)}
              >
                <option value="">— Seleziona unità —</option>
                {primaryData.available_units.map((u) => (
                  <option key={u} value={u}>
                    {u}
                  </option>
                ))}
              </select>
            </>
          ) : null}
        </div>

        {primaryError ? (
          <p role="alert" className="design-project__error">
            {primaryError}
          </p>
        ) : null}

        {primaryData?.status === "refused" ? (
          <p role="status" className="design-project__pareto-message">
            {primaryData.reason}
          </p>
        ) : null}

        {primaryData?.status === "selection_required" ? (
          <p role="status" className="design-project__pareto-message">
            {availableKpis.length === 0
              ? "Nessun risultato fisico disponibile nelle versioni; esegui una simulazione prima di confrontare."
              : primaryData.message}
          </p>
        ) : null}

        {primaryData?.status === "unit_selection_required" ? (
          <p role="status" className="design-project__pareto-message">
            {primaryData.message}
          </p>
        ) : null}

        {primaryOk ? (
          <>
            <p role="status" className="design-project__pareto-message">
              {primaryOk.message}
            </p>
            {primaryOk.multiple_currencies ? (
              <p className="design-project__pareto-note">
                Valute diverse presenti ({primaryOk.currencies.join(", ")}): ogni costo è mostrato nella propria valuta senza delta tra valute.
              </p>
            ) : null}

            <table className="design-project__primary-table" aria-label="Confronto versioni per KPI principale">
              <thead>
                <tr>
                  <th>#</th>
                  <th>Versione</th>
                  <th className="design-project__primary-kpi-col">
                    KPI principale: {primaryOk.selected_kpi?.output_name}
                    {primaryOk.reference_unit ? ` (${primaryOk.reference_unit})` : ""}
                  </th>
                  <th>Stato e provenienza</th>
                  <th>Costo / kg secco (Spec 484)</th>
                  {primaryOk.other_kpis.map((other) => (
                    <th key={other.kpi_id}>
                      {other.output_name} ({other.units.join(", ")})
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {primaryOk.comparable.map((row) => (
                  <tr key={row.id} data-version-id={row.id}>
                    <td>{row.rank}</td>
                    <td>{row.label}</td>
                    <td className="design-project__primary-kpi-col">
                      <strong>{row.primary?.value !== null && row.primary?.value !== undefined ? formatNumber(row.primary.value) : "—"}</strong>
                      {row.primary?.unit ? ` ${row.primary.unit}` : ""}
                    </td>
                    <td>
                      <ProvenanceDetail entry={row.primary} />
                    </td>
                    <td>
                      <CostCell row={row} />
                    </td>
                    {primaryOk.other_kpis.map((other) => {
                      const otherEntry = row.results[other.kpi_id];
                      return (
                        <td key={other.kpi_id}>
                          {otherEntry ? (
                            <span>
                              {otherEntry.value !== null ? formatNumber(otherEntry.value) : otherEntry.value_text ?? "—"}
                              {otherEntry.unit ? ` ${otherEntry.unit}` : ""}
                              {otherEntry.status && otherEntry.status !== "passed" && otherEntry.status !== "succeeded"
                                ? ` (${otherEntry.status})`
                                : ""}
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>

            {primaryOk.non_comparable.length > 0 ? (
              <div className="design-project__non-comparable" aria-label="Versioni non confrontabili">
                <h4>Versioni non confrontabili</h4>
                <table className="design-project__primary-table">
                  <thead>
                    <tr>
                      <th>Versione</th>
                      <th>Valore / testo</th>
                      <th>Motivo</th>
                      <th>Stato e provenienza</th>
                      <th>Costo / kg secco (Spec 484)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {primaryOk.non_comparable.map((row) => (
                      <tr key={row.id} data-version-id={row.id} data-non-comparable={row.non_comparable_reason ?? "unknown"}>
                        <td>{row.label}</td>
                        <td>
                          {row.primary?.value_text != null ? (
                            <span>
                              {row.primary.value_text}
                              {row.primary.unit ? ` ${row.primary.unit}` : ""}
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td>{row.non_comparable_detail}</td>
                        <td>
                          <ProvenanceDetail entry={row.primary} />
                        </td>
                        <td>
                          <CostCell row={row} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </>
        ) : null}
      </section>

      <details className="design-project__pareto-secondary">
        <summary>Analisi Pareto e pesi (secondaria)</summary>
        <p className="design-project__pareto-note">
          Analisi multi-obiettivo secondaria: il punteggio pesato è uno strumento ausiliario e non modifica l'ordine del KPI principale.
        </p>
        {prefs?.current ? (
          <p className="design-project__pareto-note" role="status">
            Pesi salvati: rev {prefs.current.revision} ({originLabel(prefs.current.origin)}, {prefs.current.created_at.slice(0, 10)})
          </p>
        ) : prefs ? (
          <p className="design-project__pareto-note">Nessuna preferenza KPI salvata.</p>
        ) : null}
        {kpis === null ? (
          <p className="design-empty">Loading KPIs…</p>
        ) : kpis.length === 0 ? (
          <p className="design-empty">No version has a stored KPI yet; run a simulation first.</p>
        ) : (
          <table className="design-project__pareto-kpis" aria-label="KPIs to compare">
            <thead>
              <tr>
                <th>Include</th>
                <th>KPI</th>
                <th>Goal</th>
                <th>Weight</th>
              </tr>
            </thead>
            <tbody>
              {kpis.map((kpi) => {
                const row = rowOf(kpi.name);
                return (
                  <tr key={kpi.name} data-kpi={kpi.name}>
                    <td><input type="checkbox" aria-label={`Include ${kpi.name}`} checked={row.include} onChange={(event) => patch(kpi.name, { include: event.target.checked })} /></td>
                    <td>{kpi.name} <span className="design-project__pareto-unit">{kpi.unit}</span></td>
                    <td><select aria-label={`Goal for ${kpi.name}`} value={row.sense} onChange={(event) => patch(kpi.name, { sense: event.target.value as Row["sense"] })}><option value="minimize">Minimise</option><option value="maximize">Maximise</option></select></td>
                    <td><NumericInput min={0} aria-label={`Weight for ${kpi.name}`} value={row.weight} onValueChange={(text) => patch(kpi.name, { weight: text })} /></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
        <div className="design-project__pareto-actions">
          <button type="button" disabled={busy || (chosen.length === 0 && !prefs?.current)} onClick={() => void compute()}>Calcola fronte</button>
          <button type="button" disabled={busy || chosen.length === 0} onClick={() => void savePreferences()}>Salva come preferenze</button>
        </div>
        {prefs && prefs.history.length > 0 ? (
          <details className="design-project__pareto-history">
            <summary>Cronologia pesi</summary>
            <ul aria-label="Cronologia pesi">
              {prefs.history.map((item) => (
                <li key={item.revision}>
                  <strong>rev {item.revision}</strong> ({originLabel(item.origin)}, {item.created_at.slice(0, 10)}) · {item.change_summary}
                  {item.restored_from_revision !== null ? ` (ripristinata da rev ${item.restored_from_revision})` : ""}
                  {" "}
                  <button type="button" disabled={busy || item.revision === prefs.current?.revision} onClick={() => void restoreRevision(item.revision)}>Ripristina</button>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
        {error ? (
          <p role="alert" className="design-project__error">
            {error}
          </p>
        ) : null}
        {result?.status === "refused" ? (
          <p role="status" className="design-project__pareto-message">
            {result.reason}
          </p>
        ) : null}
        {shown ? (
          <>
            <p role="status" className="design-project__pareto-message">
              {shown.message}
            </p>
            <p className="design-project__pareto-note">
              {shown.weights_source.kind === "stored"
                ? `Scores use your saved weights (rev ${shown.weights_source.revision}); they are a ranking aid.`
                : "Scores use the weights in this request; they are a ranking aid."}
            </p>
            <table className="design-project__pareto-table" aria-label="Version comparison">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Front</th>
                  <th>Score</th>
                  {shown.objectives.map((o) => (
                    <th key={o.kpi}>
                      {o.kpi} ({shown.units[o.kpi]})
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shown.ranking.map((row) => (
                  <tr key={row.id}>
                    <td>{row.label}</td>
                    <td>{row.on_front ? "On front" : `Dominated by ${row.dominated_by.map((d) => d.label).join(", ")}`}</td>
                    <td>{row.score.toFixed(2)}</td>
                    {shown.objectives.map((o) => (
                      <td key={o.kpi}>{Number(row.values[o.kpi].toPrecision(6))}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            {shown.incomplete.length ? (
              <ul className="design-project__pareto-incomplete" aria-label="Versions without a comparable KPI">
                {shown.incomplete.map((item) => (
                  <li key={item.id}>
                    {item.label}:{" "}
                    {item.missing
                      .map((m) =>
                        m.reason === "missing" ? `no ${m.kpi}` : `${m.kpi} in ${m.unit} instead of ${m.expected_unit}`,
                      )
                      .join("; ")}
                  </li>
                ))}
              </ul>
            ) : null}
          </>
        ) : null}
      </details>
    </details>
  );
}
