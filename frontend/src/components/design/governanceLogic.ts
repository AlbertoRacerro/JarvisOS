import type {
  AutoHoldSeverity,
  ChangedNumber,
  DesignGovernanceRead,
  HoldCategory,
  ImpactSummary,
  ValidationLevelId,
} from "../../api/designGovernance";

export const CATEGORY_LABEL: Record<HoldCategory, string> = {
  geometry: "Geometria",
  process: "Impianto",
  material: "Materiale",
  solver: "Calcolo",
  prototype: "Prototipo",
};

export const LEVEL_SHORT: Record<ValidationLevelId, string> = {
  L0_concept: "L0",
  L1_screening: "L1",
  L2_field_checked: "L2",
  L3_frozen_clean: "L3",
};

export const LEVEL_TONE: Record<ValidationLevelId, "muted" | "warning" | "info" | "success"> = {
  L0_concept: "muted",
  L1_screening: "warning",
  L2_field_checked: "info",
  L3_frozen_clean: "success",
};

export const IMPACT_LABEL: Record<ImpactSummary, string> = {
  clean: "Nessuna variazione rispetto al congelamento",
  changed: "Valori variati dopo il congelamento",
  regressed: "Regressione rispetto al congelamento",
};

export const AUTO_HOLD_LABEL: Record<AutoHoldSeverity, string> = {
  violated: "Violato",
  missing: "Mancante",
  stale: "Obsoleto",
};

export const CHANGED_STATUS_LABEL: Record<ChangedNumber["status"], string> = {
  changed: "Variato",
  removed: "Rimosso",
  stale: "Obsoleto",
};

export const VERDICT_LABEL: Record<string, string> = {
  met: "Soddisfatto",
  at_limit: "Al limite",
  violated: "Violato",
  no_result: "Senza risultato",
  unit_mismatch: "Unità cambiata",
  removed: "Rimosso",
};

export function verdictLabel(verdict: string): string {
  return VERDICT_LABEL[verdict] ?? verdict;
}

const DELTA_FMT = new Intl.NumberFormat("it-IT", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const NUM_FMT = new Intl.NumberFormat("it-IT", { maximumSignificantDigits: 4 });

export function formatRelDelta(relDelta: number | null): string {
  if (relDelta === null || !Number.isFinite(relDelta)) return "—";
  const pct = relDelta * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${DELTA_FMT.format(pct)}%`;
}

export function formatGovNumber(value: number | null, unit: string): string {
  if (value === null || !Number.isFinite(value)) return "—";
  const cleanUnit = unit === "1" ? "" : unit.replace("degC", "°C").replace("/year", "/anno");
  return `${NUM_FMT.format(value)} ${cleanUnit}`.trim();
}

export function governanceChip(data: DesignGovernanceRead): {
  levelShort: string;
  tone: "muted" | "warning" | "info" | "success";
  openHoldCount: number;
} {
  const openExplicit = data.holds.filter((item) => item.status === "open").length;
  return {
    levelShort: LEVEL_SHORT[data.validation_level.level],
    tone: LEVEL_TONE[data.validation_level.level],
    openHoldCount: openExplicit + data.auto_holds.length,
  };
}
