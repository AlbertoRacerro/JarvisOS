import { useCallback, useEffect, useMemo, useState } from "react";

import {
  createBlockerCoverageLink,
  createBlockerMeasurement,
  createDesignBlocker,
  deleteBlockerCoverageLink,
  deleteBlockerMeasurement,
  getBlockerCoverageMap,
  suggestBlockerMeasurementsFromDynamic,
  undoBlockerCoverageWrite,
  updateBlockerMeasurement,
  updateDesignBlocker,
  type BlockerCoverageMapRead,
  type BlockerKpiEstimateRow,
  type BlockerMeasurementRead,
  type BlockerPriority,
  type BlockerStatus,
  type CoverageLevel,
  type DesignBlockerRead,
  type EvidenceKind,
  type KpiCategory,
  type RecommendedNextAction,
  type ResidualDoubtKind,
  type SuggestedMeasurementProposal,
} from "../../api/projectKnowledge";

type Props = Readonly<{
  workspaceId: string;
  readOnly?: boolean;
  reloadNonce?: number;
}>;

const PRIORITIES: readonly BlockerPriority[] = ["fundamental", "high", "normal"];
const STATUSES: readonly BlockerStatus[] = ["open", "settled_by_test"];
const KPI_CATEGORIES: readonly KpiCategory[] = [
  "productivity",
  "resistance_durability",
  "cost",
  "other",
];
const DOUBT_KINDS: readonly ResidualDoubtKind[] = [
  "none",
  "missing_data",
  "outside_validity",
  "unvalidated",
  "unmodeled_physics",
  "other",
];
const EVIDENCE_KINDS: readonly EvidenceKind[] = [
  "cfd_pipe_run",
  "dynamic_run",
  "steady_run",
  "quick_bounds",
  "literature_note",
];

function coverageLabel(level: CoverageLevel): string {
  switch (level) {
    case "uncovered":
      return "Non coperto";
    case "missing_data":
      return "Dati mancanti";
    case "partial":
      return "Parziale";
    case "covered":
      return "Coperto";
    case "settled_by_test":
      return "Chiuso da prova";
  }
}

function nextActionLabel(action: RecommendedNextAction): string {
  switch (action) {
    case "run_simulation":
      return "Esegui simulazione";
    case "supply_missing_data":
      return "Fornisci dati mancanti";
    case "attach_validation_case":
      return "Collega caso di validazione";
    case "plan_physical_measurement":
      return "Pianifica misura fisica";
    case "settled":
      return "Chiuso da prova";
  }
}

function kpiCategoryLabel(category: KpiCategory): string {
  switch (category) {
    case "productivity":
      return "Produttività";
    case "resistance_durability":
      return "Resistenza / durabilità";
    case "cost":
      return "Costo";
    case "other":
      return "Altro";
  }
}

function formatKpiEstimate(row: BlockerKpiEstimateRow): string {
  if (row.state === "missing") return "manca";
  const unit = row.unit ? ` ${row.unit}` : "";
  const valPart = row.estimate_value !== null ? `${row.estimate_value}${unit}` : "";
  const rangePart =
    row.estimate_min !== null || row.estimate_max !== null
      ? `[${row.estimate_min ?? "-∞"}, ${row.estimate_max ?? "+∞"}]${unit}`
      : "";
  if (valPart && rangePart) return `${valPart} (${rangePart})`;
  return valPart || rangePart || "manca";
}

function parseOptionalNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

