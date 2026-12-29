import { useEffect, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";

import { designTarget } from "../../app/designTargets";
import { StudioApiError } from "../../api/studio";
import {
  readDesignRequirements, saveDesignRequirement, setDesignRequirementActive,
  type DesignNumber, type DesignRequirementsRead, type RequirementCheck, type RequirementOperator, type RequirementSource
} from "../../api/designRequirements";
import { barPosition, countLabel, findNumbers, judge, readNumber, ambiguousNumber, shown, shownBeside, shownLimit, SIGN, SOURCE_LABEL, unitShown, VERDICT_LABEL } from "./requirementsLogic";
import "./designRequirements.css";

const POLL_MS = 30_000;
// The browser's own words for "no answer" are English; a refusal from JarvisOS already explains itself.
const said = (cause: unknown, fallback: string) => cause instanceof StudioApiError && !cause.message.startsWith("Request failed") ? cause.message : fallback;
type Editing = Readonly<{ number: DesignNumber; row?: RequirementCheck }>;

/** The form for one requirement: the number stays in sight and the verdict is said before saving. */
export function RequirementForm({ editing, busy, onSave, onBack }: Readonly<{
  editing: Editing; busy: boolean; onBack: () => void;
  onSave: (body: { operator: RequirementOperator; limit: number; margin_percent: number; reason: string }) => void;
}>) {
  const { number } = editing;
  // The result now comes in another kind of unit: the old limit means nothing, so it is asked again.
  const changedUnit = editing.row?.verdict === "unit_mismatch";
  const row = editing.row;
  const [operator, setOperator] = useState<RequirementOperator>(row?.operator ?? "<=");
  const [limit, setLimit] = useState(row && !changedUnit ? String(row.limit).replace(".", ",") : "");
  const [margin, setMargin] = useState(row ? String(row.margin_percent).replace(".", ",") : "10");
  const [reason, setReason] = useState(row?.reason ?? "");
  const unit = row && !changedUnit ? row.unit : number.unit;
  const value = row && row.value !== null ? row.value : number.value;
  const limitValue = readNumber(limit);
  const marginValue = margin.trim() ? readNumber(margin) : 0;
  const marginOk = marginValue !== null && marginValue >= 0 && marginValue <= 90;
  const verdict = limitValue !== null && marginOk ? judge(value, operator, limitValue, marginValue) : null;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (limitValue !== null && marginOk) onSave({ operator, limit: limitValue, margin_percent: marginValue, reason: reason.trim() });
  };
  return <form className="requirement-form" onSubmit={submit}>
    <p className="requirement-form__number"><span>{number.where} · {number.label}</span><strong>{shown(value, unit)}</strong><small>oggi</small></p>
    <div className="requirement-form__sign" role="group" aria-label="Deve essere">
      {(["<=", ">="] as const).map((item) => <button key={item} type="button" aria-pressed={operator === item} onClick={() => setOperator(item)}>{SIGN[item]}</button>)}
    </div>
    <div className="requirement-form__fields">
      <label>Limite{unitShown(unit) ? ` (${unitShown(unit)})` : ""}<input autoFocus inputMode="decimal" value={limit} onChange={(event) => setLimit(event.target.value)} aria-invalid={Boolean(limit) && limitValue === null} /></label>
      <label>Margine (%)<input inputMode="decimal" value={margin} onChange={(event) => setMargin(event.target.value)} aria-invalid={!marginOk} /></label>
    </div>
    <label>Perché<input value={reason} maxLength={1000} placeholder="facoltativo" onChange={(event) => setReason(event.target.value)} /></label>
    <p className="requirement-form__verdict" data-verdict={verdict ?? undefined} role="status">{ambiguousNumber(limit) ? `Scrivi ${limit.trim().replace(".", "")} oppure ${limit.trim().replace(".", ",")}` : verdict ? `Con il risultato di oggi: ${VERDICT_LABEL[verdict].toLowerCase()}` : " "}</p>
    <div className="requirement-form__actions">
      <button type="button" onClick={onBack}>Indietro</button>
      <button type="submit" className="requirement-form__save" disabled={busy || limitValue === null || !marginOk}>Salva</button>
    </div>
  </form>;
}

