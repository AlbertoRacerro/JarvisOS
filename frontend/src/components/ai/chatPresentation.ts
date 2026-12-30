export type AnswerSection = { kind: "numbers" | "sources" | "caveats"; body: string; count: number };

const SECTIONS: Record<string, AnswerSection["kind"] | "answer"> = {
  answer: "answer", risposta: "answer", numbers: "numbers", numeri: "numbers", sources: "sources", fonti: "sources",
  caveats: "caveats", limiti: "caveats", avvertenze: "caveats", cautele: "caveats"
};
// "Numbers:", "**Numbers:**", "## Numbers" and "Numbers: text on the same line".
const HEADING = /^\s*(#{1,4}\s+)?(\*\*|`)?([A-Za-z]+)(:)?(\*\*|`)?(:)?\s*(.*)$/;

const OTHER_HEADING = /^\s*(#{1,6}\s+\S|\*\*[^*]+(:\*\*|\*\*:|\*\*\s*$))/;

/** Whether a line after an empty one still belongs to the section: the same kind of list, a table, a quote, an indented line. */
function continues(line: string, before: string[]): boolean {
  if (/^\s{2,}|^\s*([|>]|```)/.test(line)) return true;
  const marker = [/^\s*[-*•]\s/, /^\s*\d+[.)]\s/].find((kind) => kind.test(line));
  return marker !== undefined && before.some((item) => marker.test(item));
}

/** The answer first, its numbers, sources and caveats apart. Text without that shape stays whole. */
export function splitAnswer(text: string): { lead: string; sections: AnswerSection[] } {
  const parts: { kind: AnswerSection["kind"] | "answer"; lines: string[] }[] = [{ kind: "answer", lines: [] }];
  let fenced = false;
  // Some answers run the labels on in one paragraph: "... 171 Pa. Numbers: ... Sources: ..."
  const source = text.replace(/\r\n/g, "\n").replace(/([.!?)])[ \t]+(?=(?:Numbers|Sources|Caveats|Numeri|Fonti|Limiti|Avvertenze):\s)/g, "$1\n");
  for (const line of source.split("\n")) {
    if (line.trim().startsWith("```")) fenced = !fenced;
    const match = fenced ? null : HEADING.exec(line);
    const kind = match ? SECTIONS[match[3].toLowerCase()] : undefined;
    const marked = match && (match[4] || match[6] || ((match[1] || match[2]) && !match[7]));
    const open = parts[parts.length - 1];
    // Another heading, or a new plain paragraph, is the answer going on: it must stay in view.
    const goesOn = !fenced && open.kind !== "answer" && line.trim() !== "" && (OTHER_HEADING.test(line)
      || (open.lines.length > 1 && !open.lines[open.lines.length - 1].trim() && open.lines.some((item) => item.trim()) && !continues(line, open.lines)));
    if (match && kind && marked) parts.push({ kind, lines: match[7] ? [match[7]] : [] });
    else if (goesOn) parts.push({ kind: "answer", lines: [line] });
    else open.lines.push(line);
  }
  const body = (lines: string[]) => lines.join("\n").trim();
  const lead = parts.filter((part) => part.kind === "answer").map((part) => body(part.lines)).filter(Boolean).join("\n\n");
  if (!lead) return { lead: text, sections: [] };
  const sections = parts.flatMap((part) => {
    const content = body(part.lines);
    if (part.kind === "answer" || !content) return [];
    if (/^(none|nessun[ao]?|n\/a|-)\.?$/i.test(content)) return [{ kind: part.kind, body: content, count: 0 }];
    return [{ kind: part.kind, body: content, count: content.split("\n").filter((line) => /^\s*([-*•]|\d+[.)])\s+/.test(line)).length || 1 }];
  });
  return { lead, sections };
}

/** 842 · 12.4k · 131k */
export function compactTokens(count: number): string {
  if (count < 1000) return String(count);
  const thousands = count / 1000;
  return `${thousands < 100 ? thousands.toFixed(1).replace(/\.0$/, "") : Math.round(thousands)}k`;
}

export function contextFill(used: number | null | undefined, window: number | null | undefined): { percent: number; tone: "ok" | "high" | "full" } | null {
  if (!used || !window) return null;
  const percent = Math.min(100, Math.round((used / window) * 100));
  return { percent, tone: percent >= 90 ? "full" : percent >= 70 ? "high" : "ok" };
}

export const MAX_KEPT_CHARS = 600;
export const MAX_KEPT_SENT = 6;

/** The start of a text, cut at the end of a sentence where one is near, else at a word. */
export function firstWords(text: string, limit: number): string {
  const clean = text.trim();
  if (clean.length <= limit) return clean;
  const cut = clean.slice(0, limit);
  const sentence = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf(".\n"), cut.lastIndexOf("\n\n"));
  if (sentence > limit / 2) return cut.slice(0, sentence + 1).trim();
  return `${cut.slice(0, limit - 1).replace(/\s+\S*$/, "")}…`;
}

/** The newest kept answers go with a message, unless the user chose otherwise. */
export function sentByDefault<T extends { id: string }>(items: readonly T[], chosen: Readonly<Record<string, boolean>>): T[] {
  const asked = items.filter((item) => chosen[item.id] === true).slice(0, MAX_KEPT_SENT);
  const rest = items.filter((item) => chosen[item.id] === undefined).slice(0, MAX_KEPT_SENT - asked.length);
  return items.filter((item) => asked.includes(item) || rest.includes(item));
}

/** About three characters per token in Italian technical text. */
export function estimateTokens(text: string): number {
  return Math.ceil(text.length / 3);
}

/** What a message really carried, as one line; empty when it was only text. */
export const seenInputs = (inputs: { page: string | null; files: string[]; kept: string[]; records: boolean; images: number; project?: boolean }): string =>
  [inputs.project ? "project sheet" : null, inputs.page, ...inputs.files, inputs.images ? `${inputs.images} image${inputs.images === 1 ? "" : "s"}` : null, inputs.records ? "project records" : null,
    ...inputs.kept.map((title) => `kept: ${title}`)].filter(Boolean).join(" · ");

export function runningTime(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return whole < 60 ? `${whole} s` : `${Math.floor(whole / 60)} min ${String(whole % 60).padStart(2, "0")} s`;
}

/** One step on one line: how it went, what it did and on what. */
export function stepLine(step: Readonly<{ label: string; status: string; detail?: string | null }>): string {
  const mark = step.status === "running" ? "▸" : step.status === "succeeded" ? "✓" : "✕";
  return `${mark} ${step.label}${step.detail ? `: ${step.detail}` : ""}`;
}