export default function BlockerCoveragePanel({
  workspaceId,
  readOnly = false,
  reloadNonce = 0,
}: Props) {
  const [articleFilter, setArticleFilter] = useState<string>("");
  const [data, setData] = useState<BlockerCoverageMapRead | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Create blocker form
  const [newTitle, setNewTitle] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newTestArticle, setNewTestArticle] = useState("prototype");
  const [newPriority, setNewPriority] = useState<BlockerPriority>("fundamental");
  const [newVarId, setNewVarId] = useState("");
  const [newReqId, setNewReqId] = useState("");
  const [newKpiCategory, setNewKpiCategory] = useState<KpiCategory>("productivity");
  const [newKpiName, setNewKpiName] = useState("");
  const [newKpiValue, setNewKpiValue] = useState("");
  const [newKpiMin, setNewKpiMin] = useState("");
  const [newKpiMax, setNewKpiMax] = useState("");
  const [newKpiUnit, setNewKpiUnit] = useState("");
  const [newKpiSource, setNewKpiSource] = useState("");
  const [newDoubtKind, setNewDoubtKind] = useState<ResidualDoubtKind>("none");
  const [newDoubtNote, setNewDoubtNote] = useState("");

  // Edit blocker inline
  const [editingBlockerId, setEditingBlockerId] = useState<string | null>(null);
  const [editTitle, setEditTitle] = useState("");
  const [editArticle, setEditArticle] = useState("prototype");
  const [editPriority, setEditPriority] = useState<BlockerPriority>("normal");
  const [editStatus, setEditStatus] = useState<BlockerStatus>("open");
  const [editDoubtKind, setEditDoubtKind] = useState<ResidualDoubtKind>("none");
  const [editDoubtNote, setEditDoubtNote] = useState("");
  const [editKpiCategory, setEditKpiCategory] = useState<KpiCategory>("other");
  const [editKpiName, setEditKpiName] = useState("");
  const [editKpiValue, setEditKpiValue] = useState("");
  const [editKpiMin, setEditKpiMin] = useState("");
  const [editKpiMax, setEditKpiMax] = useState("");
  const [editKpiUnit, setEditKpiUnit] = useState("");

  // Per-blocker link evidence state
  const [linkDraftByBlocker, setLinkDraftByBlocker] = useState<
    Record<
      string,
      {
        evidence_kind: EvidenceKind;
        component_id: string;
        draft_id: string;
        run_id: string;
        validation_case_ref: string;
        summary_note: string;
      }
    >
  >({});

  // Per-blocker add measurement state
  const [measDraftByBlocker, setMeasDraftByBlocker] = useState<
    Record<
      string,
      {
        sensor_or_channel: string;
        measurement_point: string;
        duration_note: string;
        rationale: string;
      }
    >
  >({});

  // Measurement inline edit state
  const [editingMeasId, setEditingMeasId] = useState<string | null>(null);
  const [editMeasSensor, setEditMeasSensor] = useState("");
  const [editMeasPoint, setEditMeasPoint] = useState("");
  const [editMeasDuration, setEditMeasDuration] = useState("");
  const [editMeasRationale, setEditMeasRationale] = useState("");

  // Dynamic suggestion state per blocker
  const [dynDraftByBlocker, setDynDraftByBlocker] = useState<
    Record<string, { draft_id: string; job_ids_text: string }>
  >({});
  const [suggestionsByBlocker, setSuggestionsByBlocker] = useState<
    Record<
      string,
      {
        status: "ok" | "refused";
        message: string;
        proposals: SuggestedMeasurementProposal[];
      }
    >
  >({});

  const loadCoverage = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const next = await getBlockerCoverageMap(workspaceId, articleFilter || null);
      setData(next);
    } catch (cause: unknown) {
      setError(cause instanceof Error ? cause.message : "Errore lettura copertura blocchi");
    } finally {
      setLoading(false);
    }
  }, [workspaceId, articleFilter]);

  useEffect(() => {
    void loadCoverage();
  }, [loadCoverage, reloadNonce]);

  const runMutation = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await loadCoverage();
    } catch (cause: unknown) {
      setError(cause instanceof Error ? cause.message : "Operazione non riuscita");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateBlocker = async () => {
    if (!newTitle.trim() || !newTestArticle.trim()) return;
    const kpiValue = parseOptionalNumber(newKpiValue);
    const kpiMin = parseOptionalNumber(newKpiMin);
    const kpiMax = parseOptionalNumber(newKpiMax);
    if (Number.isNaN(kpiValue) || Number.isNaN(kpiMin) || Number.isNaN(kpiMax)) {
      setError("Inserire valori numerici validi per le stime KPI.");
      return;
    }
    await runMutation(async () => {
      await createDesignBlocker(workspaceId, {
        title: newTitle.trim(),
        description: newDescription.trim() || null,
        test_article: newTestArticle.trim(),
        priority: newPriority,
        linked_variable_id: newVarId || null,
        linked_requirement_id: newReqId || null,
        kpi_category: newKpiCategory,
        kpi_name: newKpiName.trim() || null,
        kpi_estimate_value: kpiValue,
        kpi_estimate_min: kpiMin,
        kpi_estimate_max: kpiMax,
        kpi_estimate_unit: newKpiUnit.trim() || null,
        kpi_estimate_source: newKpiSource.trim() || null,
        residual_doubt_kind: newDoubtKind,
        residual_doubt_note: newDoubtNote.trim() || null,
      });
      setNewTitle("");
      setNewDescription("");
      setNewKpiName("");
      setNewKpiValue("");
      setNewKpiMin("");
      setNewKpiMax("");
      setNewKpiUnit("");
      setNewKpiSource("");
      setNewDoubtNote("");
    });
  };

  const startEditBlocker = (b: DesignBlockerRead) => {
    setEditingBlockerId(b.id);
    setEditTitle(b.title);
    setEditArticle(b.test_article);
    setEditPriority(b.priority);
    setEditStatus(b.status);
    setEditDoubtKind(b.residual_doubt_kind);
    setEditDoubtNote(b.residual_doubt_note ?? "");
    setEditKpiCategory(b.kpi_category);
    setEditKpiName(b.kpi_name ?? "");
    setEditKpiValue(b.kpi_estimate_value !== null ? String(b.kpi_estimate_value) : "");
    setEditKpiMin(b.kpi_estimate_min !== null ? String(b.kpi_estimate_min) : "");
    setEditKpiMax(b.kpi_estimate_max !== null ? String(b.kpi_estimate_max) : "");
    setEditKpiUnit(b.kpi_estimate_unit ?? "");
  };

  const handleSaveBlocker = async (blockerId: string) => {
    if (!editTitle.trim() || !editArticle.trim()) return;
    const kpiValue = parseOptionalNumber(editKpiValue);
    const kpiMin = parseOptionalNumber(editKpiMin);
    const kpiMax = parseOptionalNumber(editKpiMax);
    if (Number.isNaN(kpiValue) || Number.isNaN(kpiMin) || Number.isNaN(kpiMax)) {
      setError("Inserire valori numerici validi per le stime KPI.");
      return;
    }
    await runMutation(async () => {
      await updateDesignBlocker(workspaceId, blockerId, {
        title: editTitle.trim(),
        test_article: editArticle.trim(),
        priority: editPriority,
        status: editStatus,
        residual_doubt_kind: editDoubtKind,
        residual_doubt_note: editDoubtNote.trim() || null,
        kpi_category: editKpiCategory,
        kpi_name: editKpiName.trim() || null,
        kpi_estimate_value: kpiValue,
        kpi_estimate_min: kpiMin,
        kpi_estimate_max: kpiMax,
        kpi_estimate_unit: editKpiUnit.trim() || null,
      });
      setEditingBlockerId(null);
    });
  };

  const getLinkDraft = (blockerId: string) =>
    linkDraftByBlocker[blockerId] ?? {
      evidence_kind: "cfd_pipe_run" as EvidenceKind,
      component_id: "",
      draft_id: "",
      run_id: "",
      validation_case_ref: "",
      summary_note: "",
    };

  const setLinkDraft = (
    blockerId: string,
    patch: Partial<{
      evidence_kind: EvidenceKind;
      component_id: string;
      draft_id: string;
      run_id: string;
      validation_case_ref: string;
      summary_note: string;
    }>
  ) => {
    setLinkDraftByBlocker((curr) => ({
      ...curr,
      [blockerId]: { ...getLinkDraft(blockerId), ...patch },
    }));
  };

  const getMeasDraft = (blockerId: string) =>
    measDraftByBlocker[blockerId] ?? {
      sensor_or_channel: "",
      measurement_point: "",
      duration_note: "",
      rationale: "",
    };

  const setMeasDraft = (
    blockerId: string,
    patch: Partial<{
      sensor_or_channel: string;
      measurement_point: string;
      duration_note: string;
      rationale: string;
    }>
  ) => {
    setMeasDraftByBlocker((curr) => ({
      ...curr,
      [blockerId]: { ...getMeasDraft(blockerId), ...patch },
    }));
  };

  const startEditMeasurement = (m: BlockerMeasurementRead) => {
    setEditingMeasId(m.id);
    setEditMeasSensor(m.sensor_or_channel);
    setEditMeasPoint(m.measurement_point ?? "");
    setEditMeasDuration(m.duration_note ?? "");
    setEditMeasRationale(m.rationale ?? "");
  };

  const dynamicRunsByDraft = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const item of data?.available_evidence ?? []) {
      if (item.evidence_kind === "dynamic_run" && item.draft_id && item.run_id) {
        const list = map.get(item.draft_id) ?? [];
        list.push(item.run_id);
        map.set(item.draft_id, list);
      }
    }
    return map;
  }, [data?.available_evidence]);

  const handleSuggestDynamic = async (blockerId: string) => {
    const cfg = dynDraftByBlocker[blockerId] ?? {
      draft_id: Array.from(dynamicRunsByDraft.keys())[0] ?? "",
      job_ids_text: "",
    };
    const draftId = cfg.draft_id.trim();
    const jobIds = cfg.job_ids_text
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const resolvedJobs = jobIds.length > 0 ? jobIds : dynamicRunsByDraft.get(draftId) ?? [];
    setBusy(true);
    setError(null);
    try {
      const resp = await suggestBlockerMeasurementsFromDynamic(workspaceId, blockerId, {
        draft_id: draftId,
        job_ids: resolvedJobs,
        persist: false,
      });
      setSuggestionsByBlocker((curr) => ({
        ...curr,
        [blockerId]: {
          status: resp.status,
          message:
            resp.status === "ok"
              ? resp.message || `Proposte ordinate (${resp.verdict ?? "ok"})`
              : `${resp.code ?? "REFUSED"}: ${resp.reason ?? "Impossibile suggerire misure"}`,
          proposals: resp.proposals,
        },
      }));
    } catch (cause: unknown) {
      setError(cause instanceof Error ? cause.message : "Suggerimento dinamico fallito");
    } finally {
      setBusy(false);
    }
  };

  if (loading && !data) {
    return <p role="status">Caricamento copertura blocchi…</p>;
  }

  return (
    <section className="blocker-coverage-panel" aria-label="Copertura blocchi">
      {error && (
        <div className="final-fusion__source-empty" role="alert">
          <strong>Errore copertura blocchi</strong>
          <span>{error}</span>
        </div>
      )}

      <div className="final-fusion__toolbar-line" role="group" aria-label="Filtro articolo di prova">
        <strong>Articolo di prova</strong>
        <button
          type="button"
          aria-pressed={articleFilter === ""}
          onClick={() => setArticleFilter("")}
        >
          Tutti
        </button>
        {(data?.test_articles ?? ["prototype", "pilot", "plant", "component"]).map((art) => (
          <button
            key={art}
            type="button"
            aria-pressed={articleFilter === art}
            onClick={() => setArticleFilter(art)}
          >
            {art}
          </button>
        ))}
      </div>

      <section className="final-fusion__source-list" aria-label="Blocchi di progetto">
        <div className="final-fusion__toolbar-line">
          <strong>Blocchi fondamentali e aperti</strong>
          <em>{data?.blockers.length ?? 0} attivi (meno coperto prima)</em>
        </div>
        {!data?.blockers.length ? (
          <p>Nessun blocco registrato per questo filtro.</p>
        ) : (
          <ul className="basis-change-list">
            {data.blockers.map((blocker) => {
              const linkDraft = getLinkDraft(blocker.id);
              const measDraft = getMeasDraft(blocker.id);
              const dynCfg = dynDraftByBlocker[blocker.id] ?? {
                draft_id: Array.from(dynamicRunsByDraft.keys())[0] ?? "",
                job_ids_text: "",
              };
              const dynResult = suggestionsByBlocker[blocker.id];
              const isEditing = editingBlockerId === blocker.id;
              return (
                <li
                  key={blocker.id}
                  data-blocker-id={blocker.id}
                  data-coverage-level={blocker.coverage_level}
                >
                  <div className="final-fusion__toolbar-line">
                    <div>
                      <strong>{blocker.title}</strong> · <span>{blocker.priority}</span> ·{" "}
                      <span>{blocker.test_article}</span>
                    </div>
                    <div className="final-fusion__toolbar-line">
                      <span className="blocker-coverage-badge">
                        {coverageLabel(blocker.coverage_level)}
                      </span>
                      {blocker.written_by === "assistant" && (
                        <span className="unvalidated-value-marker">
                          scritto dall'assistente
                        </span>
                      )}
                      {!readOnly &&
                        blocker.written_by === "assistant" &&
                        blocker.active_undo_token && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void runMutation(async () => {
                                await undoBlockerCoverageWrite(
                                  workspaceId,
                                  blocker.active_undo_token!
                                );
                              })
                            }
                          >
                            Annulla
                          </button>
                        )}
                      {!readOnly && (
                        <>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              isEditing
                                ? setEditingBlockerId(null)
                                : startEditBlocker(blocker)
                            }
                          >
                            {isEditing ? "Chiudi modifica" : "Modifica"}
                          </button>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() =>
                              void runMutation(async () => {
                                await updateDesignBlocker(workspaceId, blocker.id, {
                                  lifecycle_state: "retired",
                                });
                              })
                            }
                          >
                            Ritira
                          </button>
                        </>
                      )}
                    </div>
                  </div>

                  {blocker.description && <p>{blocker.description}</p>}
                  <div className="final-fusion__facts">
                    <span>Prossima azione: {nextActionLabel(blocker.recommended_next_action)}</span>
                    <span>
                      {" "}
                      · Dubbio residuo: {blocker.residual_doubt_kind}
                      {blocker.residual_doubt_kind === "missing_data" ? " (manca)" : ""}
                    </span>
                    {blocker.residual_doubt_note && <span> ({blocker.residual_doubt_note})</span>}
                    {blocker.linked_variable_name && (
                      <span> · Variabile: {blocker.linked_variable_name}</span>
                    )}
                    {blocker.linked_requirement_statement && (
                      <span> · Requisito: {blocker.linked_requirement_statement}</span>
                    )}
                  </div>

                  {isEditing && !readOnly && (
                    <div
                      className="final-fusion__source-list"
                      aria-label={`Modifica blocco ${blocker.title}`}
                    >
                      <div
                        className="final-fusion__toolbar-line"
                        style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
                      >
                        <label>
                          Titolo
                          <input
                            aria-label="Modifica titolo blocco"
                            value={editTitle}
                            onChange={(e) => setEditTitle(e.target.value)}
                          />
                        </label>
                        <label>
                          Articolo
                          <input
                            aria-label="Modifica articolo di prova"
                            value={editArticle}
                            onChange={(e) => setEditArticle(e.target.value)}
                          />
                        </label>
                        <label>
                          Priorità
                          <select
                            aria-label="Modifica priorità blocco"
                            value={editPriority}
                            onChange={(e) => setEditPriority(e.target.value as BlockerPriority)}
                          >
                            {PRIORITIES.map((p) => (
                              <option key={p} value={p}>
                                {p}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Stato
                          <select
                            aria-label="Modifica stato blocco"
                            value={editStatus}
                            onChange={(e) => setEditStatus(e.target.value as BlockerStatus)}
                          >
                            {STATUSES.map((s) => (
                              <option key={s} value={s}>
                                {s}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Dubbio residuo
                          <select
                            aria-label="Modifica dubbio residuo"
                            value={editDoubtKind}
                            onChange={(e) =>
                              setEditDoubtKind(e.target.value as ResidualDoubtKind)
                            }
                          >
                            {DOUBT_KINDS.map((d) => (
                              <option key={d} value={d}>
                                {d}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Nota dubbio
                          <input
                            aria-label="Modifica nota dubbio"
                            value={editDoubtNote}
                            onChange={(e) => setEditDoubtNote(e.target.value)}
                          />
                        </label>
                        <label>
                          Categoria KPI
                          <select
                            aria-label="Modifica categoria KPI"
                            value={editKpiCategory}
                            onChange={(e) => setEditKpiCategory(e.target.value as KpiCategory)}
                          >
                            {KPI_CATEGORIES.map((c) => (
                              <option key={c} value={c}>
                                {kpiCategoryLabel(c)}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Nome KPI
                          <input
                            aria-label="Modifica nome KPI"
                            value={editKpiName}
                            onChange={(e) => setEditKpiName(e.target.value)}
                          />
                        </label>
                        <label>
                          Valore KPI
                          <input
                            aria-label="Modifica valore KPI"
                            value={editKpiValue}
                            onChange={(e) => setEditKpiValue(e.target.value)}
                          />
                        </label>
                        <label>
                          Min KPI
                          <input
                            aria-label="Modifica min KPI"
                            value={editKpiMin}
                            onChange={(e) => setEditKpiMin(e.target.value)}
                          />
                        </label>
                        <label>
                          Max KPI
                          <input
                            aria-label="Modifica max KPI"
                            value={editKpiMax}
                            onChange={(e) => setEditKpiMax(e.target.value)}
                          />
                        </label>
                        <label>
                          Unità KPI
                          <input
                            aria-label="Modifica unità KPI"
                            value={editKpiUnit}
                            onChange={(e) => setEditKpiUnit(e.target.value)}
                          />
                        </label>
                        <button
                          type="button"
                          disabled={busy || !editTitle.trim()}
                          onClick={() => void handleSaveBlocker(blocker.id)}
                        >
                          Salva blocco
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="final-fusion__source-list">
                    <div className="final-fusion__toolbar-line">
                      <strong>Evidenze collegate</strong>
                      <em>{blocker.coverage_links.length}</em>
                    </div>
                    {blocker.coverage_links.length > 0 && (
                      <ul className="basis-change-list">
                        {blocker.coverage_links.map((link) => (
                          <li key={link.id} data-coverage-link-id={link.id}>
                            <div className="final-fusion__toolbar-line">
                              <span>
                                <strong>{link.evidence_kind}</strong> · affidabilità{" "}
                                <strong>{link.resolved.reliability}</strong>
                                {link.resolved.reliability === "missing_data" ||
                                link.resolved.reliability === "not_usable"
                                  ? " (manca)"
                                  : ""}
                                {link.validation_case_ref
                                  ? ` · validazione: ${link.validation_case_ref}`
                                  : ""}
                              </span>
                              <div>
                                {link.written_by === "assistant" && (
                                  <span className="unvalidated-value-marker">
                                    scritto dall'assistente
                                  </span>
                                )}
                                {!readOnly &&
                                  link.written_by === "assistant" &&
                                  link.active_undo_token && (
                                    <button
                                      type="button"
                                      disabled={busy}
                                      onClick={() =>
                                        void runMutation(async () => {
                                          await undoBlockerCoverageWrite(
                                            workspaceId,
                                            link.active_undo_token!
                                          );
                                        })
                                      }
                                    >
                                      Annulla
                                    </button>
                                  )}
                                {!readOnly && (
                                  <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() =>
                                      void runMutation(async () => {
                                        await deleteBlockerCoverageLink(
                                          workspaceId,
                                          blocker.id,
                                          link.id
                                        );
                                      })
                                    }
                                  >
                                    Scollega
                                  </button>
                                )}
                              </div>
                            </div>
                            <div className="final-fusion__facts">
                              <span>{link.resolved.detail}</span>
                              {link.resolved.coverage_status && (
                                <span> · manifest: {link.resolved.coverage_status}</span>
                              )}
                              {link.resolved.unmodeled.length > 0 && (
                                <span>
                                  {" "}
                                  · non modellati: {link.resolved.unmodeled.slice(0, 3).join(", ")}
                                </span>
                              )}
                              {link.resolved.binding_constraint && (
                                <span> · limite: {link.resolved.binding_constraint}</span>
                              )}
                              {link.summary_note && <span> · {link.summary_note}</span>}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}

                    {!readOnly && (
                      <div
                        className="final-fusion__toolbar-line"
                        style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
                      >
                        {(data?.available_evidence.length ?? 0) > 0 && (
                          <label>
                            Run esistente
                            <select
                              aria-label={`Run esistente per ${blocker.title}`}
                              value=""
                              onChange={(e) => {
                                const idx = Number(e.target.value);
                                const picked = data?.available_evidence[idx];
                                if (!picked) return;
                                setLinkDraft(blocker.id, {
                                  evidence_kind: picked.evidence_kind,
                                  component_id: picked.component_id ?? "",
                                  draft_id: picked.draft_id ?? "",
                                  run_id: picked.run_id ?? "",
                                });
                              }}
                            >
                              <option value="">Scegli run…</option>
                              {data?.available_evidence.map((ev, idx) => (
                                <option key={`${ev.evidence_kind}:${idx}`} value={String(idx)}>
                                  {ev.label}
                                </option>
                              ))}
                            </select>
                          </label>
                        )}
                        <label>
                          Tipo evidenza
                          <select
                            aria-label={`Tipo evidenza per ${blocker.title}`}
                            value={linkDraft.evidence_kind}
                            onChange={(e) =>
                              setLinkDraft(blocker.id, {
                                evidence_kind: e.target.value as EvidenceKind,
                              })
                            }
                          >
                            {EVIDENCE_KINDS.map((kind) => (
                              <option key={kind} value={kind}>
                                {kind}
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          Component ID
                          <input
                            aria-label={`Component ID per ${blocker.title}`}
                            value={linkDraft.component_id}
                            onChange={(e) =>
                              setLinkDraft(blocker.id, { component_id: e.target.value })
                            }
                            placeholder="opzionale"
                          />
                        </label>
                        <label>
                          Draft ID
                          <input
                            aria-label={`Draft ID per ${blocker.title}`}
                            value={linkDraft.draft_id}
                            onChange={(e) => setLinkDraft(blocker.id, { draft_id: e.target.value })}
                            placeholder="opzionale"
                          />
                        </label>
                        <label>
                          Run ID
                          <input
                            aria-label={`Run ID per ${blocker.title}`}
                            value={linkDraft.run_id}
                            onChange={(e) => setLinkDraft(blocker.id, { run_id: e.target.value })}
                            placeholder="opzionale"
                          />
                        </label>
                        <label>
                          Rif. validazione
                          <input
                            aria-label={`Riferimento validazione per ${blocker.title}`}
                            value={linkDraft.validation_case_ref}
                            onChange={(e) =>
                              setLinkDraft(blocker.id, { validation_case_ref: e.target.value })
                            }
                            placeholder="es. bench-case-1"
                          />
                        </label>
                        <label>
                          Nota evidenza
                          <input
                            aria-label={`Nota evidenza per ${blocker.title}`}
                            value={linkDraft.summary_note}
                            onChange={(e) =>
                              setLinkDraft(blocker.id, { summary_note: e.target.value })
                            }
                            placeholder="nota"
                          />
                        </label>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void runMutation(async () => {
                              await createBlockerCoverageLink(workspaceId, blocker.id, {
                                evidence_kind: linkDraft.evidence_kind,
                                component_id: linkDraft.component_id.trim() || null,
                                draft_id: linkDraft.draft_id.trim() || null,
                                run_id: linkDraft.run_id.trim() || null,
                                validation_case_ref: linkDraft.validation_case_ref.trim() || null,
                                summary_note: linkDraft.summary_note.trim() || null,
                              });
                              setLinkDraft(blocker.id, {
                                component_id: "",
                                draft_id: "",
                                run_id: "",
                                validation_case_ref: "",
                                summary_note: "",
                              });
                            })
                          }
                        >
                          Collega evidenza
                        </button>
                      </div>
                    )}
                  </div>

                  <div className="final-fusion__source-list">
                    <div className="final-fusion__toolbar-line">
                      <strong>Misure fisiche proposte</strong>
                      <em>{blocker.measurements.length}</em>
                    </div>
                    {blocker.measurements.length > 0 && (
                      <ul className="basis-change-list">
                        {blocker.measurements.map((meas) => {
                          const isEditingMeas = editingMeasId === meas.id;
                          return (
                            <li key={meas.id} data-measurement-id={meas.id}>
                              <div className="final-fusion__toolbar-line">
                                <span>
                                  <strong>{meas.sensor_or_channel}</strong>
                                  {meas.measurement_point ? ` · punto: ${meas.measurement_point}` : ""}
                                  {meas.duration_note ? ` · durata: ${meas.duration_note}` : ""}
                                  {meas.discriminating_score !== null
                                    ? ` · score: ${meas.discriminating_score.toFixed(2)}σ`
                                    : ""}
                                </span>
                                <div>
                                  {meas.written_by === "assistant" && (
                                    <span className="unvalidated-value-marker">
                                      scritto dall'assistente
                                    </span>
                                  )}
                                  {!readOnly &&
                                    meas.written_by === "assistant" &&
                                    meas.active_undo_token && (
                                      <button
                                        type="button"
                                        disabled={busy}
                                        onClick={() =>
                                          void runMutation(async () => {
                                            await undoBlockerCoverageWrite(
                                              workspaceId,
                                              meas.active_undo_token!
                                            );
                                          })
                                        }
                                      >
                                        Annulla
                                      </button>
                                    )}
                                  {!readOnly && (
                                    <>
                                      <button
                                        type="button"
                                        disabled={busy}
                                        onClick={() =>
                                          isEditingMeas
                                            ? setEditingMeasId(null)
                                            : startEditMeasurement(meas)
                                        }
                                      >
                                        {isEditingMeas ? "Chiudi" : "Modifica misura"}
                                      </button>
                                      <button
                                        type="button"
                                        disabled={busy}
                                        onClick={() =>
                                          void runMutation(async () => {
                                            await deleteBlockerMeasurement(
                                              workspaceId,
                                              blocker.id,
                                              meas.id
                                            );
                                          })
                                        }
                                      >
                                        Elimina misura
                                      </button>
                                    </>
                                  )}
                                </div>
                              </div>
                              {meas.rationale && (
                                <div className="final-fusion__facts">{meas.rationale}</div>
                              )}
                              {isEditingMeas && !readOnly && (
                                <div
                                  className="final-fusion__toolbar-line"
                                  style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
                                >
                                  <input
                                    aria-label="Modifica sensore misura"
                                    value={editMeasSensor}
                                    onChange={(e) => setEditMeasSensor(e.target.value)}
                                  />
                                  <input
                                    aria-label="Modifica punto misura"
                                    value={editMeasPoint}
                                    onChange={(e) => setEditMeasPoint(e.target.value)}
                                    placeholder="Punto"
                                  />
                                  <input
                                    aria-label="Modifica durata misura"
                                    value={editMeasDuration}
                                    onChange={(e) => setEditMeasDuration(e.target.value)}
                                    placeholder="Durata"
                                  />
                                  <input
                                    aria-label="Modifica motivo misura"
                                    value={editMeasRationale}
                                    onChange={(e) => setEditMeasRationale(e.target.value)}
                                    placeholder="Motivo"
                                  />
                                  <button
                                    type="button"
                                    disabled={busy || !editMeasSensor.trim()}
                                    onClick={() =>
                                      void runMutation(async () => {
                                        await updateBlockerMeasurement(
                                          workspaceId,
                                          blocker.id,
                                          meas.id,
                                          {
                                            sensor_or_channel: editMeasSensor.trim(),
                                            measurement_point: editMeasPoint.trim() || null,
                                            duration_note: editMeasDuration.trim() || null,
                                            rationale: editMeasRationale.trim() || null,
                                          }
                                        );
                                        setEditingMeasId(null);
                                      })
                                    }
                                  >
                                    Salva misura
                                  </button>
                                </div>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    )}

                    {!readOnly && (
                      <>
                        <div
                          className="final-fusion__toolbar-line"
                          style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
                        >
                          <label>
                            Sensore / canale
                            <input
                              aria-label={`Sensore misura per ${blocker.title}`}
                              value={measDraft.sensor_or_channel}
                              onChange={(e) =>
                                setMeasDraft(blocker.id, { sensor_or_channel: e.target.value })
                              }
                              placeholder="es. Pressione differenziale"
                            />
                          </label>
                          <label>
                            Punto di misura
                            <input
                              aria-label={`Punto misura per ${blocker.title}`}
                              value={measDraft.measurement_point}
                              onChange={(e) =>
                                setMeasDraft(blocker.id, { measurement_point: e.target.value })
                              }
                              placeholder="es. Ingresso/uscita"
                            />
                          </label>
                          <label>
                            Durata
                            <input
                              aria-label={`Durata misura per ${blocker.title}`}
                              value={measDraft.duration_note}
                              onChange={(e) =>
                                setMeasDraft(blocker.id, { duration_note: e.target.value })
                              }
                              placeholder="es. 24 h"
                            />
                          </label>
                          <label>
                            Motivo
                            <input
                              aria-label={`Motivo misura per ${blocker.title}`}
                              value={measDraft.rationale}
                              onChange={(e) =>
                                setMeasDraft(blocker.id, { rationale: e.target.value })
                              }
                              placeholder="es. Separa ipotesi"
                            />
                          </label>
                          <button
                            type="button"
                            disabled={busy || !measDraft.sensor_or_channel.trim()}
                            onClick={() =>
                              void runMutation(async () => {
                                await createBlockerMeasurement(workspaceId, blocker.id, {
                                  sensor_or_channel: measDraft.sensor_or_channel.trim(),
                                  measurement_point: measDraft.measurement_point.trim() || null,
                                  duration_note: measDraft.duration_note.trim() || null,
                                  rationale: measDraft.rationale.trim() || null,
                                });
                                setMeasDraft(blocker.id, {
                                  sensor_or_channel: "",
                                  measurement_point: "",
                                  duration_note: "",
                                  rationale: "",
                                });
                              })
                            }
                          >
                            Aggiungi misura
                          </button>
                        </div>

                        <div
                          className="final-fusion__toolbar-line"
                          style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
                        >
                          <label>
                            Draft dinamico
                            <input
                              aria-label={`Draft dinamico per ${blocker.title}`}
                              value={dynCfg.draft_id}
                              onChange={(e) =>
                                setDynDraftByBlocker((curr) => ({
                                  ...curr,
                                  [blocker.id]: { ...dynCfg, draft_id: e.target.value },
                                }))
                              }
                              placeholder="draft_id"
                            />
                          </label>
                          <label>
                            Run dinamici (ID separati da virgola)
                            <input
                              aria-label={`Run dinamici per ${blocker.title}`}
                              value={dynCfg.job_ids_text}
                              onChange={(e) =>
                                setDynDraftByBlocker((curr) => ({
                                  ...curr,
                                  [blocker.id]: { ...dynCfg, job_ids_text: e.target.value },
                                }))
                              }
                              placeholder="job1, job2"
                            />
                          </label>
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void handleSuggestDynamic(blocker.id)}
                          >
                            Suggerisci da run dinamici
                          </button>
                        </div>

                        {dynResult && (
                          <div className="final-fusion__facts">
                            <strong>{dynResult.message}</strong>
                            {dynResult.proposals.length > 0 && (
                              <ul className="basis-change-list">
                                {dynResult.proposals.slice(0, 3).map((prop, idx) => (
                                  <li key={`${prop.sensor_or_channel}:${idx}`}>
                                    <span>
                                      {prop.sensor_or_channel} @ {prop.measurement_point} (
                                      {prop.discriminating_score.toFixed(2)}σ)
                                    </span>
                                    <button
                                      type="button"
                                      disabled={busy}
                                      onClick={() =>
                                        void runMutation(async () => {
                                          await createBlockerMeasurement(workspaceId, blocker.id, {
                                            sensor_or_channel: prop.sensor_or_channel,
                                            measurement_point: prop.measurement_point,
                                            rationale: prop.rationale,
                                            discriminating_score: prop.discriminating_score,
                                            discriminating_job_ids: prop.discriminating_job_ids,
                                          });
                                        })
                                      }
                                    >
                                      Adotta misura
                                    </button>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </div>
                        )}
                      </>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="final-fusion__source-list" aria-label="Stime KPI per blocco">
        <div className="final-fusion__toolbar-line">
          <strong>Stime KPI (Produttività → Resistenza / durabilità → Costo)</strong>
          <em>{data?.kpis.length ?? 0} righe</em>
        </div>
        {!data?.kpis.length ? (
          <p>Nessuna stima KPI ancora registrata.</p>
        ) : (
          <table className="kpi-estimates-table">
            <thead>
              <tr>
                <th>Categoria</th>
                <th>KPI</th>
                <th>Stima / intervallo</th>
                <th>Fonte</th>
                <th>Dipendenze</th>
              </tr>
            </thead>
            <tbody>
              {data.kpis.map((row, idx) => (
                <tr
                  key={`${row.category}:${row.kpi_name}:${row.blocker_id ?? "pref"}:${idx}`}
                  data-kpi-category={row.category}
                  data-kpi-state={row.state}
                >
                  <td>{kpiCategoryLabel(row.category)}</td>
                  <td>{row.kpi_name}</td>
                  <td>{formatKpiEstimate(row)}</td>
                  <td>{row.source ?? "manca"}</td>
                  <td>
                    {row.blocker_title
                      ? `${row.blocker_title}${row.linked_variable_id ? ` · var:${row.linked_variable_id}` : ""}`
                      : "Preferenze KPI workspace"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {!readOnly && (
        <section className="final-fusion__source-list" aria-label="Aggiungi blocco">
          <div className="final-fusion__toolbar-line">
            <strong>Aggiungi blocco</strong>
          </div>
          <div
            className="final-fusion__toolbar-line"
            style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
          >
            <label>
              Titolo blocco
              <input
                aria-label="Titolo blocco"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder="es. Perdita di carico circuito"
              />
            </label>
            <label>
              Articolo di prova
              <input
                aria-label="Articolo di prova blocco"
                value={newTestArticle}
                onChange={(e) => setNewTestArticle(e.target.value)}
                list="test-article-presets"
                placeholder="prototype"
              />
              <datalist id="test-article-presets">
                <option value="prototype" />
                <option value="pilot" />
                <option value="plant" />
                <option value="component" />
              </datalist>
            </label>
            <label>
              Priorità
              <select
                aria-label="Priorità blocco"
                value={newPriority}
                onChange={(e) => setNewPriority(e.target.value as BlockerPriority)}
              >
                {PRIORITIES.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Dubbio residuo
              <select
                aria-label="Dubbio residuo blocco"
                value={newDoubtKind}
                onChange={(e) => setNewDoubtKind(e.target.value as ResidualDoubtKind)}
              >
                {DOUBT_KINDS.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Nota dubbio
              <input
                aria-label="Nota dubbio blocco"
                value={newDoubtNote}
                onChange={(e) => setNewDoubtNote(e.target.value)}
                placeholder="opzionale"
              />
            </label>
          </div>
          <div
            className="final-fusion__toolbar-line"
            style={{ flexWrap: "wrap", gap: "8px", justifyContent: "flex-start" }}
          >
            <label>
              Categoria KPI
              <select
                aria-label="Categoria KPI blocco"
                value={newKpiCategory}
                onChange={(e) => setNewKpiCategory(e.target.value as KpiCategory)}
              >
                {KPI_CATEGORIES.map((c) => (
                  <option key={c} value={c}>
                    {kpiCategoryLabel(c)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Nome KPI
              <input
                aria-label="Nome KPI blocco"
                value={newKpiName}
                onChange={(e) => setNewKpiName(e.target.value)}
                placeholder="es. Resa volumetrica"
              />
            </label>
            <label>
              Valore KPI
              <input
                aria-label="Valore KPI blocco"
                value={newKpiValue}
                onChange={(e) => setNewKpiValue(e.target.value)}
                placeholder="opzionale"
              />
            </label>
            <label>
              Min KPI
              <input
                aria-label="Min KPI blocco"
                value={newKpiMin}
                onChange={(e) => setNewKpiMin(e.target.value)}
                placeholder="min"
              />
            </label>
            <label>
              Max KPI
              <input
                aria-label="Max KPI blocco"
                value={newKpiMax}
                onChange={(e) => setNewKpiMax(e.target.value)}
                placeholder="max"
              />
            </label>
            <label>
              Unità KPI
              <input
                aria-label="Unità KPI blocco"
                value={newKpiUnit}
                onChange={(e) => setNewKpiUnit(e.target.value)}
                placeholder="es. g/L/d"
              />
            </label>
            <label>
              Fonte KPI
              <input
                aria-label="Fonte KPI blocco"
                value={newKpiSource}
                onChange={(e) => setNewKpiSource(e.target.value)}
                placeholder="es. calcolo"
              />
            </label>
            <label>
              Variabile collegata
              <select
                aria-label="Variabile collegata blocco"
                value={newVarId}
                onChange={(e) => setNewVarId(e.target.value)}
              >
                <option value="">Nessuna</option>
                {(data?.variables ?? []).map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Requisito collegato
              <select
                aria-label="Requisito collegato blocco"
                value={newReqId}
                onChange={(e) => setNewReqId(e.target.value)}
              >
                <option value="">Nessuno</option>
                {(data?.requirements ?? []).map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Descrizione
              <input
                aria-label="Descrizione blocco"
                value={newDescription}
                onChange={(e) => setNewDescription(e.target.value)}
                placeholder="Dettagli tecnici"
              />
            </label>
            <button
              type="button"
              disabled={busy || !newTitle.trim() || !newTestArticle.trim()}
              onClick={() => void handleCreateBlocker()}
            >
              Aggiungi blocco
            </button>
          </div>
        </section>
      )}
    </section>
  );
}
