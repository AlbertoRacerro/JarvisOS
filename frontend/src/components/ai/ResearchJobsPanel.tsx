import { useCallback, useEffect, useState } from "react";
import {
  acknowledgeResearchJobNotice,
  getResearchJob,
  listResearchJobs,
  submitResearchJob,
  type ResearchEvidenceBasis,
  type ResearchRetrievedScope,
  type ResearchJobDetail,
  type ResearchJobListResponse,
  type ResearchJobStatus,
} from "../../api/researchJobs";

const PAGE_SIZE = 10;
const POLL_MS = 4_000;

export const RESEARCH_BUTTON_LABEL = "Ricerche";

export function evidenceBasisLabel(basis: ResearchEvidenceBasis): string {
  if (basis === "full_text") return "Testo completo";
  if (basis === "partial_text") return "Pagine PDF lette";
  if (basis === "company_claim") return "Dichiarazione aziendale";
  if (basis === "stored_claim") return "Affermazione archiviata";
  if (basis === "metadata_only") return "Solo metadati";
  return "Solo abstract";
}

export function retrievedScopeLabel(scope: ResearchRetrievedScope): string {
  if (scope === "full_text") return "testo completo";
  if (scope === "page") return "pagina letta";
  if (scope === "metadata_abstract") return "abstract";
  if (scope === "stored_claim") return "affermazione archiviata";
  if (scope === "metadata_only") return "metadati";
  return scope;
}

export function researchStatusLabel(status: ResearchJobStatus): string {
  switch (status) {
    case "queued":
      return "In coda";
    case "running":
      return "In corso";
    case "completed":
      return "Completata";
    case "failed":
      return "Non riuscita";
    case "interrupted":
      return "Interrotta";
  }
}

