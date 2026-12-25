import type { NodeState } from "./designNodeStatus";

// One status vocabulary for every Design panel: a dot and one word. Specifics go in the tooltip, not in sentences.
const LOOK: Record<NodeState, readonly [tone: string, glyph: string, word: string]> = {
  empty: ["missing", "○", "Vuoto"], ready: ["available", "●", "Pronto"], running: ["running", "◐", "In corso"],
  checking: ["running", "◐", "Controllo"], stale: ["stale", "▲", "Da rifare"], failed: ["error", "✕", "Fallito"], unknown: ["missing", "?", "Non letto"]
};

export function DesignStatus({ state, title }: Readonly<{ state: NodeState; title?: string }>) {
  const [tone, glyph, word] = LOOK[state];
  return <span className={`status-word status-word--${tone}`} title={title}><span aria-hidden="true">{glyph}</span> {word}</span>;
}

/** The value of a field that has nothing in it yet. */
export function Empty({ title }: Readonly<{ title?: string }>) {
  return <span className="design-empty" title={title}>vuoto</span>;
}
