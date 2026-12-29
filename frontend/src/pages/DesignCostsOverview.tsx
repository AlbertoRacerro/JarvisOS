import { useState } from "react";
import type { CostHotspot, EconomicsEvaluation, EconomicsModelInput } from "../api/economics";
import {
  headlines, missingPlace, missingText, moneyText, movedBy, numberText, sensitivityRows, signedNumber, spotLabel, spotRow, spotSure,
  type CostDetail, type Sure,
} from "./designCostsLogic";

type Weight = "annuo" | "investimento" | "esercizio" | "tipo";
const WEIGHTS: readonly { id: Weight; label: string }[] = [
  { id: "annuo", label: "Per anno" }, { id: "investimento", label: "Investimento" }, { id: "esercizio", label: "Esercizio" }, { id: "tipo", label: "Per tipo" },
];

const Dot = ({ tone }: Readonly<{ tone: "warn" | "ok" | "empty" }>) => <i className={`design-costs__dot design-costs__dot--${tone}`} aria-hidden="true" />;
const Sureness = ({ sure }: Readonly<{ sure: Sure }>) => sure.word ? <span className={`design-costs__sure design-costs__sure--${sure.tone}`} title="Quanto è sicuro questo numero">{sure.word}</span> : null;
const Empty = () => <p className="design-costs__empty"><Dot tone="empty" />empty</p>;

/** The front of Costi: what it costs, what weighs most, what is missing, what moves the cost. Everything else is one click deeper. */
export default function DesignCostsOverview({ evaluation, model, saved, preview, onOpen }: Readonly<{
  evaluation: EconomicsEvaluation | null; model: EconomicsModelInput; saved: EconomicsEvaluation | null; preview: boolean;
  onOpen: (detail: CostDetail, id?: string | null) => void;
}>) {
  const [weight, setWeight] = useState<Weight>("annuo");
  const currency = evaluation?.currency ?? model.assumptions.currency;
  const big = evaluation ? headlines(evaluation, model, preview ? saved : null) : [];
  const spots: readonly CostHotspot[] = !evaluation ? [] : weight === "annuo" ? evaluation.annualized_hotspots : weight === "investimento" ? evaluation.capex_hotspots
    : weight === "esercizio" ? evaluation.opex_hotspots : evaluation.opex_subcategory_hotspots;
  const side = weight === "investimento" ? "capex" : weight === "esercizio" ? "opex" : "annual";
  const missing = evaluation?.missing_items ?? [];
  const sensitivity = evaluation ? sensitivityRows(evaluation) : [];
  return <div className="design-costs__overview">
    <dl className="design-costs__big" aria-label="Quanto costa">
      {(big.length ? big : [{ id: "investimento", label: "Investimento", unit: currency, value: null, before: null, note: "", sure: { word: "", tone: "none" as const } },
        { id: "esercizio", label: "Esercizio", unit: `${currency}/anno`, value: null, before: null, note: "", sure: { word: "", tone: "none" as const } },
        { id: "totale", label: "Costo annuo totale", unit: `${currency}/anno`, value: null, before: null, note: "", sure: { word: "", tone: "none" as const } },
        { id: "al-kg", label: "Costo al kg", unit: `${currency}/kg`, value: null, before: null, note: "", sure: { word: "", tone: "none" as const } }]).map((card) => {
        const moved = movedBy(card.value, card.before);
        return <div key={card.id} className="design-costs__big-card" data-main={card.id === "totale" ? "" : undefined}>
          <dt>{card.label}</dt>
          <dd>{card.value == null ? <span className="design-costs__empty"><Dot tone="empty" />empty</span> : <><strong>{numberText(card.value)}</strong> <span className="design-costs__unit">{card.unit}</span></>}</dd>
          {moved != null ? <small className="design-costs__moved" role="status">{signedNumber(moved)} dal salvato</small> : <small>{card.note}</small>}
          <Sureness sure={card.sure} />
        </div>;
      })}
    </dl>
    <div className="design-costs__cards">
      <section className="design-costs__card" aria-label="Cosa pesa di più">
        <header>
          <h3>Cosa pesa di più</h3>
          <div className="design-project__segmented" role="group" aria-label="Quale costo">
            {WEIGHTS.map((item) => <button key={item.id} type="button" aria-pressed={weight === item.id} onClick={() => setWeight(item.id)}>{item.label}</button>)}
          </div>
        </header>
        {spots.length ? <ol className="design-costs__bars">
          {spots.map((spot) => {
            const place = weight === "tipo" ? { detail: "opex" as const, id: null } : spotRow(spot, side);
            const sure = weight === "tipo" ? { word: "", tone: "none" as const } : spotSure(spot, model);
            const body = <>
              <span className="design-costs__bar-name">{spotLabel(spot)}</span>
              <span className="design-costs__num">{moneyText(spot.amount, currency)}</span>
              <span className="design-costs__track" aria-hidden="true"><i style={{ width: `${Math.max(2, Math.min(100, spot.share_pct))}%` }} /></span>
              <span className="design-costs__bar-meta"><span className="design-costs__num">{spot.share_pct.toLocaleString("it-IT", { maximumFractionDigits: 1 })}%</span><Sureness sure={sure} /></span>
            </>;
            return <li key={spot.item_id}>{place
              ? <button type="button" className="design-costs__bar" title="Apri la voce" onClick={() => onOpen(place.detail, place.id)}>{body}</button>
              : <div className="design-costs__bar">{body}</div>}</li>;
          })}
        </ol> : <Empty />}
      </section>
      <section className="design-costs__card" aria-label="Cosa manca">
        <header><h3>Cosa manca</h3>{evaluation ? <span className="design-costs__count"><Dot tone={missing.length ? "warn" : "ok"} />{missing.length || "nessuno"}</span> : null}</header>
        {missing.length ? <ul className="design-costs__list" aria-label="Avvisi voci di costo mancanti">
          {missing.map((item, index) => {
            const place = missingPlace(item);
            return <li key={`${item.kind}-${item.item_id ?? item.name}-${index}`}>
              <button type="button" className="design-costs__warning" title="Vai al posto" onClick={() => onOpen(place.detail, place.id)}>{missingText(item)}</button></li>;
          })}
        </ul> : <Empty />}
      </section>
      <section className="design-costs__card" aria-label="Cosa cambia se">
        <header><h3>Cosa cambia se</h3><span className="design-costs__unit">{currency}/kg</span></header>
        {sensitivity.length ? <ol className="design-costs__bars">
          {sensitivity.map((row) => <li key={row.driver}>
            <button type="button" className="design-costs__bar" title="Cambia il driver" onClick={() => onOpen("driver")}>
              <span className="design-costs__bar-name">{row.label} ±{row.pct}%</span>
              <span className="design-costs__num">{numberText(row.low)} – {numberText(row.high)}</span>
              <span className="design-costs__track" aria-hidden="true"><i style={{ width: `${row.width}%` }} /></span>
              <span className="design-costs__bar-meta"><Sureness sure={row.sure} /></span>
            </button></li>)}
        </ol> : <><Empty /><button type="button" className="design-costs__link" onClick={() => onOpen("driver")}>Inserisci i driver</button></>}
      </section>
    </div>
  </div>;
}