export function ResearchJobsControls({
  workspaceId,
  threadId,
  initialQuestion,
}: Readonly<{
  workspaceId: string | null;
  threadId: string | null;
  initialQuestion?: string;
}>) {
  const [open, setOpen] = useState(false);
  const [listData, setListData] = useState<ResearchJobListResponse | null>(null);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [includePublic, setIncludePublic] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const [selectedJob, setSelectedJob] = useState<ResearchJobDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [acknowledging, setAcknowledging] = useState(false);

  const refresh = useCallback(() => {
    if (!workspaceId) {
      setListData(null);
      return;
    }
    setLoading(true);
    listResearchJobs(workspaceId, { limit: PAGE_SIZE, offset })
      .then((res) => {
        setListData(res);
        setError(null);
      })
      .catch(() => setError("Impossibile caricare l'elenco delle ricerche."))
      .finally(() => setLoading(false));
  }, [workspaceId, offset]);

  useEffect(() => {
    setOffset(0);
    setSelectedJob(null);
  }, [workspaceId]);

  useEffect(() => {
    refresh();
    if (!workspaceId) return;
    const timer = window.setInterval(refresh, POLL_MS);
    return () => window.clearInterval(timer);
  }, [refresh, workspaceId]);

  const openJob = useCallback((jobId: string) => {
    if (!workspaceId) return;
    setOpen(true);
    setDetailLoading(true);
    setError(null);
    getResearchJob(workspaceId, jobId)
      .then((detail) => setSelectedJob(detail))
      .catch(() => setError("Impossibile caricare il rapporto di ricerca."))
      .finally(() => setDetailLoading(false));
  }, [workspaceId]);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    const cleaned = (question.trim() || (initialQuestion ?? "").trim());
    if (!workspaceId || cleaned.length < 3 || submitting) return;
    setSubmitting(true);
    setError(null);
    submitResearchJob(workspaceId, {
      question: cleaned,
      thread_id: threadId,
      include_public_search: includePublic,
    })
      .then((created) => {
        setQuestion("");
        setSelectedJob(created);
        refresh();
      })
      .catch(() => setError("Impossibile avviare la ricerca in secondo piano."))
      .finally(() => setSubmitting(false));
  };

  const handleAcknowledge = (jobId: string) => {
    if (!workspaceId || acknowledging) return;
    setAcknowledging(true);
    acknowledgeResearchJobNotice(workspaceId, jobId)
      .then(() => {
        refresh();
        if (selectedJob?.job_id === jobId) {
          openJob(jobId);
        }
      })
      .catch(() => setError("Impossibile confermare la presa visione."))
      .finally(() => setAcknowledging(false));
  };

  const unacked = listData?.unacknowledged_count ?? 0;
  const firstNotice = listData?.unacknowledged_notices[0] ?? null;

  return <div className="jarvis-research" data-testid="jarvis-research-controls">
    <div className="jarvis-research__bar">
      <button
        type="button"
        className="jarvis-link-button jarvis-research__toggle"
        aria-expanded={open}
        aria-controls="jarvis-research-drawer"
        disabled={!workspaceId}
        onClick={() => { setOpen((v) => !v); refresh(); }}
      >
        {RESEARCH_BUTTON_LABEL}{unacked > 0 ? ` (${unacked})` : ""}
      </button>
      {firstNotice ? (
        <button
          type="button"
          className="jarvis-research__notice-banner"
          role="status"
          data-testid="research-completion-notice"
          onClick={() => openJob(firstNotice.job_id)}
        >
          Avviso ricerca ({researchStatusLabel(firstNotice.status)}): {firstNotice.question.slice(0, 60)} — Apri rapporto
        </button>
      ) : null}
    </div>

    {open && workspaceId ? (
      <section id="jarvis-research-drawer" className="jarvis-research__drawer" aria-label="Ricerche in secondo piano">
        <header className="jarvis-research__drawer-header">
          <h3>{RESEARCH_BUTTON_LABEL}</h3>
          <button type="button" onClick={() => setOpen(false)}>Chiudi</button>
        </header>

        <form className="jarvis-research__form" onSubmit={handleSubmit}>
          <label>
            Domanda di ricerca in secondo piano
            <input
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Es. metodi di degassaggio e consumo energetico…"
              maxLength={1200}
              disabled={submitting}
            />
          </label>
          <div className="jarvis-research__form-actions">
            <label className="jarvis-sidecar__toggle">
              <input
                type="checkbox"
                checked={includePublic}
                onChange={(e) => setIncludePublic(e.target.checked)}
                disabled={submitting}
              />
              Includi ricerca pubblica (OpenAlex / Crossref / EPMC)
            </label>
            <button type="submit" disabled={submitting || (question.trim().length < 3 && (initialQuestion ?? "").trim().length < 3)}>
              {submitting ? "Avvio…" : "Avvia ricerca in secondo piano"}
            </button>
          </div>
        </form>

        {error ? <p className="jarvis-sidecar__error" role="alert">{error}</p> : null}

        {detailLoading ? <p>Caricamento rapporto di ricerca…</p>
          : selectedJob ? (
            <div className="jarvis-research__detail" data-testid="research-job-detail">
              <div className="jarvis-research__detail-actions">
                <button type="button" onClick={() => setSelectedJob(null)}>Torna all&apos;elenco</button>
                {selectedJob.status !== "queued" && selectedJob.status !== "running" && !selectedJob.acknowledged ? (
                  <button type="button" disabled={acknowledging} onClick={() => handleAcknowledge(selectedJob.job_id)}>
                    {acknowledging ? "Conferma…" : "Conferma presa visione"}
                  </button>
                ) : null}
              </div>
              <h4>{selectedJob.question}</h4>
              <p className="jarvis-research__meta" data-research-status={selectedJob.status}>
                Stato: <strong>{researchStatusLabel(selectedJob.status)}</strong>
                {selectedJob.thread_id ? ` · Conversazione ${selectedJob.thread_id}` : ""}
                {selectedJob.acknowledged ? " · Presa visione confermata" : ""}
              </p>
              {selectedJob.error ? <p className="jarvis-sidecar__error" role="alert">Errore: {selectedJob.error}</p> : null}
              {Object.entries(selectedJob.source_errors).length > 0 ? (
                <section aria-label="Errori delle fonti" className="jarvis-research__source-errors">
                  <h5>Fonti non disponibili</h5>
                  <ul>{Object.entries(selectedJob.source_errors).map(([source, reason]) => (
                    <li key={source}>{source}: {reason}</li>
                  ))}</ul>
                </section>
              ) : null}
              {selectedJob.coverage_limits.map((lim, index) => (
                <p key={`${index}-${lim}`} className="jarvis-research__meta">Limite di copertura: {lim}</p>
              ))}
              {selectedJob.brief ? (
                <div className="jarvis-research__brief">
                  <p className="jarvis-research__advisory" role="note">{selectedJob.brief.advisory_note}</p>
                  {selectedJob.brief.sections.map((section) => (
                    <section key={section.key} className="jarvis-research__section" data-section-key={section.key}>
                      <h5>{section.title} ({section.status === "supported" ? "supportata" : "non disponibile"})</h5>
                      <p>{section.summary}</p>
                      {section.items.length > 0 ? (
                        <><p>Candidati da verificare:</p>
                        <ul>
                          {section.items.map((item, idx) => (
                            <li key={`${item.evidence_id}-${idx}`}>
                              <p>{item.statement}</p>
                              {item.uncertainty ? <p className="jarvis-research__meta">{item.uncertainty}</p> : null}
                              <small>
                                Fonte: <strong>{item.source_title}</strong> ({item.source_ref})
                                {item.locator ? ` · ${item.locator}` : ""}
                                {" · "}
                                <span className="jarvis-research__basis">{evidenceBasisLabel(item.evidence_basis)}</span>
                                {" · "}recuperato: {retrievedScopeLabel(item.retrieved_scope)}
                                {" · "}metodo: {item.retrieval_method}
                                {item.company_name ? ` · azienda: ${item.company_name}` : ""}
                                {item.truncated ? " · testo troncato" : ""}
                              </small>
                            </li>
                          ))}
                        </ul></>
                      ) : null}
                    </section>
                  ))}
                </div>
              ) : selectedJob.status === "queued" || selectedJob.status === "running" ? (
                <p>Ricerca in esecuzione in secondo piano. Puoi continuare a lavorare.</p>
              ) : null}
            </div>
          ) : (
            <div className="jarvis-research__list">
              {loading && !listData ? <p>Caricamento ricerche…</p>
                : !listData || listData.items.length === 0 ? <p>Nessuna ricerca in secondo piano registrata.</p>
                : <>
                  <ul aria-label="Elenco ricerche in secondo piano">
                    {listData.items.map((item) => (
                      <li key={item.job_id} data-research-status={item.status}>
                        <button type="button" onClick={() => openJob(item.job_id)}>
                          <strong>{item.question}</strong>
                          <span>{researchStatusLabel(item.status)} · {item.summary}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                  <div className="jarvis-research__pager">
                    <span>{listData.offset + 1}–{listData.offset + listData.items.length} di {listData.total}</span>
                    <div>
                      <button type="button" disabled={listData.offset <= 0} onClick={() => setOffset(Math.max(0, listData.offset - PAGE_SIZE))}>Precedenti</button>
                      <button type="button" disabled={!listData.has_more} onClick={() => setOffset(listData.offset + PAGE_SIZE)}>Successive</button>
                    </div>
                  </div>
                </>}
            </div>
          )}
      </section>
    ) : null}
  </div>;
}
