import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import {
  readDesignDatasheet,
  type DatasheetComponentSheet,
  type DatasheetResultFamily,
  type DatasheetSourceValue,
  type DesignDatasheet,
  type ReducedModelStatus,
} from "../../api/designProject";
import type { RequirementCheck } from "../../api/designRequirements";
import { StudioApiError } from "../../api/studio";
import {
  MISSING_DATA_TEXT,
  datasheetFilename,
  datasheetToJson,
  datasheetToMarkdown,
  formatConvergedFlag,
  formatDatasheetUnit,
  formatDatasheetValue,
  formatProvenance,
  formatStaleFlag,
  formatTimestamp,
  normalizeFrozenNumber,
  summarizeRunRecord,
} from "./designDatasheetExport";
import {
  AUTO_HOLD_LABEL,
  CATEGORY_LABEL,
  CHANGED_STATUS_LABEL,
  IMPACT_LABEL,
  formatGovNumber,
  formatRelDelta,
  verdictLabel,
} from "./governanceLogic";
import "./designDatasheet.css";

function triggerDownload(filename: string, content: string, mimeType: string): void {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function errorMessage(cause: unknown): string {
  if (cause instanceof StudioApiError && !cause.message.startsWith("Request failed")) {
    return cause.message;
  }
  if (cause instanceof Error && cause.message) {
    return cause.message;
  }
  return "Impossibile caricare la scheda tecnica.";
}

function SourceValuesTable({
  title,
  values,
}: Readonly<{
  title: string;
  values: DatasheetSourceValue[];
}>) {
  return (
    <div>
      <h4>{title}</h4>
      {values.length === 0 ? (
        <p className="design-datasheet__missing">{MISSING_DATA_TEXT}</p>
      ) : (
        <div className="design-datasheet__table-wrap">
          <table className="design-datasheet__table">
            <thead>
              <tr>
                <th>Chiave</th>
                <th>Etichetta</th>
                <th>Valore</th>
                <th>Unità</th>
                <th>Stato</th>
                <th>Obsolescenza</th>
                <th>Convergenza</th>
                <th>Provenienza</th>
                <th>Motivi</th>
              </tr>
            </thead>
            <tbody>
              {values.map((item, idx) => (
                <tr key={`${item.source_kind}:${item.key}:${item.source_id ?? idx}`}>
                  <td>{item.key}</td>
                  <td>{item.label}</td>
                  <td>{formatDatasheetValue(item.value, item.status)}</td>
                  <td>{formatDatasheetUnit(item.unit)}</td>
                  <td>
                    <span
                      className="design-datasheet__badge"
                      data-tone={
                        item.status === "unreadable"
                          ? "danger"
                          : item.status === "missing"
                            ? "warning"
                            : "success"
                      }
                    >
                      {item.status}
                    </span>
                  </td>
                  <td>{formatStaleFlag(item.stale)}</td>
                  <td>{formatConvergedFlag(item.converged)}</td>
                  <td>{formatProvenance(item)}</td>
                  <td>{item.reasons.length > 0 ? item.reasons.join("; ") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function RequirementsTable({
  title,
  requirements,
  emptyLabel,
}: Readonly<{
  title: string;
  requirements: RequirementCheck[];
  emptyLabel: string;
}>) {
  return (
    <div>
      <h4>{title}</h4>
      {requirements.length === 0 ? (
        <p className="design-datasheet__meta">{emptyLabel}</p>
      ) : (
        <div className="design-datasheet__table-wrap">
          <table className="design-datasheet__table">
            <thead>
              <tr>
                <th>Requisito</th>
                <th>Origine</th>
                <th>Valore</th>
                <th>Limite</th>
                <th>Margine config.</th>
                <th>Margine residuo</th>
                <th>Verdetto</th>
                <th>Obsolescenza</th>
                <th>Timestamp</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {requirements.map((req) => (
                <tr key={req.id}>
                  <td>
                    {req.label} ({req.key})
                  </td>
                  <td>
                    {req.source} / {req.where}
                  </td>
                  <td>{req.value === null || req.value === undefined ? MISSING_DATA_TEXT : String(req.value)}</td>
                  <td>
                    {req.operator} {req.limit} {formatDatasheetUnit(req.unit)}
                  </td>
                  <td>{req.margin_percent}%</td>
                  <td>
                    {req.room_percent === null || req.room_percent === undefined
                      ? MISSING_DATA_TEXT
                      : `${req.room_percent}%`}
                  </td>
                  <td>{verdictLabel(req.verdict)}</td>
                  <td>{formatStaleFlag(req.stale)}</td>
                  <td>{formatTimestamp(req.calculated_at)}</td>
                  <td>{[req.reason, req.caution].filter(Boolean).join("; ") || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ResultFamilyBlock({
  title,
  family,
}: Readonly<{
  title: string;
  family: DatasheetResultFamily;
}>) {
  return (
    <div>
      <h4>{title}</h4>
      <ul className="design-datasheet__list">
        <li>
          Stato: <strong>{family.status}</strong>
          {family.message ? ` (${family.message})` : ""}
        </li>
        <li>Ultima esecuzione (latest_run): {summarizeRunRecord(family.latest_run)}</li>
        <li>Ultimo risultato disponibile (latest_result): {summarizeRunRecord(family.latest_result)}</li>
      </ul>
    </div>
  );
}

function ReducedModelsBlock({
  status,
  models,
}: Readonly<{
  status: string;
  models: ReducedModelStatus[];
}>) {
  return (
    <div>
      <h4>Modelli ridotti (stato: {status})</h4>
      {models.length === 0 ? (
        <p className="design-datasheet__missing">
          {status === "unreadable" ? "fonte non leggibile" : MISSING_DATA_TEXT}
        </p>
      ) : (
        <ul className="design-datasheet__list">
          {models.map((model) => (
            <li key={`${model.model_version_id}:${model.node}`}>
              <strong>{model.model_version_id}</strong> · stato: {model.status} · fedeltà: {model.fidelity} · digest:{" "}
              {model.geometry_digest ?? MISSING_DATA_TEXT} (corrente:{" "}
              {model.current_geometry_digest ?? MISSING_DATA_TEXT}) · pin processo:{" "}
              {model.process_unit_pinned ? "sì" : "no"} · segmenti: {model.segments.length}
              {model.obsolete_reasons.length > 0
                ? ` · motivi obsolescenza: ${model.obsolete_reasons.join("; ")}`
                : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ComponentSection({ compSheet }: Readonly<{ compSheet: DatasheetComponentSheet }>) {
  const c = compSheet.component;
  return (
    <section className="design-datasheet__section" aria-label={`Componente ${c.name}`}>
      <h3>
        Componente: {c.name} ({c.id})
      </h3>
      <div className="design-datasheet__kv">
        <span>Revisione: {c.revision}</span>
        <span>Parent ID: {c.parent_id ?? MISSING_DATA_TEXT}</span>
        <span>Source draft ID: {c.source_draft_id ?? MISSING_DATA_TEXT}</span>
        <span>Source unit ID: {c.source_unit_id ?? MISSING_DATA_TEXT}</span>
        <span>Geometry candidate ID: {c.geometry_candidate_id ?? MISSING_DATA_TEXT}</span>
        <span>Geometry workspace ID: {c.geometry_workspace_id ?? MISSING_DATA_TEXT}</span>
      </div>
      {compSheet.unreadable.length > 0 ? (
        <p role="alert" className="design-datasheet__alert">
          Fonti non leggibili del componente: {compSheet.unreadable.join(", ")}
        </p>
      ) : null}
      <SourceValuesTable title="Parametri del componente" values={compSheet.parameters} />
      <SourceValuesTable title="Numeri del componente" values={compSheet.numbers} />
      <RequirementsTable
        title="Requisiti del componente"
        requirements={compSheet.requirements}
        emptyLabel="Nessun requisito attribuito direttamente al componente."
      />
      <ResultFamilyBlock title="Pipe CFD" family={compSheet.pipe_cfd} />
      <ResultFamilyBlock title="Generic CFD" family={compSheet.generic_cfd} />
      <ReducedModelsBlock status={compSheet.reduced_models_status} models={compSheet.reduced_models} />
    </section>
  );
}

export default function DesignDatasheetModal({
  projectId,
  versionId,
  selectedComponentId,
  selectedComponentName,
  onClose,
}: Readonly<{
  projectId: string;
  versionId: string;
  selectedComponentId: string | null;
  selectedComponentName: string | null;
  onClose: () => void;
}>) {
  const [scope, setScope] = useState<"version" | "component">(
    selectedComponentId ? "component" : "version",
  );
  const [sheet, setSheet] = useState<DesignDatasheet | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const requestSeqRef = useRef(0);

  const effectiveComponentId = scope === "component" && selectedComponentId ? selectedComponentId : null;

  useEffect(() => {
    if (!selectedComponentId && scope === "component") {
      setScope("version");
    }
  }, [selectedComponentId, scope]);

  const load = useCallback(async () => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    setSheet((prev) => {
      if (!prev) return null;
      const expectedScope = effectiveComponentId ? "component" : "version";
      if (prev.scope !== expectedScope || prev.component_id !== effectiveComponentId) {
        return null;
      }
      return prev;
    });
    try {
      const result = await readDesignDatasheet(projectId, versionId, effectiveComponentId);
      if (seq !== requestSeqRef.current) return;
      setSheet(result);
    } catch (cause) {
      if (seq !== requestSeqRef.current) return;
      setError(errorMessage(cause));
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [projectId, versionId, effectiveComponentId]);

  useEffect(() => {
    void load();
    return () => {
      requestSeqRef.current += 1;
    };
  }, [load]);

  useEffect(() => {
    document.body.classList.add("design-datasheet-open");
    dialogRef.current?.focus();
    return () => {
      document.body.classList.remove("design-datasheet-open");
    };
  }, []);

  const govUnreadable = Boolean(
    sheet?.governance.unreadable.some((item) => item.includes("governance") || item.includes("hold")),
  );

  return createPortal(
    <div
      className="design-datasheet-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="Scheda tecnica"
        tabIndex={-1}
        className="design-datasheet__modal"
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation();
            onClose();
          }
        }}
      >
        <header className="design-datasheet__header">
          <div className="design-datasheet__title-block">
            <h2>
              Scheda tecnica{" "}
              {scope === "component" && selectedComponentName
                ? `— ${selectedComponentName}`
                : "— Versione"}
            </h2>
            <div className="design-datasheet__meta">
              {sheet ? (
                <>
                  Ambito: <strong>{sheet.scope}</strong> · Letto alle (read_at):{" "}
                  <code>{formatTimestamp(sheet.read_at)}</code>
                </>
              ) : (
                "Acquisizione dati in corso…"
              )}
            </div>
          </div>

          <div className="design-datasheet__toolbar">
            <div className="design-datasheet__scope-group" role="group" aria-label="Ambito scheda tecnica">
              <button
                type="button"
                aria-pressed={scope === "version"}
                onClick={() => setScope("version")}
              >
                Versione
              </button>
              <button
                type="button"
                aria-pressed={scope === "component"}
                disabled={!selectedComponentId}
                title={
                  selectedComponentId
                    ? `Scheda del componente ${selectedComponentName ?? selectedComponentId}`
                    : "Seleziona un componente per aprire la scheda componente"
                }
                onClick={() => {
                  if (selectedComponentId) setScope("component");
                }}
              >
                Componente
              </button>
            </div>

            <button
              type="button"
              className="design-datasheet__action"
              disabled={loading}
              onClick={() => void load()}
            >
              Aggiorna
            </button>
            <button
              type="button"
              className="design-datasheet__action"
              disabled={!sheet}
              onClick={() => window.print()}
            >
              Stampa
            </button>
            <button
              type="button"
              className="design-datasheet__action"
              disabled={!sheet}
              onClick={() => {
                if (sheet) {
                  triggerDownload(
                    datasheetFilename(sheet, "md"),
                    datasheetToMarkdown(sheet),
                    "text/markdown;charset=utf-8",
                  );
                }
              }}
            >
              Scarica Markdown (.md)
            </button>
            <button
              type="button"
              className="design-datasheet__action"
              disabled={!sheet}
              onClick={() => {
                if (sheet) {
                  triggerDownload(
                    datasheetFilename(sheet, "json"),
                    datasheetToJson(sheet),
                    "application/json;charset=utf-8",
                  );
                }
              }}
            >
              Scarica JSON (.json)
            </button>
            <button
              type="button"
              className="design-datasheet__close"
              aria-label="Chiudi scheda tecnica"
              onClick={onClose}
            >
              Chiudi
            </button>
          </div>
        </header>

        <div className="design-datasheet__body">
          {error ? (
            <div role="alert" className="design-datasheet__alert">
              {error}
            </div>
          ) : null}

          {loading && !sheet ? (
            <p className="design-datasheet__meta" role="status">
              Caricamento scheda tecnica…
            </p>
          ) : null}

          {sheet ? (
            <>
              {sheet.unreadable.length > 0 ? (
                <div role="alert" className="design-datasheet__alert">
                  Fonti non leggibili: {sheet.unreadable.join(", ")}
                </div>
              ) : null}

              <div className="design-datasheet__warning" role="note">
                {sheet.attribution_note}
              </div>

              <section className="design-datasheet__section" aria-label="Identità e metadati">
                <h3>Identità e contesto</h3>
                <div className="design-datasheet__kv">
                  <span>Project ID: {sheet.project_id}</span>
                  <span>Version ID: {sheet.version_id}</span>
                  <span>Workspace ID: {sheet.workspace_id}</span>
                  <span>Component ID: {sheet.component_id ?? "—"}</span>
                  <span>Ambito: {sheet.scope}</span>
                  <span>Letto alle: {formatTimestamp(sheet.read_at)}</span>
                </div>
              </section>

              <section
                className="design-datasheet__section"
                aria-label="Contesto di governance di progetto/versione"
              >
                <h3>
                  {sheet.scope === "component"
                    ? "Governance (Contesto di progetto/versione — non validazione specifica del componente)"
                    : "Governance di progetto/versione"}
                </h3>
                {sheet.governance.unreadable.length > 0 ? (
                  <p role="alert" className="design-datasheet__alert">
                    Fonti governance non leggibili: {sheet.governance.unreadable.join(", ")}
                  </p>
                ) : null}
                <div>
                  <strong>Livello di validazione:</strong> {sheet.governance.validation_level.label} (
                  {sheet.governance.validation_level.level})
                </div>
                {sheet.governance.validation_level.reasons.length > 0 ? (
                  <ul className="design-datasheet__list">
                    {sheet.governance.validation_level.reasons.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="design-datasheet__meta">Motivazioni: nessuna</p>
                )}
                {sheet.governance.validation_level.blockers.length > 0 ? (
                  <>
                    <h4>Blocchi per il livello successivo</h4>
                    <ul className="design-datasheet__list">
                      {sheet.governance.validation_level.blockers.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </>
                ) : null}

                <h4>Congelamento (Freeze) e Impatto Modifiche</h4>
                {!sheet.governance.freeze ? (
                  <p className="design-datasheet__meta">Nessun congelamento attivo.</p>
                ) : (
                  <>
                    <p>
                      <strong>{sheet.governance.freeze.label}</strong> ·{" "}
                      {formatTimestamp(sheet.governance.freeze.frozen_at)} · digest{" "}
                      <code>{sheet.governance.freeze.snapshot_digest}</code> · HOLD aperti al freeze:{" "}
                      {sheet.governance.freeze.open_hold_count} · numeri congelati:{" "}
                      {sheet.governance.freeze.numbers.length}
                    </p>
                    <p className="design-datasheet__meta">
                      Nota freeze: {sheet.governance.freeze.note || MISSING_DATA_TEXT}. Parametri storici e
                      provenienza non presenti nello snapshot: {MISSING_DATA_TEXT}.
                    </p>
                    {sheet.governance.freeze.numbers.length > 0 ? (
                      <div className="design-datasheet__table-wrap">
                        <table className="design-datasheet__table" aria-label="Numeri congelati">
                          <thead>
                            <tr>
                              <th>Dove</th>
                              <th>Etichetta</th>
                              <th>Chiave</th>
                              <th>Valore</th>
                              <th>Unità</th>
                              <th>Calcolato alle</th>
                            </tr>
                          </thead>
                          <tbody>
                            {sheet.governance.freeze.numbers.map((raw, idx) => {
                              const item = normalizeFrozenNumber(raw);
                              return (
                                <tr key={`${item.key}:${idx}`}>
                                  <td>{item.where}</td>
                                  <td>{item.label}</td>
                                  <td>{item.key}</td>
                                  <td>{item.valueText}</td>
                                  <td>{item.unitText}</td>
                                  <td>{item.calculatedAtText}</td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    ) : null}
                    {sheet.governance.change_impact ? (
                      <>
                        <p>
                          <strong>Impatto modifiche:</strong>{" "}
                          {IMPACT_LABEL[sheet.governance.change_impact.impact_summary]}
                        </p>
                        {sheet.governance.change_impact.changed_numbers.length > 0 ? (
                          <ul className="design-datasheet__list">
                            {sheet.governance.change_impact.changed_numbers.map((ch) => (
                              <li key={ch.key}>
                                {ch.where} · {ch.label}: {formatGovNumber(ch.frozen_value, ch.unit)} →{" "}
                                {ch.current_value === null
                                  ? MISSING_DATA_TEXT
                                  : formatGovNumber(ch.current_value, ch.unit)}{" "}
                                ({CHANGED_STATUS_LABEL[ch.status]}, delta {formatRelDelta(ch.rel_delta)})
                              </li>
                            ))}
                          </ul>
                        ) : null}
                        {sheet.governance.change_impact.new_numbers.length > 0 ? (
                          <ul className="design-datasheet__list">
                            {sheet.governance.change_impact.new_numbers.map((nw) => (
                              <li key={nw.key}>
                                Nuovo numero: {nw.where} · {nw.label} ={" "}
                                {formatGovNumber(nw.current_value, nw.unit)}
                              </li>
                            ))}
                          </ul>
                        ) : null}
                        {sheet.governance.change_impact.requirement_regressions.length > 0 ? (
                          <ul className="design-datasheet__list">
                            {sheet.governance.change_impact.requirement_regressions.map((reg) => (
                              <li key={reg.id}>
                                Regressione: {reg.label} ({verdictLabel(reg.frozen_verdict)} →{" "}
                                {verdictLabel(reg.current_verdict)})
                              </li>
                            ))}
                          </ul>
                        ) : null}
                      </>
                    ) : null}
                  </>
                )}

                <h4>HOLD manuali</h4>
                {govUnreadable ? (
                  <p role="alert" className="design-datasheet__alert">
                    Governance non leggibile: stato degli HOLD sconosciuto.
                  </p>
                ) : sheet.governance.holds.length === 0 ? (
                  <p className="design-datasheet__meta">
                    Lista HOLD vuota (nessun HOLD manuale registrato).
                  </p>
                ) : (
                  <ul className="design-datasheet__list">
                    {sheet.governance.holds.map((hold) => (
                      <li key={hold.id}>
                        [{hold.status}] <strong>{hold.title}</strong> ({CATEGORY_LABEL[hold.category]}) · resp:{" "}
                        {hold.owner || MISSING_DATA_TEXT} · impatto: {hold.impact || MISSING_DATA_TEXT}
                        {hold.resolution_note ? ` · chiusura: ${hold.resolution_note}` : ""}
                      </li>
                    ))}
                  </ul>
                )}

                <h4>HOLD automatici</h4>
                {sheet.governance.auto_holds.length === 0 ? (
                  <p className="design-datasheet__meta">Nessun HOLD automatico.</p>
                ) : (
                  <ul className="design-datasheet__list">
                    {sheet.governance.auto_holds.map((ah) => (
                      <li key={`${ah.key}:${ah.severity}`}>
                        [{AUTO_HOLD_LABEL[ah.severity]}] <strong>{ah.title}</strong>: {ah.reason}
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section
                className="design-datasheet__section"
                aria-label="Evidenze a livello di versione"
              >
                <h3>Evidenze a livello di versione / non attribuite</h3>
                <SourceValuesTable title="Numeri di versione" values={sheet.version_numbers} />
                <RequirementsTable
                  title="Requisiti di versione"
                  requirements={sheet.version_requirements}
                  emptyLabel="Nessun requisito di versione registrato."
                />
                <ResultFamilyBlock title="Processo (Impianto)" family={sheet.process} />
                <ResultFamilyBlock title="FEM Strutturale" family={sheet.structural_fem} />
              </section>

              {sheet.components.length === 0 ? (
                <section className="design-datasheet__section" aria-label="Componenti">
                  <h3>Componenti</h3>
                  <p className="design-datasheet__missing">{MISSING_DATA_TEXT}</p>
                </section>
              ) : (
                sheet.components.map((compSheet) => (
                  <ComponentSection key={compSheet.component.id} compSheet={compSheet} />
                ))
              )}
            </>
          ) : null}
        </div>
      </section>
    </div>,
    document.body,
  );
}
