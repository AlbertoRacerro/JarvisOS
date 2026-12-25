import { useCallback, useEffect, useRef, useState } from "react";
import { BookmarkSimple } from "@phosphor-icons/react";

import { dropKept, keepAnswer, listKept, type KeptAnswer } from "../../api/chatTools";
import { firstWords, MAX_KEPT_CHARS, sentByDefault, splitAnswer } from "./chatPresentation";

export type KeptAnswers = ReturnType<typeof useKeptAnswers>;

/** The project's kept answers, and which of them go with the next message. */
export function useKeptAnswers(workspaceId: string | null) {
  const [items, setItems] = useState<KeptAnswer[]>([]);
  const [chosen, setChosen] = useState<Record<string, boolean>>({});
  const owner = useRef(workspaceId);
  owner.current = workspaceId;
  const refresh = useCallback(() => {
    if (!workspaceId) return;
    void listKept(workspaceId).then((found) => { if (owner.current === workspaceId) setItems(found); }).catch(() => {});
  }, [workspaceId]);
  useEffect(() => { setItems([]); setChosen({}); refresh(); }, [refresh]);
  const sent = sentByDefault(items, chosen);
  return {
    items, sent, refresh,
    choose: (id: string, on: boolean) => setChosen((current) => ({ ...current, [id]: on })),
    keep: async (threadId: string, interactionId: string, title: string, text: string) => {
      if (!workspaceId) return;
      const kept = await keepAnswer(workspaceId, threadId, interactionId, title, text);
      if (owner.current === workspaceId) setItems((list) => [kept, ...list.filter((item) => item.id !== kept.id)]);
    },
    drop: async (id: string) => {
      if (!workspaceId) return;
      await dropKept(workspaceId, id);
      setItems((list) => list.filter((item) => item.id !== id));
    }
  };
}

const showInFull = (form: HTMLFormElement | null) => form?.scrollIntoView({ block: "nearest" });

/** Keep an answer as a decision of the project: shorten it, then it goes with the next questions. */
export function KeepAnswer({ kept, threadId, interactionId, question, answer }: Readonly<{ kept: KeptAnswers; threadId: string; interactionId: string; question: string; answer: string }>) {
  const existing = kept.items.find((item) => item.interaction_id === interactionId);
  const [draft, setDraft] = useState<{ title: string; text: string } | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = (work: () => Promise<void>) => {
    setBusy(true); setFailure(null);
    void work().then(() => setDraft(null)).catch((error: unknown) => setFailure(error instanceof Error ? error.message : "Non riesco a salvarla.")).finally(() => setBusy(false));
  };
  if (existing) return <button type="button" className="jarvis-link-button jarvis-keep is-kept" disabled={busy} title={`Tenuta come “${existing.title}”. Clicca per non tenerla più.`} onClick={() => run(() => kept.drop(existing.id))}><BookmarkSimple size={13} weight="fill" aria-hidden="true" />{failure ?? "Tenuta"}</button>;
  if (!draft) return <button type="button" className="jarvis-link-button jarvis-keep" title="Tienila come decisione del progetto: Jarvis la saprà nelle prossime conversazioni" onClick={() => setDraft({ title: firstWords(question, 80), text: firstWords(splitAnswer(answer).lead, MAX_KEPT_CHARS) })}><BookmarkSimple size={13} aria-hidden="true" />Tieni</button>;
  return <form ref={showInFull} className="jarvis-keep-form" aria-label="Tieni questa risposta" onSubmit={(event) => { event.preventDefault(); run(() => kept.keep(threadId, interactionId, draft.title.trim(), draft.text.trim())); }}>
    <label className="jarvis-sidecar__field"><span>Titolo</span><input value={draft.title} maxLength={120} autoFocus onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
    <label className="jarvis-sidecar__field"><span>Cosa tenere <small>{MAX_KEPT_CHARS - draft.text.length} caratteri</small></span><textarea value={draft.text} rows={5} maxLength={MAX_KEPT_CHARS} onChange={(event) => setDraft({ ...draft, text: event.target.value })} /></label>
    {failure ? <p className="jarvis-bubble__notice" role="alert">{failure}</p> : null}
    <div className="jarvis-escalation-card__actions">
      <button type="submit" className="jarvis-primary-button" disabled={busy || !draft.title.trim() || !draft.text.trim()}>Tieni</button>
      <button type="button" className="jarvis-link-button" onClick={() => { setDraft(null); setFailure(null); }}>Annulla</button>
    </div>
  </form>;
}
