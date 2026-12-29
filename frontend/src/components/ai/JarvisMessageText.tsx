import { useEffect, useState, type ReactNode } from "react";
import { findMath, loadKatex, matchMathBlock, renderMathHtml, unescapeDollars } from "./mathText";
import { matchTable, WEB_LINK, webLink } from "./linksAndTables";

// Model output is untrusted text. This renders a small, readable subset of
// Markdown (paragraphs, lists, tables, fenced code, `code`, **bold**, links) as plain
// React elements: no HTML parsing, no execution. A link is https only and opens apart; an
// address that carries data after "?" is shown whole, so nothing leaves unseen. The one exception is LaTeX
// ($x$, $$x$$, \(x\), \[x\]): KaTeX output (trust:false) is the only HTML injected.

// KaTeX JS and CSS load on the first formula; until then (or if loading fails) the source shows as code.
let mathStyles: Promise<unknown> | null = null;
const loadMath = () => Promise.all([loadKatex(), (mathStyles ??= import("katex/dist/katex.min.css"))]);
let mathReady = false;

function useMathReady(): boolean {
  const [ready, setReady] = useState(mathReady);
  useEffect(() => {
    if (ready) return;
    let live = true;
    loadMath().then(() => { mathReady = true; if (live) setReady(true); }, () => { mathStyles = null; });
    return () => { live = false; };
  }, [ready]);
  return ready;
}

function MathSpan({ src, display, block }: { src: string; display: boolean; block?: boolean }) {
  const ready = useMathReady();
  const html = ready ? renderMathHtml(src, display) : null;
  if (html === null) return <code>{src}</code>;
  const Tag = block ? "div" : "span";
  return <Tag className={block ? "jarvis-math-block" : "jarvis-math"} dangerouslySetInnerHTML={{ __html: html }} />;
}

// Bubu (spec 231) wraps a pointed-at target's name in private-use marks: \uE000name\uE001 is emphasised and
// \uE002note\uE003 is a muted note. They are split out before Markdown/LaTeX so a name is always plain text.
const MARK = /\uE000([^\uE000-\uE003\n]*)\uE001|\uE002([^\uE000-\uE003\n]*)\uE003/g;
const stripMarks = (text: string) => text.replace(/[\uE000-\uE003]/g, "");

let cachedAliases: string[] | null = null;
type LocalFilesApi = typeof import("../../api/localFiles");
let localFilesModule: Promise<LocalFilesApi> | null = null;
const loadLocalFiles = (): Promise<LocalFilesApi> => (localFilesModule ??= import("../../api/localFiles"));

function useLocalFileAliases(): string[] {
  const [aliases, setAliases] = useState<string[]>(cachedAliases ?? []);
  useEffect(() => {
    if (cachedAliases !== null) return;
    let live = true;
    void loadLocalFiles()
      .then((api) => api.getLocalFileRoots())
      .then((res) => {
        cachedAliases = res.enabled ? res.aliases : [];
        if (live) setAliases(cachedAliases);
      })
      .catch(() => { cachedAliases = []; });
    return () => { live = false; };
  }, []);
  return aliases;
}

