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
