// Links and tables of a model's answer, which is untrusted text.

/** `[label](https://…)`, or a bare https address; both may hold pairs of round brackets. */
export const WEB_LINK = /\[([^\]\n]+)\]\((https:\/\/[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)|https:\/\/(?:[^\s<>"`|*()[\]]|\([^\s<>"`|*()]*\))*(?:[^\s<>"`|*.,;:!?()[\]]|\([^\s<>"`|*()]*\))/;

const HOSTS = /(?:[a-z0-9-]+\.)+[a-z]{2,}(?=[:/\s]|$)/gi;
const bareHost = (name: string) => name.toLowerCase().replace(/^www\./, "");

/** What a link shows. An address that carries data (after `?`, or a long `#`) is shown whole, so nothing leaves unseen;
 *  a label that names another site is followed by the site it really opens. */
export function webLink(label: string, address: string): { href: string | null; shown: string } {
  let url: URL;
  try { url = new URL(address); } catch { return { href: null, shown: label }; }
  if (url.protocol !== "https:" || url.username || url.password) return { href: null, shown: `${label} (${address})` };
  if (url.search || url.hash.length > 40) return { href: url.href, shown: address };
  const elsewhere = (label.match(HOSTS) ?? []).some((named) => bareHost(named) !== bareHost(url.hostname));
  return { href: url.href, shown: elsewhere ? `${label} (${url.hostname})` : label };
}

const isRow = (line: string | undefined) => line !== undefined && /^\s*\|.*\|\s*$/.test(line);
const isRule = (line: string | undefined) => line !== undefined && /^\s*\|(?:\s*:?-+:?\s*\|)+\s*$/.test(line);
// A bar inside `code` or a $formula$ belongs to it and does not end the cell.
const cells = (line: string) => line.trim().slice(1, -1)
  .replace(/`[^`]*`|\$(?![\s$])[^$]*[^\s$]\$(?!\d)/g, (kept) => kept.replace(/\|/g, "\u0000"))
  .split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, "|").replace(/\u0000/g, "|"));

export function matchTable(lines: string[], at: number): { head: string[]; rows: string[][]; next: number } | null {
  if (!isRow(lines[at]) || !isRule(lines[at + 1])) return null;
  let next = at + 2;
  const rows: string[][] = [];
  while (isRow(lines[next])) rows.push(cells(lines[next++]));
  return { head: cells(lines[at]), rows, next };
}