export function RequirementRow({ row, busy, onOpen, onEdit, onRemove }: Readonly<{
  row: RequirementCheck; busy: boolean; onOpen: () => void; onEdit?: () => void; onRemove: () => void;
}>) {
  const bar = row.value === null ? null : barPosition(row.value, row.operator, row.limit);
  return <li className="requirement" data-verdict={row.verdict}>
    <button type="button" className="requirement__open" onClick={onOpen} title={`Apri ${SOURCE_LABEL[row.source]}`}>
      <span>{row.where} · {row.label}</span><em>{VERDICT_LABEL[row.verdict]}</em>
    </button>
    <p className="requirement__value"><strong>{row.value === null ? "—" : shownBeside(row.value, row.unit, row.limit)}</strong>
      <span>{SIGN[row.operator]} {shownLimit(row.limit, row.unit)}{row.margin_percent ? `, margine ${shown(row.margin_percent, "%")}` : ""}</span></p>
    {bar !== null ? <span className="requirement__bar" aria-hidden="true"><i style={{ width: `${bar}%` }} /></span> : null}
    {row.stale ? <p className="requirement__note">Il progetto è cambiato dopo questo calcolo: da rifare</p> : null}
    {row.caution ? <p className="requirement__note">{row.caution[0].toUpperCase() + row.caution.slice(1)}</p> : null}
    {row.reason ? <p className="requirement__reason">{row.reason}</p> : null}
    <p className="requirement__actions">{onEdit ? <button type="button" disabled={busy} onClick={onEdit}>Modifica</button> : null}<button type="button" disabled={busy} onClick={onRemove}>Togli</button></p>
  </li>;
}

