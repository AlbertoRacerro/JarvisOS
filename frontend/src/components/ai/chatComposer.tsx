import { useRef, type KeyboardEvent, type RefObject } from "react";
import { Microphone, Paperclip, Stop } from "@phosphor-icons/react";

import type { Effort } from "../../api/chatTools";
import type { DictationState } from "../bubu/useDictation";
import type { ChatAttachments } from "./chatAttachments";

const EFFORTS: { value: Effort; label: string; hint: string }[] = [
  { value: "low", label: "Basso", hint: "Risposte veloci" },
  { value: "medium", label: "Medio", hint: "Ragiona di più prima di rispondere" },
  { value: "high", label: "Alto", hint: "Il più lento, per i problemi difficili" }
];
const EFFORT_STORAGE_KEY = "jarvisos.jarvis.effort";

export function storedEffort(): Effort | null {
  try { return EFFORTS.find((item) => item.value === window.localStorage.getItem(EFFORT_STORAGE_KEY))?.value ?? null; } catch { return null; }
}
export function storeEffort(effort: Effort | null): void {
  try { if (effort) window.localStorage.setItem(EFFORT_STORAGE_KEY, effort); else window.localStorage.removeItem(EFFORT_STORAGE_KEY); } catch { /* preference only */ }
}

/** How hard the model thinks: one glance, one click. No level chosen means the model decides for each question. */
export function EffortControl({ value, onChange }: Readonly<{ value: Effort | null; onChange(effort: Effort | null): void }>) {
  const chosen = EFFORTS.findIndex((item) => item.value === value);
  const move = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const step = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }[event.key];
    const to = index + (step ?? 0);
    if (step !== undefined) event.preventDefault();
    if (step === undefined || to < -1 || to >= EFFORTS.length) return;
    onChange(EFFORTS[to]?.value ?? null);
    (event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>("[role=radio]")[to + 1])?.focus();
  };
  return <div className="jarvis-effort" role="radiogroup" aria-label="Quanto ragionare">
    <span aria-hidden="true">Effort</span>
    <button type="button" role="radio" aria-checked={chosen < 0} tabIndex={chosen < 0 ? 0 : -1} onKeyDown={(event) => move(event, -1)}
      className={`jarvis-effort__auto${chosen < 0 ? " is-chosen" : ""}`} title="Auto: decide il modello quanto serve per ogni domanda" onClick={() => onChange(null)}>Auto</button>
    {EFFORTS.map((item, index) => <button key={item.value} type="button" role="radio" aria-checked={index === chosen} tabIndex={index === chosen ? 0 : -1} onKeyDown={(event) => move(event, index)}
      className={index <= chosen ? "is-filled" : undefined} aria-label={item.label} title={`${item.label}: ${item.hint}`} onClick={() => onChange(item.value)}><i aria-hidden="true" /></button>)}
    <span className="jarvis-effort__name">{EFFORTS[chosen]?.label}</span>
  </div>;
}

export function AttachButton({ attachments, disabled }: Readonly<{ attachments: ChatAttachments; disabled: boolean }>) {
  const input = useRef<HTMLInputElement | null>(null);
  return <>
    <button type="button" className="jarvis-tool-button" disabled={disabled} aria-label="Allega immagini o file" title="Allega immagini, PDF, Word, Excel o testi (puoi anche incollarli o trascinarli qui)" onClick={() => input.current?.click()}><Paperclip size={17} aria-hidden="true" /></button>
    <input ref={input} type="file" multiple hidden onChange={(event) => { attachments.add(event.target.files ?? []); event.target.value = ""; }} />
  </>;
}

export function DictateButton({ dictation, disabled }: Readonly<{ dictation: DictationState & { toggle(): void }; disabled: boolean }>) {
  const label = !dictation.supported ? "Dettatura non disponibile" : dictation.listening ? "Ferma e scrivi quello che ho detto" : "Detta (su questo computer)";
  return <button type="button" className={`jarvis-tool-button${dictation.listening ? " is-recording" : ""}`} aria-pressed={dictation.listening}
    disabled={disabled || !dictation.supported || dictation.writing} aria-label={label} title={label} onClick={dictation.toggle}><Microphone size={17} weight={dictation.listening ? "fill" : "regular"} aria-hidden="true" /></button>;
}

export function StopButton({ onStop, stopping, buttonRef }: Readonly<{ onStop(): void; stopping: boolean; buttonRef?: RefObject<HTMLButtonElement> }>) {
  const label = stopping ? "Mi fermo…" : "Ferma la risposta";
  return <button ref={buttonRef} type="button" className="jarvis-send jarvis-send--stop" disabled={stopping} aria-label={label} title={label} onClick={onStop}><Stop size={14} weight="fill" aria-hidden="true" /></button>;
}
