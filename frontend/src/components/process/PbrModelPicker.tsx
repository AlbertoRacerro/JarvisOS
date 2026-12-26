import type { BioCard, BioForm, BioSet } from "../../api/bioModels";
import type { Finding } from "../../api/processDraft";
import { labels, MathTree } from "./BiologyModelLibrary";
import {
  humanDate, missingSetSymbols, nSourceLabel, pbrCardRefusal, PBR_PICKER_FINDING, pinStatus, revisionLabel,
  setMatchesCard, severityWord, shortRevision, verificationChip, type Pin,
} from "./pbrLogic";

const factorIds = (card: BioCard): string[] =>
  Object.values(card.factors).flatMap((value) => (Array.isArray(value) ? value : [value])).filter((id): id is string => typeof id === "string" && id !== "");
const formName = (id: string) => labels[id] ?? "Forma biologica";
const valueLabel: Record<string, string> = {
  mu_max: "Tasso massimo di crescita", k_X: "Estinzione specifica della luce k_X", a: "Biomassa H:C (a)", b: "Biomassa O:C (b)", c: "Biomassa N:C (c)", d: "Biomassa P:C (d)", w_ash: "Frazione di ceneri w_ash",
};
const valueName = (key: string) => valueLabel[key] ?? key.replace(/_/g, " ");

function Chips({ set }: { set: BioSet | undefined }) {
  const entries = Object.entries(set?.values ?? {});
  if (!set) return <p className="draft-hint">Set di parametri non trovato nella libreria.</p>;
  if (!entries.length) return <p className="draft-hint">Nessun valore inserito in questo set.</p>;
  return <ul className="pbr-chips" aria-label={`Verifica dei valori di ${set.name}`}>
    {entries.map(([key, record]) => {
      const state = (record as { display_state?: string; state?: string }).display_state ?? (record as { state?: string }).state;
      const chip = verificationChip(state);
      return <li key={key} className={`pbr-chip pbr-chip--${chip.tone}`}><span>{valueName(key)}</span><strong>{chip.text}</strong></li>;
    })}
  </ul>;
}