export default function DesignRequirements({ projectId, versionId, place, onOpen, onRows, openSignal = 0 }: Readonly<{
  projectId: string; versionId: string; place: string; onOpen: (source: RequirementSource, componentId: string | null) => void;
  /** Hands the checked requirements to the page, so a flowsheet node can show its own. */
  onRows?: (rows: RequirementCheck[]) => void;
  /** Each increase opens the panel (a click on a mark on the flowsheet). */
  openSignal?: number;
}>) {
  const [data, setData] = useState<DesignRequirementsRead | null>(null);
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [removed, setRemoved] = useState<RequirementCheck | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  // A read that started before a save must not put the old list back.
  const generation = useRef(0);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      if (document.visibilityState === "visible") {
        const mine = generation.current;
        try { const next = await readDesignRequirements(projectId, versionId); if (live && mine === generation.current) { setData(next); setError(null); } }
        catch (cause) { if (live && open) setError(said(cause, "JarvisOS non risponde: riprovo da solo")); }
      }
      if (live) timer = setTimeout(() => void poll(), POLL_MS);
    };
    void poll();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [projectId, versionId, place, open]);

  useEffect(() => { onRows?.(data?.requirements ?? []); }, [data, onRows]);
  // The panel belongs to the page it was opened on, and Esc closes it wherever the focus is.
  const page = place.split(":")[0];
  useEffect(() => { setOpen(false); setChoosing(false); setEditing(null); setError(null); }, [page]);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && !event.defaultPrevented) { setOpen(false); setChoosing(false); setEditing(null); setError(null); } };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  useEffect(() => { if (openSignal > 0) { setOpen(true); setChoosing(false); setEditing(null); } }, [openSignal]);

  // The button that was pressed is gone after a save or a removal: keep the keyboard (and Esc) in the panel.
  useEffect(() => { if (open && !choosing && !editing) panel.current?.focus(); }, [open, choosing, editing, removed]);

  const close = () => { setOpen(false); setChoosing(false); setEditing(null); setError(null); button.current?.focus(); };
  const back = () => { if (editing) { setEditing(null); setChoosing(!editing.row); } else if (choosing) setChoosing(false); else close(); };
  const change = async (work: () => Promise<DesignRequirementsRead>, done: () => void) => {
    setBusy(true); setError(null); generation.current += 1;
    try { setData(await work()); done(); }
    catch (cause) { setError(said(cause, "Non salvato: JarvisOS non ha risposto, riprova")); }
    finally { generation.current += 1; setBusy(false); }
  };

  const rows = data?.requirements ?? [];
  const numbers = data?.numbers ?? [];
  const count = countLabel(rows);
  const found = findNumbers(numbers, text);
  return <>
    <button ref={button} type="button" className="design-requirements__button" aria-expanded={open} {...designTarget("design.requirements")}
      onClick={() => (open ? close() : setOpen(true))}>Requisiti{count ? <span data-verdict={count.tone}>{count.text}</span> : null}</button>
    {open && button.current ? createPortal(<aside ref={panel} tabIndex={-1} className="design-requirements" aria-label="Requisiti" onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); back(); } }}>
      <header><h2>{editing ? (editing.row ? "Modifica requisito" : "Nuovo requisito") : choosing ? "Su quale risultato?" : "Requisiti"}</h2>
        <button type="button" onClick={close} aria-label="Chiudi">×</button></header>
      {error ? <p role="alert" className="design-requirements__error">{error}</p> : null}
      {editing ? <RequirementForm key={editing.row?.id ?? editing.number.key} editing={editing} busy={busy} onBack={back}
        onSave={(body) => void change(() => saveDesignRequirement(projectId, versionId, { ...body, key: editing.number.key, unit: editing.row && editing.row.verdict !== "unit_mismatch" ? editing.row.unit : editing.number.unit }, editing.row?.id),
          () => { setEditing(null); setChoosing(false); setText(""); })} />
        : choosing ? <>
          <input type="search" autoFocus value={text} onChange={(event) => setText(event.target.value)} placeholder="Cerca: pompa, pressione, costo…" aria-label="Cerca un risultato" />
          <ul className="design-requirements__numbers">{found.map((item) => <li key={item.key}><button type="button" onClick={() => setEditing({ number: item })}>
            <span>{item.where} · {item.label}</span><strong>{shown(item.value, item.unit)}</strong></button></li>)}</ul>
          {!found.length ? <p className="design-requirements__empty">{numbers.length ? "Nessun risultato con queste parole" : "Prima serve un calcolo: i requisiti si impostano su un risultato"}</p> : null}
          <button type="button" onClick={back}>Indietro</button>
        </> : <>
          {removed ? <p className="design-requirements__removed" role="status">Tolto: {removed.where} · {removed.label} <button type="button" disabled={busy}
            onClick={() => void change(() => setDesignRequirementActive(projectId, versionId, removed.id, true), () => setRemoved(null))}>Annulla</button></p> : null}
          {rows.length ? <ul className="design-requirements__list">{rows.map((row) => { const number = numbers.find((item) => item.key === row.key); return <RequirementRow key={row.id} row={row} busy={busy}
            onOpen={() => onOpen(row.source, row.component_id)} onEdit={number ? () => setEditing({ number, row }) : undefined}
            onRemove={() => void change(() => setDesignRequirementActive(projectId, versionId, row.id, false), () => setRemoved(row))} />; })}</ul>
            : data ? <p className="design-requirements__empty">Nessun requisito: calcola, poi scegli un risultato e digli cosa deve rispettare</p> : <p className="design-requirements__empty">Leggo…</p>}
          {data?.unreadable.length ? <p className="requirement__note">Non letti: {data.unreadable.join(", ")}</p> : null}
          <button type="button" className="requirement-form__save" onClick={() => { setRemoved(null); setChoosing(true); }}>Nuovo requisito</button>
        </>}
    </aside>, button.current.closest(".design-project") ?? document.body) : null}
  </>;
}