function isClickableLocalPath(candidate: string, aliases: string[]): boolean {
  const trimmed = candidate.trim();
  if (!trimmed || trimmed.length > 512 || /\s{2,}/.test(trimmed) || /^https?:\/\//i.test(trimmed)) return false;
  if (/^[A-Za-z]:\\/.test(trimmed) || /^\/mnt\/[a-z]\//i.test(trimmed) || /^\/home\/[^/\s]+\//.test(trimmed)) {
    return true;
  }
  if (aliases.length === 0) return false;
  const slash = trimmed.indexOf("/");
  if (slash <= 0 || slash === trimmed.length - 1) return false;
  const prefix = trimmed.slice(0, slash).toLowerCase();
  return aliases.some((alias) => alias.toLowerCase() === prefix);
}

function LocalFileChip({ path }: { path: string }) {
  const [status, setStatus] = useState<"idle" | "busy" | "error">("idle");
  const [err, setErr] = useState<string | null>(null);
  const trigger = async (action: "open" | "reveal") => {
    setStatus("busy");
    setErr(null);
    try {
      const api = await loadLocalFiles();
      if (action === "open") await api.openLocalFile(path);
      else await api.revealLocalFile(path);
      setStatus("idle");
    } catch (caught) {
      setStatus("error");
      setErr(caught instanceof Error ? caught.message : "Errore apertura file");
    }
  };
  return (
    <span className="jarvis-file-chip" title={err ?? `Apri ${path}`}>
      <button
        type="button"
        className="jarvis-file-chip__open"
        disabled={status === "busy"}
        onClick={() => void trigger("open")}
      >
        <code>{path}</code>
      </button>
      <button
        type="button"
        className="jarvis-file-chip__reveal"
        disabled={status === "busy"}
        aria-label={`Mostra ${path} nella cartella`}
        title="Mostra nella cartella"
        onClick={() => void trigger("reveal")}
      >
        Cartella
      </button>
    </span>
  );
}

function inline(text: string, keyPrefix: string, aliases: string[]): ReactNode[] {
  const parts: ReactNode[] = [];
  let last = 0;
  let index = 0;
  for (const match of text.matchAll(MARK)) {
    const at = match.index ?? 0;
    if (at > last) parts.push(...markdownInline(stripMarks(text.slice(last, at)), `${keyPrefix}-t${index}`, aliases));
    parts.push(match[1] !== undefined
      ? <strong key={`${keyPrefix}-m${index++}`} className="jarvis-message-text__target">{match[1]}</strong>
      : <span key={`${keyPrefix}-m${index++}`} className="jarvis-message-text__note">{match[2]}</span>);
    last = at + match[0].length;
  }
  if (last < text.length) parts.push(...markdownInline(stripMarks(text.slice(last)), `${keyPrefix}-t${index}`, aliases));
  return parts;
}

function renderPlainWithPaths(segment: string, keyPrefix: string, aliases: string[]): ReactNode[] {
  const clean = unescapeDollars(segment);
  if (!aliases.length && !/(?:[A-Za-z]:\\|\/mnt\/[a-z]\/|\/home\/)/i.test(clean)) return [clean];
  const pathPattern = /(?:[A-Za-z]:\\[^\s,;:()[\]<>"]+|\/(?:mnt\/[a-z]|home)\/[^\s,;:()[\]<>"]+|[A-Za-z0-9_.-]+\/[^\s,;:()[\]<>"]+\.[A-Za-z0-9]{1,8})/g;
  const out: ReactNode[] = [];
  let last = 0;
  let idx = 0;
  for (const match of clean.matchAll(pathPattern)) {
    const at = match.index ?? 0;
    const raw = match[0].replace(/[.,;:!?)]+$/, "");
    if (!isClickableLocalPath(raw, aliases)) continue;
    if (at > last) out.push(clean.slice(last, at));
    out.push(<LocalFileChip key={`${keyPrefix}-p${idx++}`} path={raw} />);
    last = at + raw.length;
  }
  if (last === 0) return [clean];
  if (last < clean.length) out.push(clean.slice(last));
  return out;
}

function WebLink({ label, address }: { label: string; address: string }) {
  const link = webLink(label, address);
  return link.href
    ? <a className="jarvis-link" href={link.href} target="_blank" rel="noopener noreferrer" title={address}>{link.shown}</a>
    : <>{link.shown}</>;
}

function markdownInline(text: string, keyPrefix: string, aliases: string[]): ReactNode[] {
  const parts: ReactNode[] = [];
  const pattern = new RegExp(`(\`[^\`\\n]+\`|\\*\\*[^*\\n]+\\*\\*|${WEB_LINK.source})`, "g");
  let last = 0;
  let index = 0;
  const plain = (to: number) => {
    if (to > last) parts.push(...renderPlainWithPaths(text.slice(last, to), `${keyPrefix}-s${index++}`, aliases));
  };
  while (last < text.length) {
    pattern.lastIndex = last;
    const match = pattern.exec(text);
    const math = findMath(text, last);
    if (math && (!match || math.start < match.index)) {
      plain(math.start);
      parts.push(<MathSpan key={`${keyPrefix}-${index++}`} src={math.src} display={math.display} />);
      last = math.end;
    } else if (match) {
      plain(match.index);
      const token = match[0];
      if (match[2] !== undefined || token.startsWith("https://")) {
        parts.push(<WebLink key={`${keyPrefix}-${index++}`} label={match[2] ?? token} address={match[3] ?? token} />);
      } else if (token.startsWith("`")) {
        const inner = token.slice(1, -1);
        parts.push(
          isClickableLocalPath(inner, aliases)
            ? <LocalFileChip key={`${keyPrefix}-${index++}`} path={inner} />
            : <code key={`${keyPrefix}-${index++}`}>{inner}</code>
        );
      } else {
        parts.push(<strong key={`${keyPrefix}-${index++}`}>{markdownInline(token.slice(2, -2), `${keyPrefix}-${index}`, aliases)}</strong>);
      }
      last = match.index + token.length;
    } else break;
  }
  plain(text.length);
  return parts;
}

type Block =
  | { kind: "math"; src: string }
  | { kind: "p"; lines: string[] }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] }
  | { kind: "code"; lines: string[] }
  | { kind: "h"; text: string }
  | { kind: "table"; head: string[]; rows: string[][] };

