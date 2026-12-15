import { createContext, useCallback, useContext, useEffect, useState } from "react";
import {
  acknowledgeSimulationNotices,
  listSimulationReports,
  readActivity,
  readActivityDetail,
  readSimulationReport,
  type ActivityDetailRead,
  type ActivityRead,
  type ActivityRow,
  type SimulationCauseClass,
  type SimulationKind,
  type SimulationReportDetail,
  type SimulationReportListResponse,
  type SimulationReportSummary,
} from "../api/coding";

// Spec 298: one read-only panel for long-running work. It starts, stops and changes nothing.
// Spec 468: adds the workspace-scoped Rapporti view for overnight background simulations.
const POLL_OPEN_MS = 5_000;
const POLL_CLOSED_MS = 30_000;
const REPORTS_PAGE_SIZE = 20;
export const ACTIVITY_LABEL = "Attività";
export const REPORTS_TAB_LABEL = "Rapporti";
export const NO_DOWNLOADS = "nessun download registrato";

export type WorkspaceOption = Readonly<{ id: string; name: string }>;
export type WorkspaceShellContextValue = Readonly<{
  workspaceId: string | null;
  workspaces: readonly WorkspaceOption[];
  onWorkspaceChange?: (id: string) => void;
}>;

export const WorkspaceShellContext = createContext<WorkspaceShellContextValue>({
  workspaceId: null,
  workspaces: [],
});

