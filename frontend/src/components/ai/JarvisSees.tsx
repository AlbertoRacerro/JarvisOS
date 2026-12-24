import type { ReactNode } from "react";
import { Eye, X } from "@phosphor-icons/react";

import { compactTokens, estimateTokens } from "./chatPresentation";

export type SeenItem = Readonly<{
  id: string; label: string; detail?: string | null; text?: string | null; tokens?: number | null;
  /** Left out by the user, but can come back. */
  off?: boolean;
  onRemove?(): void; onAdd?(): void;
}>;

/** Everything that goes with the next message, each part removable. */
export function JarvisSees({ items, children }: Readonly<{ items: SeenItem[]; children?: ReactNode }>) {
  const on = items.filter((item) => !item.off);
  const pageOut = items.some((item) => item.id === "page" && item.off);
  return <details className="jarvis-sees">
    <summary title="Everything that goes with your next message"><Eye size={14} aria-hidden="true" /><strong>Jarvis sees</strong><span>{on.length ? on.map((item) => item.label).join(" · ") : "only your message"}{pageOut ? " · page left out" : ""}</span></summary>
    <div className="jarvis-sees__body">
      <ul>{items.map((item) => <li key={item.id} className={item.off ? "is-off" : undefined}>
        <div className="jarvis-sees__item">
          {item.text ? <details><summary>{item.label}</summary><p>{item.text}</p></details> : <span>{item.label}</span>}
          {item.detail ? <small>{item.detail}</small> : null}
        </div>
        <small>{item.off ? "left out" : item.tokens ?? item.text ? `~${compactTokens(item.tokens ?? estimateTokens(item.text ?? ""))} tokens` : ""}</small>
        {item.off && item.onAdd ? <button type="button" className="jarvis-link-button" onClick={item.onAdd} aria-label={`Add ${item.label}`}>Add</button>
          : item.onRemove ? <button type="button" className="jarvis-icon-button" onClick={item.onRemove} aria-label={`Leave out ${item.label}`} title="Leave out"><X size={12} aria-hidden="true" /></button> : <span />}
      </li>)}</ul>
      {children}
    </div>
  </details>;
}
