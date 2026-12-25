import { useCallback, useRef, useState } from "react";
import { File as FileIcon, X } from "@phosphor-icons/react";

import { extractFile } from "../../api/chatTools";

export type ChatAttachment = Readonly<{
  id: string; name: string; kind: "image" | "file"; state: "reading" | "ready" | "failed";
  dataUrl?: string; text?: string; note?: string; announced?: boolean;
}>;
export type ChatAttachments = ReturnType<typeof useChatAttachments>;

export const MAX_CHAT_IMAGES = 2;
export const MAX_CHAT_FILES = 4;
const MAX_IMAGE_SIDE = 1600;

async function readImage(file: File): Promise<string> {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  const context = canvas.getContext("2d")!;
  context.fillStyle = "#fff"; // transparent drawings stay readable as JPEG
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas.toDataURL("image/jpeg", 0.9);
}

/** Images go with one message; files stay with the conversation until removed. */
export function useChatAttachments() {
  const [items, setItems] = useState<ChatAttachment[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const current = useRef(items);
  current.current = items;
  const nextId = useRef(0);
  const owner = useRef<string | null>(null);
  const stash = useRef(new Map<string | null, ChatAttachment[]>());

  const add = useCallback((files: Iterable<File>) => {
    setNotice(null);
    let images = current.current.filter((item) => item.kind === "image").length;
    let texts = current.current.length - images;
    for (const file of files) {
      const kind = file.type.startsWith("image/") ? "image" : "file";
      if (kind === "image" ? images >= MAX_CHAT_IMAGES : texts >= MAX_CHAT_FILES) {
        setNotice(kind === "image" ? `At most ${MAX_CHAT_IMAGES} images per message.` : `At most ${MAX_CHAT_FILES} files at a time.`);
        continue;
      }
      if (kind === "image") images += 1; else texts += 1;
      const id = `a${++nextId.current}`;
      const name = file.name || (kind === "image" ? "image" : "file");
      setItems((list) => [...list, { id, name, kind, state: "reading" }]);
      const settle = (change: Partial<ChatAttachment>) => {
        const apply = (list: ChatAttachment[]) => list.map((item) => item.id === id ? { ...item, ...change } : item);
        setItems(apply);
        for (const [conversation, list] of stash.current) stash.current.set(conversation, apply(list)); // it was left meanwhile
      };
      if (kind === "image") void readImage(file).then((dataUrl) => settle({ state: "ready", dataUrl })).catch(() => settle({ state: "failed", note: "Non riesco a leggere questa immagine." }));
      else void extractFile(file)
        .then((found) => settle({ state: "ready", text: found.text, name: found.name, note: [found.pages ? `${found.pages} page${found.pages === 1 ? "" : "s"}` : null, found.truncated ? "only the first part fits" : null].filter(Boolean).join(" · ") }))
        .catch((error: unknown) => settle({ state: "failed", note: error instanceof Error ? error.message : "Non riesco a leggere questo file." }));
    }
  }, []);
  const remove = useCallback((id: string) => { setNotice(null); setItems((list) => list.filter((item) => item.id !== id)); }, []);
  const clear = useCallback(() => { setNotice(null); setItems([]); stash.current.clear(); }, []);
  /** Each conversation keeps its own files. */
  const follow = useCallback((conversation: string | null) => {
    if (conversation === owner.current) return;
    stash.current.set(owner.current, current.current.filter((item) => item.state !== "failed"));
    owner.current = conversation;
    setNotice(null);
    setItems(stash.current.get(conversation) ?? []);
  }, []);
  /** The new conversation has just been given its name. */
  const adopt = useCallback((conversation: string) => { owner.current = conversation; stash.current.delete(null); }, []);
  /** After a message has gone: its images are done, its files stay available to the next questions. */
  const sent = useCallback(() => setItems((list) => list.flatMap((item) => item.state === "reading" ? [item] : item.kind === "file" && item.state === "ready" ? [{ ...item, announced: true }] : [])), []);
  const restore = useCallback((back: readonly ChatAttachment[]) => setItems((list) => [...list, ...back.filter((item) => !list.some((other) => other.id === item.id))]), []);
  return { items, notice, add, remove, clear, sent, restore, follow, adopt, busy: items.some((item) => item.state === "reading") };
}

export function AttachmentChips({ attachments, warning }: Readonly<{ attachments: ChatAttachments; warning: string | null }>) {
  const { items, notice, remove } = attachments;
  if (!items.length && !notice) return null;
  return <div className="jarvis-attachments">
    {items.map((item) => <span key={item.id} className={`jarvis-attachment jarvis-attachment--${item.state}`}
      title={[item.name, item.note, item.kind === "file" && item.state === "ready" ? "stays with this conversation until you remove it" : null].filter(Boolean).join(" · ")}>
      {item.dataUrl ? <img src={item.dataUrl} alt="" /> : <FileIcon size={15} aria-hidden="true" />}
      <span className="jarvis-attachment__name">{item.name}</span>
      {item.state !== "ready" ? <small role="status">{item.state === "reading" ? "reading…" : item.note}</small> : item.note ? <small>{item.note}</small> : null}
      <button type="button" aria-label={`Togli ${item.name}`} title="Togli" onClick={() => remove(item.id)}><X size={12} aria-hidden="true" /></button>
    </span>)}
    {notice || warning ? <small className="jarvis-attachments__notice" role="status">{notice ?? warning}</small> : null}
  </div>;
}
