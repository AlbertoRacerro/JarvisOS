import type { DesignNumber, RequirementCheck, RequirementOperator, RequirementSource, RequirementVerdict } from "../../api/designRequirements";

export const SOURCE_LABEL: Record<RequirementSource, string> = { process: "Impianto", flow: "Fluido", structure: "Strutture", costs: "Costi" };
export const VERDICT_LABEL: Record<RequirementVerdict, string> = {
  met: "Rispettato", at_limit: "Al limite", violated: "Violato", no_result: "Da calcolare", unit_mismatch: "Unità cambiata"
};
export const SIGN: Record<RequirementOperator, string> = { "<=": "al massimo", ">=": "almeno" };

const FORMAT = new Intl.NumberFormat("it-IT", { maximumSignificantDigits: 4 });
const PRECISE = new Intl.NumberFormat("it-IT", { maximumSignificantDigits: 10 });
const unitText = (unit: string) => (unit === "1" ? "" : unit.replace("degC", "°C").replace(/^C\.$/, "°C").replace("/year", "/anno").replace(/m3\b/, "m³"));
export const shown = (value: number, unit: string) => `${FORMAT.format(value)} ${unitText(unit)}`.trim();
export const unitShown = unitText;
export const shownLimit = (value: number, unit: string) => `${PRECISE.format(value)} ${unitText(unit)}`.trim();
/** Close to its limit a value keeps more digits: "10, at most 10, violated" would explain nothing. */
export const shownBeside = (value: number, unit: string, limit: number) =>
  Math.abs(value - limit) > Math.abs(limit) * 0.002 || value === limit ? shown(value, unit) : `${PRECISE.format(Number(value.toPrecision(7)))} ${unitText(unit)}`.trim();

/** "1.050" is a thousand to an Italian and one to a calculator: the person has to say which. */
export const ambiguousNumber = (text: string) => /^[+-]?[1-9]\d{0,2}\.\d{3}$/.test(text.trim());

/** Italian and English decimals: "1.234,5", "1234,5" and "1234.5" all read as numbers; anything else is null. */
export function readNumber(text: string): number | null {
  const clean = text.trim().replace(/\s/g, "");
  if (ambiguousNumber(clean)) return null;
  const grouped = /^[+-]?[1-9]\d{0,2}(\.\d{3})+(,\d+)?$/.test(clean);
  const plain = (grouped ? clean.replace(/\./g, "") : clean).replace(",", ".");
  return /^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(plain) ? Number(plain) : null;
}

/** The same rule the server applies, so the form can say what it will find before saving. */
export function judge(value: number, operator: RequirementOperator, limit: number, marginPercent: number): RequirementVerdict {
  const room = operator === "<=" ? limit - value : value - limit;
  if (room < 0) return "violated";
  return room < (Math.abs(limit) * marginPercent) / 100 * (1 - 1e-9) ? "at_limit" : "met";
}

/** Where the value sits along a bar on which the limit is at 75%: past the mark means past the limit. */
export function barPosition(value: number, operator: RequirementOperator, limit: number): number | null {
  if (limit <= 0 || value < 0) return null;
  const share = value / limit;
  return Math.max(2, Math.min(100, (operator === "<=" ? share : share === 0 ? 100 : 1 / share) * 75));
}

export function countLabel(rows: readonly RequirementCheck[]): { text: string; tone: RequirementVerdict } | null {
  if (!rows.length) return null;
  const violated = rows.filter((row) => row.verdict === "violated").length;
  const limit = rows.filter((row) => row.verdict === "at_limit").length;
  const open = rows.filter((row) => row.verdict === "no_result" || row.verdict === "unit_mismatch").length;
  if (violated) return { text: `${violated} ${violated === 1 ? "violato" : "violati"}`, tone: "violated" };
  if (limit) return { text: `${limit} al limite`, tone: "at_limit" };
  return open ? { text: `${open} da calcolare`, tone: "no_result" } : { text: String(rows.length), tone: "met" };
}

export function findNumbers(numbers: readonly DesignNumber[], text: string): DesignNumber[] {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  return numbers.filter((item) => { const line = `${SOURCE_LABEL[item.source]} ${item.where} ${item.label}`.toLowerCase(); return words.every((word) => line.includes(word)); });
}