function elapsed(row: ActivityRow, now: number): string {
  const start = row.started_at ? Date.parse(row.started_at) : NaN;
  if (Number.isNaN(start)) return "";
  const end = row.ended_at ? Date.parse(row.ended_at) : now;
  const minutes = Math.max(0, Math.round((end - start) / 60_000));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "non registrato";
  return iso.replace("T", " ").replace("Z", " UTC");
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "non registrato";
  if (typeof value === "boolean") return value ? "sì" : "no";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function ActivityRowView({ row, now, onOpen }: Readonly<{ row: ActivityRow; now: number; onOpen?: (row: ActivityRow) => void }>) {
  const running = row.state === "running";
  return <li className="activity-row" data-state={row.state}>
    <button type="button" className="activity-row__open" onClick={() => onOpen?.(row)}>
      <strong>{row.title}</strong>
      <span className="activity-row__meta">{row.runner} · {elapsed(row, now)} · {row.state_word}</span>
      {row.progress
        ? <progress value={row.progress.done} max={row.progress.total} aria-label="Avanzamento" />
        : running ? <span className="activity-spinner" role="status" aria-label="In corso, avanzamento non misurabile" /> : null}
      {row.step ? <span className="activity-row__step">{row.step}</span> : null}
      {row.outcome && row.outcome !== row.state_word ? <span className="activity-row__outcome">{row.outcome}</span> : null}
    </button>
  </li>;
}

export function ActivityView({ data, now, onOpen }: Readonly<{ data: ActivityRead; now: number; onOpen?: (row: ActivityRow) => void }>) {
  return <div className="activity-view">
    <p className="activity-quota" aria-label="Quota disponibile">
      {data.quota.state === "ok"
        ? data.quota.pools.map((pool) => `${pool.label} ${pool.percent_free === null ? "n/d" : `${pool.percent_free}% libero`}`).join(" · ")
        : "Quota non disponibile"}
    </p>
    {data.groups.filter((group) => group.state !== "ok").map((group) =>
      <p key={group.id} className="activity-group-down">{group.title}: non disponibile ({group.reason})</p>)}
    {data.rows.length === 0 ? <p>Nessuna attività in corso.</p>
      : <ul className="activity-list">{data.rows.map((row) => <ActivityRowView key={row.key} row={row} now={now} onOpen={onOpen} />)}</ul>}
    <section aria-label="Download">
      <h3>Download</h3>
      {data.downloads.length === 0 ? <p>{data.downloads_empty || NO_DOWNLOADS}</p>
        : <ul className="activity-list">{data.downloads.map((row) => <ActivityRowView key={row.key} row={row} now={now} />)}</ul>}
    </section>
  </div>;
}

export const CAUSE_CLASS_LABELS: Readonly<Record<SimulationCauseClass, string>> = {
  result: "Risultato",
  computation: "Errore di calcolo",
  user_stopped: "Fermata dall'utente",
  undetermined: "Causa non determinata",
  running: "In corso",
};

export function CauseClassBadge({ causeClass, reason }: Readonly<{ causeClass: SimulationCauseClass; reason: string }>) {
  return <span className="activity-report-cause" data-cause-class={causeClass} title={reason || undefined}>
    {CAUSE_CLASS_LABELS[causeClass] ?? CAUSE_CLASS_LABELS.undetermined}
  </span>;
}

export function ReportDetailView({
  report,
  loading,
  error,
  onBack,
}: Readonly<{
  report: SimulationReportDetail | null;
  loading: boolean;
  error: string | null;
  onBack: () => void;
}>) {
  return <section className="activity-report-detail" aria-label="Dettaglio rapporto">
    <button type="button" onClick={onBack}>Indietro</button>
    {loading ? <p>Caricamento rapporto…</p>
      : error ? <p role="alert">{error}</p>
      : !report ? <p>Rapporto non trovato.</p>
      : <>
        <h3>{report.kind_label} · {report.owner_label}</h3>
        <p className="activity-row__meta" data-report-state={report.state}>
          Stato: <strong>{report.state_label}</strong> · <CauseClassBadge causeClass={report.cause_class} reason={report.cause_reason} /> ({report.owner_state}) · ID: <code>{report.run_id}</code>
        </p>
        <p className="activity-row__meta">
          Avvio: {formatTimestamp(report.started_at)} · Fine: {report.is_running ? "in corso" : formatTimestamp(report.ended_at)}
        </p>
        {report.acknowledged_at ? <p className="activity-row__meta">Presa visione: {formatTimestamp(report.acknowledged_at)}</p> : null}
        {report.cause_reason ? <p className="activity-row__meta" data-cause-reason>{report.cause_reason}</p> : null}
        {report.explanation ? <p className="activity-report-explanation" role="note">{report.explanation}</p> : null}
        {report.error ? <p className="activity-report-error" role="alert">Errore: {report.error}</p> : null}

        <div className="activity-report-links">
          {report.links.map((link) => <a key={`${link.kind}:${link.target}`} href={link.target}>{link.label}</a>)}
        </div>

        <section aria-label="Parametri e ingressi registrati">
          <h4>Parametri e ingressi</h4>
          <p className="activity-row__meta">Stato ingressi: {report.inputs_status}</p>
          {report.inputs_note ? <p>{report.inputs_note}</p> : null}
          {Object.keys(report.inputs).length > 0 ? (
            <dl className="activity-report-kv">
              {Object.entries(report.inputs).map(([k, v]) => (
                <div key={k}><dt>{k}</dt><dd>{formatValue(v)}</dd></div>
              ))}
            </dl>
          ) : null}
        </section>

        <section aria-label="Risultati e validità">
          <h4>Risultati e validità</h4>
          <p className="activity-row__meta">Validità: <strong>{report.validity_label}</strong></p>
          {report.validity_reasons.map((reason) => <p key={reason} className="activity-row__meta">{reason}</p>)}
          <p className="activity-row__meta">Stato risultati: {report.outputs_status}</p>
          {report.outputs_note ? <p>{report.outputs_note}</p> : null}
          {Object.keys(report.outputs).length > 0 ? (
            <dl className="activity-report-kv">
              {Object.entries(report.outputs).map(([k, v]) => (
                <div key={k}><dt>{k}</dt><dd>{formatValue(v)}</dd></div>
              ))}
            </dl>
          ) : null}
        </section>

        <section aria-label="Log ed eventi">
          <h4>Log ed eventi ({report.logs.status})</h4>
          <p>{report.logs.note}</p>
          {report.logs.tail_lines.length > 0 ? <pre>{report.logs.tail_lines.join("\n")}</pre> : null}
        </section>
      </>}
  </section>;
}

export function ReportsView({
  workspaceId,
  workspaceName,
  workspaces,
  onSelectWorkspace,
  data,
  loading,
  error,
  kindFilter,
  onKindFilterChange,
  onPageChange,
  onAcknowledge,
  acknowledging,
  onOpenReport,
}: Readonly<{
  workspaceId: string | null;
  workspaceName: string | null;
  workspaces: readonly WorkspaceOption[];
  onSelectWorkspace?: (id: string) => void;
  data: SimulationReportListResponse | null;
  loading: boolean;
  error: string | null;
  kindFilter: SimulationKind | "";
  onKindFilterChange: (kind: SimulationKind | "") => void;
  onPageChange: (nextOffset: number) => void;
  onAcknowledge: () => void;
  acknowledging: boolean;
  onOpenReport: (row: SimulationReportSummary) => void;
}>) {
  if (!workspaceId) {
    return <div className="activity-reports" aria-label="Rapporti simulazioni">
      <p>Nessun workspace attivo. Seleziona un workspace per aprire i rapporti di simulazione.</p>
      {workspaces.length > 0 ? (
        <label className="activity-reports__ws-picker">
          Workspace
          <select aria-label="Seleziona workspace" value="" onChange={(e) => { if (e.target.value) onSelectWorkspace?.(e.target.value); }}>
            <option value="">Seleziona…</option>
            {workspaces.map((ws) => <option key={ws.id} value={ws.id}>{ws.name}</option>)}
          </select>
        </label>
      ) : <p className="activity-row__meta">Nessun workspace disponibile.</p>}
    </div>;
  }

  return <div className="activity-reports" aria-label="Rapporti simulazioni">
    <div className="activity-reports__header">
      <p className="activity-reports__workspace">
        Workspace: <strong>{data?.workspace_name || workspaceName || workspaceId}</strong>
      </p>
      <label>
        Tipo
        <select aria-label="Filtra tipo simulazione" value={kindFilter} onChange={(e) => onKindFilterChange(e.target.value as SimulationKind | "")}>
          <option value="">Tutte</option>
          <option value="cfd_pipe">CFD tubo</option>
          <option value="process_steady">Process stazionario</option>
          <option value="process_dynamic">Process dinamico</option>
        </select>
      </label>
    </div>

    {data && data.unacknowledged_count > 0 ? (
      <div className="activity-reports__notice" role="status" aria-live="polite">
        <p>
          <strong>{data.unacknowledged_count}</strong> {data.unacknowledged_count === 1 ? "esecuzione terminata" : "esecuzioni terminate"} dall&apos;ultima presa visione.
        </p>
        <button type="button" disabled={acknowledging} onClick={onAcknowledge}>
          {acknowledging ? "Conferma…" : "Conferma presa visione"}
        </button>
      </div>
    ) : null}

    {error ? <p role="alert">{error}</p> : null}
    {loading && !data ? <p>Caricamento rapporti…</p>
      : !data || data.items.length === 0 ? <p>Nessun rapporto di simulazione registrato per questo workspace.</p>
      : <>
        <ul className="activity-list" aria-label="Elenco rapporti simulazione">
          {data.items.map((item) => (
            <li key={item.key} className="activity-row activity-report-row" data-report-state={item.state}>
              <button type="button" className="activity-row__open" onClick={() => onOpenReport(item)}>
                <strong>{item.kind_label} · {item.owner_label}</strong>
                <span className="activity-row__meta">
                  {item.state_label} · <CauseClassBadge causeClass={item.cause_class} reason={item.cause_reason} /> · avvio {formatTimestamp(item.started_at)}
                  {item.ended_at ? ` · fine ${formatTimestamp(item.ended_at)}` : ""}
                </span>
                <span className="activity-row__step">{item.summary}</span>
              </button>
              <div className="activity-report-row__links">
                {item.links.slice(0, 1).map((link) => <a key={link.target} href={link.target}>{link.label}</a>)}
              </div>
            </li>
          ))}
        </ul>
        <div className="activity-reports__pager">
          <span className="activity-row__meta">
            {data.offset + 1}–{data.offset + data.items.length} di {data.total}
          </span>
          <div className="activity-reports__pager-buttons">
            <button type="button" disabled={data.offset <= 0} onClick={() => onPageChange(Math.max(0, data.offset - data.limit))}>Precedenti</button>
            <button type="button" disabled={!data.has_more} onClick={() => onPageChange(data.offset + data.limit)}>Successive</button>
          </div>
        </div>
      </>}
  </div>;
}

export default function ActivityControl() {
  const shell = useContext(WorkspaceShellContext);
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<string | null>(null);
  const effectiveWorkspaceId = shell.workspaceId || selectedWorkspaceId;
  const activeWorkspaceName = shell.workspaces.find((w) => w.id === effectiveWorkspaceId)?.name ?? null;

  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"activity" | "reports">("activity");
  const [data, setData] = useState<ActivityRead | null>(null);
  const [failed, setFailed] = useState(false);
  const [detail, setDetail] = useState<{ row: ActivityRow; read: ActivityDetailRead | null } | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const [reports, setReports] = useState<SimulationReportListResponse | null>(null);
  const [reportsLoading, setReportsLoading] = useState(false);
  const [reportsError, setReportsError] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<SimulationKind | "">("");
  const [offset, setOffset] = useState(0);
  const [acknowledging, setAcknowledging] = useState(false);
  const [reportDetail, setReportDetail] = useState<SimulationReportDetail | null>(null);
  const [reportDetailOpen, setReportDetailOpen] = useState(false);
  const [reportDetailLoading, setReportDetailLoading] = useState(false);
  const [reportDetailError, setReportDetailError] = useState<string | null>(null);

  const load = useCallback(() => {
    readActivity().then((next) => { setData(next); setFailed(false); setNow(Date.now()); }).catch(() => setFailed(true));
  }, []);

  const loadReports = useCallback(() => {
    if (!effectiveWorkspaceId) {
      setReports(null);
      return;
    }
    setReportsLoading(true);
    listSimulationReports(effectiveWorkspaceId, {
      limit: REPORTS_PAGE_SIZE,
      offset,
      kind: kindFilter || undefined,
    })
      .then((next) => {
        setReports(next);
        setReportsError(null);
      })
      .catch(() => setReportsError("Rapporti di simulazione non disponibili."))
      .finally(() => setReportsLoading(false));
  }, [effectiveWorkspaceId, offset, kindFilter]);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, open ? POLL_OPEN_MS : POLL_CLOSED_MS);
    return () => window.clearInterval(timer);
  }, [load, open]);

  useEffect(() => {
    loadReports();
    const timer = window.setInterval(loadReports, open && tab === "reports" ? POLL_OPEN_MS : POLL_CLOSED_MS);
    return () => window.clearInterval(timer);
  }, [loadReports, open, tab]);

  const openRow = (row: ActivityRow) => {
    setDetail({ row, read: null });
    readActivityDetail(row.key).then((read) => setDetail({ row, read })).catch(() => setDetail({ row, read: { state: "not_found", reason: null, title: null, label: null, lines: [] } }));
  };

  const openReport = (summary: SimulationReportSummary) => {
    if (!effectiveWorkspaceId) return;
    setReportDetailOpen(true);
    setReportDetail(null);
    setReportDetailError(null);
    setReportDetailLoading(true);
    readSimulationReport(effectiveWorkspaceId, summary.kind, summary.run_id)
      .then((next) => setReportDetail(next))
      .catch(() => setReportDetailError("Impossibile caricare il dettaglio del rapporto."))
      .finally(() => setReportDetailLoading(false));
  };

  const handleAcknowledge = () => {
    if (!effectiveWorkspaceId || acknowledging) return;
    setAcknowledging(true);
    acknowledgeSimulationNotices(effectiveWorkspaceId)
      .then(() => { loadReports(); })
      .catch(() => setReportsError("Impossibile confermare la presa visione."))
      .finally(() => setAcknowledging(false));
  };

  const selectWorkspace = (id: string) => {
    setSelectedWorkspaceId(id);
    setOffset(0);
    shell.onWorkspaceChange?.(id);
  };

  const count = data?.running ?? 0;
  const unacked = reports?.unacknowledged_count ?? 0;

  return <>
    <button type="button" className="activity-control" aria-expanded={open} aria-controls="activity-panel" onClick={() => setOpen((v) => !v)}>
      {ACTIVITY_LABEL}
      {count > 0 ? <span className="activity-count" aria-label={`${count} in corso`}>{count}</span> : null}
      {unacked > 0 ? <span className="activity-count activity-count--notice" aria-label={`${unacked} rapporti da vedere`}>{unacked}</span> : null}
    </button>
    {open ? <aside id="activity-panel" className="activity-panel" role="region" aria-label="Pannello attività">
      <header>
        <h2>{ACTIVITY_LABEL}</h2>
        <button type="button" onClick={() => { setOpen(false); setDetail(null); setReportDetailOpen(false); }}>Chiudi</button>
      </header>
      <div className="activity-tabs" role="tablist" aria-label="Sezioni attività">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "activity"}
          className={tab === "activity" ? "is-active" : ""}
          onClick={() => { setTab("activity"); setReportDetailOpen(false); }}
        >
          {ACTIVITY_LABEL}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "reports"}
          className={tab === "reports" ? "is-active" : ""}
          onClick={() => { setTab("reports"); setDetail(null); loadReports(); }}
        >
          {REPORTS_TAB_LABEL}{unacked > 0 ? ` (${unacked})` : ""}
        </button>
      </div>

      {tab === "activity" ? (
        detail ? <section className="activity-detail" aria-label="Dettaglio attività">
          <button type="button" onClick={() => setDetail(null)}>Indietro</button>
          <h3>{detail.row.title}</h3>
          {detail.read === null ? <p>Caricamento…</p>
            : detail.read.state === "refused" ? <p>Il registro contiene dati riservati e non viene mostrato.</p>
            : detail.read.lines.length === 0 ? <p>Nessuna riga di registro leggibile.</p>
            : <pre>{detail.read.lines.join("\n")}</pre>}
          {detail.row.links.map((link) => <a key={link.target} href={link.target}>{link.label}</a>)}
        </section>
          : data ? <ActivityView data={data} now={now} onOpen={openRow} /> : <p>{failed ? "Attività non disponibile." : "Caricamento…"}</p>
      ) : reportDetailOpen ? (
        <ReportDetailView
          report={reportDetail}
          loading={reportDetailLoading}
          error={reportDetailError}
          onBack={() => setReportDetailOpen(false)}
        />
      ) : (
        <ReportsView
          workspaceId={effectiveWorkspaceId}
          workspaceName={activeWorkspaceName}
          workspaces={shell.workspaces}
          onSelectWorkspace={selectWorkspace}
          data={reports}
          loading={reportsLoading}
          error={reportsError}
          kindFilter={kindFilter}
          onKindFilterChange={(k) => { setKindFilter(k); setOffset(0); }}
          onPageChange={setOffset}
          onAcknowledge={handleAcknowledge}
          acknowledging={acknowledging}
          onOpenReport={openReport}
        />
      )}
    </aside> : null}
  </>;
}
