import { useState } from "react";
import { X } from "@phosphor-icons/react";

import type { NumberCheck } from "../../api/threads";

/** The ways of working Jarvis understood from the message. While it works, a click takes one back. */
export function WayLabels({ ways, onDrop }: Readonly<{ ways: string[] | undefined; onDrop?: (way: string) => Promise<boolean> }>) {
  const [dropped, setDropped] = useState<string[]>([]);
  const [unheard, setUnheard] = useState(false);
  const shown = (ways ?? []).filter((way) => !dropped.includes(way));
  if (!shown.length) return null;
  const drop = (way: string) => void onDrop?.(way).then((heard) => { setUnheard(!heard); if (heard) setDropped((list) => [...list, way]); }).catch(() => setUnheard(true));
  return <span className="jarvis-ways" data-testid="jarvis-ways">{shown.map((way) => onDrop
    ? <button key={way} type="button" className="jarvis-way" title={`Jarvis understood “${way}”. Click if you did not mean it.`} aria-label={`Not ${way}`} onClick={() => drop(way)}>{way}<X size={10} aria-hidden="true" /></button>
    : <span key={way} className="jarvis-way">{way}</span>)}{unheard && onDrop ? <span className="jarvis-check" role="status">not heard, try again</span> : null}</span>;
}

/** What the check with Python found after the answer. */
export function NumberCheckNote({ check }: Readonly<{ check: NumberCheck | null | undefined }>) {
  if (!check) return null;
  if (check.state === "running") return <p className="jarvis-check" role="status">Ricontrollo i numeri con Python…</p>;
  if (check.state !== "done") return <p className="jarvis-check" title={check.state === "stopped" ? "Interrotto prima della fine" : "Il controllo non ha dato un risultato utilizzabile"}>Numeri non controllati: sono stime</p>;
  const wrong = check.findings.length;
  const title = !wrong && check.conclusion_holds !== false ? "Numeri controllati" : check.conclusion_holds === false ? "La conclusione non regge" : `${wrong} numer${wrong === 1 ? "o" : "i"} da correggere`;
  const tone = !wrong && check.conclusion_holds !== false ? "ok" : "warning";
  return <details className={`jarvis-check jarvis-check--${tone}`} open={check.conclusion_holds === false} data-testid="jarvis-number-check">
    <summary>{title}</summary>
    {check.summary ? <p>{check.summary}</p> : null}
    {wrong ? <ul>{check.findings.map((item) => <li key={`${item.said}-${item.found}`}><s>{item.said}</s> <strong>{item.found}</strong><br />{item.why}</li>)}</ul> : null}
    {check.output ? <details className="jarvis-check__work"><summary>Il calcolo</summary><pre>{check.output}</pre><pre>{check.script}</pre></details> : null}
  </details>;
}
