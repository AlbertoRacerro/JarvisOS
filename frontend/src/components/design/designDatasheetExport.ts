import type {
  DatasheetComponentSheet,
  DatasheetResultFamily,
  DatasheetSourceStatus,
  DatasheetSourceValue,
  DesignDatasheet,
  ReducedModelStatus,
} from "../../api/designProject";
import type { RequirementCheck } from "../../api/designRequirements";

export const MISSING_DATA_TEXT = "manca il dato";

const INLINE_ESCAPE_RE = /[\\*_`[\]<>~#]/g;
const CELL_ESCAPE_RE = /[|\\*_`[\]<>~#]/g;

export function escapeMarkdownInline(value: unknown): string {
  if (value === null || value === undefined || value === "") return MISSING_DATA_TEXT;
  const text = typeof value === "string" ? value : String(value);
  return text
    .replace(/\r\n|\r|\n/g, " ")
    .replace(INLINE_ESCAPE_RE, (ch) => `\\${ch}`);
}

export function escapeMarkdownCell(value: unknown): string {
  if (value === null || value === undefined || value === "") return MISSING_DATA_TEXT;
  const text = typeof value === "string" ? value : String(value);
  return text
    .replace(/\r\n|\r|\n/g, " ")
    .replace(CELL_ESCAPE_RE, (ch) => `\\${ch}`);
}

export function formatDatasheetValue(value: unknown, status?: DatasheetSourceStatus): string {
  if (status === "unreadable") return "fonte non leggibile";
  if (value === null || value === undefined || value === "") return MISSING_DATA_TEXT;
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : MISSING_DATA_TEXT;
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

export function formatDatasheetUnit(unit: string | null | undefined): string {
  if (unit === null || unit === undefined || unit === "") return MISSING_DATA_TEXT;
  return unit;
}

export function formatStaleFlag(stale: boolean | null | undefined): string {
  if (stale === true) return "obsoleto (stale)";
  if (stale === false) return "aggiornato";
  return `stato sconosciuto (${MISSING_DATA_TEXT})`;
}

export function formatConvergedFlag(converged: boolean | null | undefined): string {
  if (converged === true) return "convergente";
  if (converged === false) return "non convergente";
  return `convergenza sconosciuta (${MISSING_DATA_TEXT})`;
}

export type NormalizedFrozenNumber = {
  key: string;
  where: string;
  label: string;
  valueText: string;
  unitText: string;
  calculatedAtText: string;
};

export function normalizeFrozenNumber(raw: Record<string, unknown>): NormalizedFrozenNumber {
  const str = (v: unknown): string => (typeof v === "string" && v ? v : "");
  const key = str(raw.key) || MISSING_DATA_TEXT;
  const where = str(raw.where) || MISSING_DATA_TEXT;
  const label = str(raw.label) || key;
  const valueText = formatDatasheetValue(raw.value);
  const unitText = formatDatasheetUnit(typeof raw.unit === "string" ? raw.unit : null);
  const calculatedAtText = formatTimestamp(typeof raw.calculated_at === "string" ? raw.calculated_at : null);
  return { key, where, label, valueText, unitText, calculatedAtText };
}

export function formatTimestamp(ts: string | null | undefined): string {
  if (ts === null || ts === undefined || ts === "") return MISSING_DATA_TEXT;
  return ts;
}

export function formatProvenance(item: {
  source_kind?: string | null;
  source_id?: string | null;
  source_draft_id?: string | null;
  workspace_id?: string | null;
  timestamp?: string | null;
}): string {
  const parts = [
    `kind=${item.source_kind || MISSING_DATA_TEXT}`,
    `source_id=${item.source_id || MISSING_DATA_TEXT}`,
    `draft_id=${item.source_draft_id || MISSING_DATA_TEXT}`,
    `workspace_id=${item.workspace_id || MISSING_DATA_TEXT}`,
    `ts=${formatTimestamp(item.timestamp)}`,
  ];
  return parts.join("; ");
}

function runIdOf(run: Record<string, unknown> | null): string {
  if (!run) return MISSING_DATA_TEXT;
  const raw = run.run_id ?? run.id;
  return typeof raw === "string" && raw ? raw : MISSING_DATA_TEXT;
}

function runStatusOf(run: Record<string, unknown> | null): string {
  if (!run) return MISSING_DATA_TEXT;
  const raw = run.status ?? run.state ?? run.verdict;
  return typeof raw === "string" && raw ? raw : MISSING_DATA_TEXT;
}

function runTimestampOf(run: Record<string, unknown> | null): string {
  if (!run) return MISSING_DATA_TEXT;
  const raw = run.finished_at ?? run.started_at ?? run.queued_at ?? run.created_at;
  return typeof raw === "string" && raw ? raw : MISSING_DATA_TEXT;
}

export function summarizeRunRecord(run: Record<string, unknown> | null): string {
  if (!run) return MISSING_DATA_TEXT;
  const id = runIdOf(run);
  const status = runStatusOf(run);
  const ts = runTimestampOf(run);
  const draftId = typeof run.draft_id === "string" && run.draft_id ? run.draft_id : null;
  const outcome = run.outcome && typeof run.outcome === "object" ? (run.outcome as Record<string, unknown>) : null;
  const outcomeState = outcome && typeof outcome.state === "string" ? outcome.state : null;
  const measurement = run.measurement && typeof run.measurement === "object"
    ? (run.measurement as Record<string, unknown>)
    : null;
  const measurementStatus = measurement && typeof measurement.status === "string" ? measurement.status : null;
  const extras = [
    draftId ? `draft_id=${draftId}` : null,
    outcomeState ? `outcome=${outcomeState}` : null,
    measurementStatus ? `measurement=${measurementStatus}` : null,
    typeof run.residual_converged === "boolean" ? `converged=${String(run.residual_converged)}` : null,
    typeof run.verdict === "string" && run.verdict ? `verdict=${run.verdict}` : null,
    typeof run.stale === "boolean" ? (run.stale ? "stale=true" : "stale=false") : null,
  ].filter(Boolean);
  return `id=${id}, status=${status}, ts=${ts}${extras.length ? `, ${extras.join(", ")}` : ""}`;
}

export function datasheetFilename(sheet: DesignDatasheet, ext: "md" | "json"): string {
  const slug = (raw: string) => raw.replace(/[^a-zA-Z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "id";
  const comp = sheet.component_id ? `-${slug(sheet.component_id)}` : "";
  return `datasheet-${slug(sheet.project_id)}-${slug(sheet.version_id)}-${sheet.scope}${comp}.${ext}`;
}

export function datasheetToJson(sheet: DesignDatasheet): string {
  return JSON.stringify(
    {
      export_format: "jarvisos-design-datasheet/v1",
      ...sheet,
    },
    null,
    2,
  );
}

function pushSourceValuesTable(lines: string[], title: string, values: DatasheetSourceValue[]): void {
  lines.push(`### ${title}`);
  if (values.length === 0) {
    lines.push(MISSING_DATA_TEXT);
    lines.push("");
    return;
  }
  lines.push("| Chiave | Etichetta | Valore | Unità | Stato | Obsolescenza | Convergenza | Provenienza | Motivi |");
  lines.push("| --- | --- | --- | --- | --- | --- | --- | --- | --- |");
  for (const item of values) {
    const valStr = formatDatasheetValue(item.value, item.status);
    const unitStr = formatDatasheetUnit(item.unit);
    const reasonsStr = item.reasons.length ? item.reasons.join("; ") : "—";
    lines.push(
      `| ${escapeMarkdownCell(item.key)} | ${escapeMarkdownCell(item.label)} | ${escapeMarkdownCell(valStr)} | ${escapeMarkdownCell(unitStr)} | ${escapeMarkdownCell(item.status)} | ${escapeMarkdownCell(formatStaleFlag(item.stale))} | ${escapeMarkdownCell(formatConvergedFlag(item.converged))} | ${escapeMarkdownCell(formatProvenance(item))} | ${escapeMarkdownCell(reasonsStr)} |`,
    );
  }
  lines.push("");
}

function pushRequirementsTable(lines: string[], title: string, reqs: RequirementCheck[], emptyLabel: string): void {
  lines.push(`### ${title}`);
  if (reqs.length === 0) {
    lines.push(emptyLabel);
    lines.push("");
    return;
  }
  lines.push("| Requisito | Origine | Valore | Limite | Margine config. | Margine residuo | Verdetto | Obsolescenza | Timestamp | Note |");
  lines.push("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |");
  for (const req of reqs) {
    const valStr = req.value === null || req.value === undefined ? MISSING_DATA_TEXT : String(req.value);
    const marginCfg = `${req.margin_percent}%`;
    const marginRoom = req.room_percent === null || req.room_percent === undefined ? MISSING_DATA_TEXT : `${req.room_percent}%`;
    const limitStr = `${req.operator} ${req.limit} ${formatDatasheetUnit(req.unit)}`;
    const notes = [req.reason, req.caution].filter(Boolean).join("; ") || "—";
    lines.push(
      `| ${escapeMarkdownCell(req.label)} (${escapeMarkdownCell(req.key)}) | ${escapeMarkdownCell(`${req.source} / ${req.where}`)} | ${escapeMarkdownCell(valStr)} | ${escapeMarkdownCell(limitStr)} | ${escapeMarkdownCell(marginCfg)} | ${escapeMarkdownCell(marginRoom)} | ${escapeMarkdownCell(req.verdict)} | ${escapeMarkdownCell(formatStaleFlag(req.stale))} | ${escapeMarkdownCell(formatTimestamp(req.calculated_at))} | ${escapeMarkdownCell(notes)} |`,
    );
  }
  lines.push("");
}

function pushResultFamily(lines: string[], title: string, family: DatasheetResultFamily): void {
  lines.push(`### ${title}`);
  lines.push(`- Stato: ${escapeMarkdownInline(family.status)}${family.message ? ` (${escapeMarkdownInline(family.message)})` : ""}`);
  lines.push(`- Ultima esecuzione (latest_run): ${escapeMarkdownInline(summarizeRunRecord(family.latest_run))}`);
  lines.push(`- Ultimo risultato disponibile (latest_result): ${escapeMarkdownInline(summarizeRunRecord(family.latest_result))}`);
  lines.push("");
}

function pushReducedModels(lines: string[], status: string, models: ReducedModelStatus[]): void {
  lines.push("### Modelli ridotti");
  lines.push(`- Stato: ${escapeMarkdownInline(status)}`);
  if (models.length === 0) {
    lines.push(status === "unreadable" ? "fonte non leggibile" : MISSING_DATA_TEXT);
    lines.push("");
    return;
  }
  for (const model of models) {
    lines.push(
      `- ${escapeMarkdownInline(model.model_version_id)} · stato: ${escapeMarkdownInline(model.status)} · fedeltà: ${escapeMarkdownInline(model.fidelity)} · digest: ${escapeMarkdownInline(model.geometry_digest ?? MISSING_DATA_TEXT)} (corrente: ${escapeMarkdownInline(model.current_geometry_digest ?? MISSING_DATA_TEXT)}) · pin processo: ${model.process_unit_pinned ? "sì" : "no"} · segmenti: ${model.segments.length}`,
    );
    if (model.obsolete_reasons.length > 0) {
      lines.push(`  - Motivi obsolescenza: ${model.obsolete_reasons.map(escapeMarkdownInline).join("; ")}`);
    }
  }
  lines.push("");
}

function pushComponentSheet(lines: string[], compSheet: DatasheetComponentSheet): void {
  const c = compSheet.component;
  lines.push(`## Componente: ${escapeMarkdownInline(c.name)} (${escapeMarkdownInline(c.id)})`);
  lines.push(`- Revisione: ${c.revision}`);
  lines.push(`- Parent ID: ${escapeMarkdownInline(c.parent_id)}`);
  lines.push(`- Source draft ID: ${escapeMarkdownInline(c.source_draft_id)} · Source unit ID: ${escapeMarkdownInline(c.source_unit_id)}`);
  lines.push(`- Geometry candidate ID: ${escapeMarkdownInline(c.geometry_candidate_id)} · Geometry workspace ID: ${escapeMarkdownInline(c.geometry_workspace_id)}`);
  if (compSheet.unreadable.length > 0) {
    lines.push(`- Fonti non leggibili del componente: ${compSheet.unreadable.map(escapeMarkdownInline).join(", ")}`);
  }
  lines.push("");
  pushSourceValuesTable(lines, "Parametri del componente", compSheet.parameters);
  pushSourceValuesTable(lines, "Numeri del componente", compSheet.numbers);
  pushRequirementsTable(lines, "Requisiti del componente", compSheet.requirements, "Nessun requisito attribuito direttamente al componente.");
  pushResultFamily(lines, "Pipe CFD", compSheet.pipe_cfd);
  pushResultFamily(lines, "Generic CFD", compSheet.generic_cfd);
  pushReducedModels(lines, compSheet.reduced_models_status, compSheet.reduced_models);
}

export function datasheetToMarkdown(sheet: DesignDatasheet): string {
  const lines: string[] = [];
  const scopeLabel = sheet.scope === "component"
    ? `Componente (${sheet.component_id ?? MISSING_DATA_TEXT})`
    : "Versione";

  lines.push(`# Scheda tecnica di progetto — ${escapeMarkdownInline(scopeLabel)}`);
  lines.push("");
  lines.push(`- Ambito (scope): ${escapeMarkdownInline(sheet.scope)}`);
  lines.push(`- Project ID: ${escapeMarkdownInline(sheet.project_id)}`);
  lines.push(`- Version ID: ${escapeMarkdownInline(sheet.version_id)}`);
  lines.push(`- Workspace ID: ${escapeMarkdownInline(sheet.workspace_id)}`);
  lines.push(`- Component ID: ${escapeMarkdownInline(sheet.component_id)}`);
  lines.push(`- Letto alle (read_at): ${escapeMarkdownInline(formatTimestamp(sheet.read_at))}`);
  lines.push(`- Nota di attribuzione: ${escapeMarkdownInline(sheet.attribution_note)}`);
  if (sheet.unreadable.length > 0) {
    lines.push(`- Fonti non leggibili: ${sheet.unreadable.map(escapeMarkdownInline).join(", ")}`);
  }
  lines.push("");

  const govHeading = sheet.scope === "component"
    ? "## Governance (Contesto di progetto/versione — non validazione specifica del componente)"
    : "## Governance di progetto/versione";
  lines.push(govHeading);
  const gov = sheet.governance;
  lines.push(`- Livello di validazione: ${escapeMarkdownInline(gov.validation_level.label)} (${escapeMarkdownInline(gov.validation_level.level)})`);
  lines.push(
    `- Motivazioni livello: ${gov.validation_level.reasons.length ? gov.validation_level.reasons.map(escapeMarkdownInline).join("; ") : "nessuna"}`,
  );
  lines.push(
    `- Blocchi livello successivo: ${gov.validation_level.blockers.length ? gov.validation_level.blockers.map(escapeMarkdownInline).join("; ") : "nessuno"}`,
  );
  if (gov.unreadable.length > 0) {
    lines.push(`- Fonti governance non leggibili: ${gov.unreadable.map(escapeMarkdownInline).join(", ")}`);
  }
  lines.push("");

  lines.push("### Congelamento (Freeze) e Impatto Modifiche");
  if (!gov.freeze) {
    lines.push("- Stato congelamento: nessun congelamento attivo");
  } else {
    lines.push(`- Etichetta: ${escapeMarkdownInline(gov.freeze.label)} · Data: ${escapeMarkdownInline(gov.freeze.frozen_at)} · Digest: ${escapeMarkdownInline(gov.freeze.snapshot_digest)}`);
    lines.push(`- Nota: ${escapeMarkdownInline(gov.freeze.note || MISSING_DATA_TEXT)} · HOLD aperti al freeze: ${gov.freeze.open_hold_count} · Numeri congelati: ${gov.freeze.numbers.length}`);
    for (const raw of gov.freeze.numbers) {
      const item = normalizeFrozenNumber(raw);
      lines.push(
        `  - Numero congelato: ${escapeMarkdownInline(item.where)} · ${escapeMarkdownInline(item.label)} (${escapeMarkdownInline(item.key)}) = ${escapeMarkdownInline(item.valueText)} ${escapeMarkdownInline(item.unitText)} · calcolato=${escapeMarkdownInline(item.calculatedAtText)}`,
      );
    }
    lines.push(`- Nota dati storici congelati: parametri e provenienza non inclusi nello snapshot sono ${MISSING_DATA_TEXT}.`);
    if (gov.change_impact) {
      lines.push(`- Impatto modifiche: ${escapeMarkdownInline(gov.change_impact.impact_summary)}`);
      for (const ch of gov.change_impact.changed_numbers) {
        lines.push(
          `  - Variato: ${escapeMarkdownInline(ch.where)} · ${escapeMarkdownInline(ch.label)} (${ch.frozen_value} -> ${ch.current_value ?? MISSING_DATA_TEXT} ${escapeMarkdownInline(ch.unit)}, stato=${escapeMarkdownInline(ch.status)}, delta=${ch.rel_delta ?? MISSING_DATA_TEXT})`,
        );
      }
      for (const nw of gov.change_impact.new_numbers) {
        lines.push(
          `  - Nuovo: ${escapeMarkdownInline(nw.where)} · ${escapeMarkdownInline(nw.label)} (${nw.current_value} ${escapeMarkdownInline(nw.unit)})`,
        );
      }
      for (const reg of gov.change_impact.requirement_regressions) {
        lines.push(
          `  - Regressione: ${escapeMarkdownInline(reg.label)} (${escapeMarkdownInline(reg.frozen_verdict)} -> ${escapeMarkdownInline(reg.current_verdict)})`,
        );
      }
    }
  }
  lines.push("");

  lines.push("### HOLD manuali e automatici");
  const govUnreadable = gov.unreadable.some((item) => item.includes("governance") || item.includes("hold"));
  if (govUnreadable) {
    lines.push("- HOLD manuali: fonte non leggibile (stato HOLD sconosciuto)");
  } else if (gov.holds.length === 0) {
    lines.push("- HOLD manuali: lista vuota (nessun HOLD manuale registrato)");
  } else {
    for (const h of gov.holds) {
      lines.push(
        `- [${escapeMarkdownInline(h.status)}] ${escapeMarkdownInline(h.title)} (categoria: ${escapeMarkdownInline(h.category)}, resp: ${escapeMarkdownInline(h.owner || MISSING_DATA_TEXT)}, impatto: ${escapeMarkdownInline(h.impact || MISSING_DATA_TEXT)}, chiusura: ${escapeMarkdownInline(h.resolution_note || "—")})`,
      );
    }
  }
  if (gov.auto_holds.length === 0) {
    lines.push("- HOLD automatici: nessuno");
  } else {
    for (const ah of gov.auto_holds) {
      lines.push(
        `- [auto/${escapeMarkdownInline(ah.severity)}] ${escapeMarkdownInline(ah.title)}: ${escapeMarkdownInline(ah.reason)}`,
      );
    }
  }
  lines.push("");

  lines.push("## Evidenze a livello di versione / non attribuite");
  lines.push("");
  pushSourceValuesTable(lines, "Numeri di versione", sheet.version_numbers);
  pushRequirementsTable(lines, "Requisiti di versione", sheet.version_requirements, "Nessun requisito di versione registrato.");
  pushResultFamily(lines, "Processo (Impianto)", sheet.process);
  pushResultFamily(lines, "FEM Strutturale", sheet.structural_fem);

  if (sheet.components.length === 0) {
    lines.push("## Componenti");
    lines.push(MISSING_DATA_TEXT);
    lines.push("");
  } else {
    for (const comp of sheet.components) {
      pushComponentSheet(lines, comp);
    }
  }

  return lines.join("\n");
}