export default function PbrModelPicker({ cards, sets, forms, pin, unitTag, findings, loadError, adopting, onPin, onAdoptSet, openLibrary, onReload }: {
  cards: BioCard[]; sets: BioSet[]; forms: BioForm[]; pin: Pin | null | undefined; unitTag: string; findings: Finding[]; loadError: string;
  adopting: boolean; onPin(card: BioCard | null): void; onAdoptSet(card: BioCard, set: BioSet): void; openLibrary(): void; onReload(): void;
}) {
  const pinnedCard = cards.find((card) => card.id === pin?.card_id);
  const setOf = (card: BioCard | undefined) => sets.find((item) => item.id === card?.parameter_set_id);
  const status = pinStatus(pin, pinnedCard, setOf(pinnedCard));
  const picked = findings.filter((finding) => PBR_PICKER_FINDING.test(finding.code));
  const formById = new Map(forms.map((form) => [form.id, form]));
  return <section className="pbr-picker" aria-label="Selettore scheda modello">
    <div className="pbr-picker__head"><h4>Scheda modello di crescita</h4>
      <button type="button" className="pbr-link" onClick={onReload}>Aggiorna</button></div>
    {loadError && <p role="alert" className="pbr-note pbr-note--danger">{loadError}</p>}
    {picked.length > 0 && <ul className="pbr-findings" aria-label={`Segnalazioni modello per ${unitTag}`}>
      {picked.map((finding, index) => { const tone = severityWord(finding.severity); return <li key={`${finding.code}-${index}`} className={`pbr-finding pbr-finding--${tone.tone}`}>
        <strong>{tone.text}</strong> {finding.message}<small>{finding.code}</small></li>; })}
    </ul>}
    {pin ? <div className="pbr-pinned">
      <p><strong>{pinnedCard ? pinnedCard.name : "Scheda fissata non trovata"}</strong>
        <span title={`scheda ${pin.card_id} · revisione ${pin.card_revision} · digest ${pin.card_digest}`}> · fissata {pinnedCard ? revisionLabel(pinnedCard.history, pin.card_revision) : `revisione ${shortRevision(pin.card_revision)}`}</span></p>
      {status.missing && <p className="pbr-note pbr-note--danger" role="alert">Questa scheda non è più nella libreria, quindi il calcolo è bloccato finché non ne scegli un&apos;altra.</p>}
      <button type="button" onClick={() => onPin(null)}>Rimuovi scheda modello</button>
    </div> : <p className="draft-hint">Nessuna scheda modello fissata. Per avviare il calcolo ne serve una.</p>}
    {(status.cardNewer || status.setNewer) && <div className="pbr-note pbr-note--warning" role="status">
      <strong>È disponibile una revisione più recente</strong>
      <ul>{status.changes.map((change) => <li key={change}>{change}</li>)}</ul>
      {status.cardNewer && pinnedCard && <button type="button" onClick={() => onPin(pinnedCard)}>Adotta revisione più recente</button>}
      {status.setNewer && !status.cardNewer && pinnedCard && setOf(pinnedCard) && <>
        <p>Il fissaggio continua a usare la revisione del set di parametri su cui questa scheda è stata creata finché non scegli diversamente. Adottando il nuovo set viene fissata una copia della scheda su {revisionLabel(setOf(pinnedCard)!.history, setOf(pinnedCard)!.revision)}; i risultati diventano non aggiornati fino al prossimo calcolo.</p>
        <button type="button" disabled={adopting} onClick={() => onAdoptSet(pinnedCard, setOf(pinnedCard)!)}>{adopting ? "Adozione in corso…" : "Adotta revisione set più recente"}</button>
        <button type="button" className="pbr-link" onClick={openLibrary}>Sfoglia modelli…</button></>}
    </div>}
    {cards.length === 0 ? <p className="pbr-empty">Nessuna scheda modello — <button type="button" className="pbr-link" onClick={openLibrary}>Sfoglia modelli…</button></p>
      : <ul className="pbr-cards">{cards.map((card) => {
        const set = setOf(card);
        const setCurrent = setMatchesCard(card, set);
        const refusal = pbrCardRefusal(card, formName);
        const missing = setCurrent ? missingSetSymbols(set) : [];
        const isPinned = pin?.card_id === card.id;
        const current = isPinned && !status.cardNewer;
        const reasonId = `pbr-card-reason-${card.id}`;
        return <li key={card.id} className={`pbr-card${isPinned ? " is-pinned" : ""}${refusal ? " is-refused" : ""}`}>
          <h5>{card.name}</h5>
          <p className="pbr-card__meta">La scheda usa il set <strong>{set?.name ?? "non disponibile"}</strong> · {revisionLabel(set?.history, card.parameter_set_revision)}</p>
          {set && !setCurrent && <p className="pbr-note pbr-note--warning">Il set in libreria è ora {revisionLabel(set.history, set.revision)}. I suoi valori attuali e gli stati di verifica non descrivono la revisione fissata da questa scheda. Crea una nuova scheda sull&apos;ultimo set per adottare quei valori.</p>}
          <p className="pbr-card__meta">{nSourceLabel(card.n_source)}</p>
          {refusal && <p id={reasonId} className="pbr-note pbr-note--danger">Non utilizzabile nell&apos;unità PBR: {refusal}.</p>}
          {!refusal && missing.length > 0 && <p className="pbr-note pbr-note--warning">Questo set non ha ancora un valore per {missing.join(", ")}; il calcolo resta bloccato finché non vengono inseriti.</p>}
          <details open={isPinned}><summary>Fattori ed equazioni</summary>
            <ul className="pbr-factors">{factorIds(card).map((id) => <li key={id} className="pbr-factor"><strong>{formName(id)}</strong>
              {formById.get(id) && <div className="bio-equation" aria-label={`Equazione: ${formById.get(id)!.equation_text}`}><MathTree node={formById.get(id)!.equation} /></div>}</li>)}</ul>
          </details>
          <details open={isPinned}><summary>Verifica dei valori {setCurrent ? "fissati" : "attuali in libreria"}</summary>
            {setCurrent ? <Chips set={set} /> : <p className="draft-hint">I valori della revisione fissata non sono disponibili in questo elenco. Apri la libreria dei modelli biologici per ispezionare il set attuale.</p>}
          </details>
          <button type="button" disabled={Boolean(refusal) || current} aria-describedby={refusal ? reasonId : undefined}
            aria-label={`${current ? "Fissata" : "Usa scheda modello"} ${card.name}`}
            title={`scheda ${card.id} · revisione ${card.revision} · ${humanDate(card.history?.[card.history.length - 1]?.created_at as string | undefined)}`}
            onClick={() => onPin(card)}>{current ? "Fissata" : isPinned ? "Fissa di nuovo questa scheda" : "Usa questa scheda"}</button>
        </li>;
      })}</ul>}
  </section>;
}