function parse(text: string): Block[] {
  const blocks: Block[] = [];
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim().startsWith("```")) {
      const code: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) code.push(lines[i++]);
      i += 1;
      blocks.push({ kind: "code", lines: code });
      continue;
    }
    if (!line.trim()) { i += 1; continue; }
    const math = matchMathBlock(lines, i);
    if (math) { blocks.push({ kind: "math", src: math.src }); i = math.next; continue; }
    const heading = /^#{1,4}\s+(.*)$/.exec(line.trim());
    if (heading) { blocks.push({ kind: "h", text: heading[1] }); i += 1; continue; }
    const table = matchTable(lines, i);
    if (table) { blocks.push({ kind: "table", head: table.head, rows: table.rows }); i = table.next; continue; }
    const bullet = /^\s*[-*•]\s+(.*)$/;
    const numbered = /^\s*\d+[.)]\s+(.*)$/;
    const listPattern = bullet.test(line) ? bullet : numbered.test(line) ? numbered : null;
    if (listPattern) {
      const items: string[] = [];
      while (i < lines.length && listPattern.test(lines[i])) {
        items.push((listPattern.exec(lines[i]) as RegExpExecArray)[1]);
        i += 1;
      }
      blocks.push({ kind: listPattern === bullet ? "ul" : "ol", items });
      continue;
    }
    const paragraph: string[] = [];
    while (i < lines.length && lines[i].trim() && !lines[i].trim().startsWith("```") && !bullet.test(lines[i]) && !numbered.test(lines[i]) && !matchMathBlock(lines, i) && !matchTable(lines, i)) paragraph.push(lines[i++]);
    blocks.push({ kind: "p", lines: paragraph });
  }
  return blocks;
}

/** `marks` opts in to Bubu's target-name marks; any other caller gets them stripped as plain text. */
export default function JarvisMessageText({ text, marks = false }: { text: string; marks?: boolean }) {
  const aliases = useLocalFileAliases();
  return <div className="jarvis-message-text">{parse(marks ? text : stripMarks(text)).map((block, index) => {
    const key = `b${index}`;
    if (block.kind === "math") return <MathSpan key={key} src={stripMarks(block.src)} display block />;
    if (block.kind === "code") return <pre key={key}><code>{stripMarks(block.lines.join("\n"))}</code></pre>;
    if (block.kind === "h") return <p key={key} className="jarvis-message-text__heading">{inline(block.text, key, aliases)}</p>;
    if (block.kind === "table") return <div key={key} className="jarvis-table" role="region" aria-label="Tabella" tabIndex={0}><table>
      <thead><tr>{block.head.map((cell, n) => <th key={n} scope="col">{inline(cell, `${key}-h${n}`, aliases)}</th>)}</tr></thead>
      <tbody>{block.rows.map((row, r) => <tr key={r}>{row.map((cell, n) => <td key={n}>{inline(cell, `${key}-${r}-${n}`, aliases)}</td>)}</tr>)}</tbody>
    </table></div>;
    if (block.kind === "ul") return <ul key={key}>{block.items.map((item, n) => <li key={n}>{inline(item, `${key}-${n}`, aliases)}</li>)}</ul>;
    if (block.kind === "ol") return <ol key={key}>{block.items.map((item, n) => <li key={n}>{inline(item, `${key}-${n}`, aliases)}</li>)}</ol>;
    return <p key={key}>{block.lines.flatMap((line, n) => n ? [<br key={`br${n}`} />, ...inline(line, `${key}-${n}`, aliases)] : inline(line, `${key}-${n}`, aliases))}</p>;
  })}</div>;
}
