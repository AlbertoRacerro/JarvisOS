import { useEffect, useState } from "react";
import { getCodingCommitments, type CodingCommitments } from "../../api/client";

const views = [
  { label: "Aperte", key: "open_items", count: "open" },
  { label: "Chiuse con prova", key: "done_items", count: "done" },
  { label: "Riaperte", key: "reopened_items", count: "reopened" },
  { label: "Ferme", key: "stale_items", count: "stale" },
] as const;

export default function CommitmentsPanel() {
  const [data, setData] = useState<CodingCommitments | null>(null);
  const [view, setView] = useState<(typeof views)[number]["key"]>("open_items");
  useEffect(() => {
    let active = true;
    getCodingCommitments().then((result) => { if (active) setData(result); })
      .catch(() => { if (active) setData(null); });
    return () => { active = false; };
  }, []);
  const items = data?.[view] ?? [];
  return <section className="coding-control-section" aria-label="Richieste e regole">
    <header><h3>Richieste e regole</h3><span>Stato delle richieste registrate</span></header>
    {!data?.available ? <p role="status">Registro richieste non disponibile.</p> : <>
      <div role="tablist" aria-label="Stato delle richieste">
        {views.map((option) => <button key={option.key} type="button" role="tab"
          aria-selected={view === option.key} onClick={() => setView(option.key)}>
          {option.label} ({data.counts[option.count]})
        </button>)}
      </div>
      <div role="tabpanel">
        {items.length ? <ul>{items.map((item, index) => <li key={`${view}-${index}`}>
          <strong>{item.summary}</strong><p>{item.status_label} · Area: {item.lane_label} · {item.proof_summary}</p>
          {item.stale_proposal ? <p>{item.stale_proposal}</p> : null}
        </li>)}</ul> : <p>Nessuna richiesta in questa sezione.</p>}
      </div>
      {data.intake_disagreements ? <p>{data.intake_disagreements} punti della revisione da risolvere.</p> : null}
      {data.untraced_count ? <p>{data.untraced_count} lavori senza collegamento a una richiesta.</p> : null}
      <p>Regole attive: {data.counts.rules}</p>
    </>}
  </section>;
}
