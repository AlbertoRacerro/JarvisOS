import { useEffect, useState } from "react";

import { changedBoxes, type Box } from "../../app/jarvisFills";
import { framePace } from "../../app/jarvisPlayback";
import { listenForJarvisChange } from "../../app/workspaceActionSurface";
import { BubuPointer } from "./BubuPointer";
import { isBubuUi, isRenderable } from "./pageContext";

const WAIT_MS = 8000;
const LOOK_MS = 200;
const here = () => location.pathname + location.search;
const words = (text: string | null | undefined) => (text ?? "").replace(/\s+/g, " ").trim();

/** Boxes first; a page without boxes shows its values in rows. */
function readBoxes(kind: "boxes" | "rows"): Box[] {
  const root = document.querySelector("main") ?? document.body;
  const seen = new Map<string, number>();
  return [...root.querySelectorAll<HTMLElement>(kind === "boxes" ? "input, select, textarea" : "tbody tr, article, dl > div")]
    .filter((element) => !isBubuUi(element) && !element.closest("[data-runs-by-itself]") && (kind === "boxes" || !element.querySelector("input, select, textarea")))
    .map((element) => {
      let name: string, value: string, label = "";
      if (kind === "boxes") {
        const box = element as HTMLInputElement;
        name = element.getAttribute("aria-label") ?? (words(box.labels?.[0]?.textContent) || box.name || box.placeholder || box.type);
        value = box.type === "checkbox" || box.type === "radio" ? String(box.checked) : box instanceof HTMLSelectElement ? words(box.selectedOptions[0]?.textContent) : box.value;
      } else {
        label = words(element.querySelector("strong")?.textContent); // a card says its own title
        name = label || words(element.firstElementChild?.textContent).slice(0, 80);
        const cells = [...element.children].slice(0, 3).map((cell) => words(cell.textContent)).filter(Boolean);
        value = words(element.textContent).includes("manca il dato") ? "" : cells.join(" · ");
      }
      const turn = (seen.get(name) ?? 0) + 1;
      seen.set(name, turn);
      if (value.startsWith("—")) value = ""; // nothing chosen
      const key = `${kind}:${name}:${turn}`;
      element.dataset.jarvisFill = key;
      label ||= value;
      return { key, value, label: label.length > 48 ? `${label.slice(0, 47)}…` : label };
    });
}
const find = (key: string) => [...document.querySelectorAll<HTMLElement>("[data-jarvis-fill]")].find((element) => element.dataset.jarvisFill === key);

/** On every page but the flowsheet, which replays its own drawing: after a change of Jarvis, points at each box it filled in. */
export function JarvisFills() {
  const [play, setPlay] = useState<{ boxes: Box[]; index: number; page: string } | null>(null);

  useEffect(() => {
    let timer = 0;
    let waiting: { boxes: Box[]; rows: Box[] } | null = null; // the page before changes not shown yet
    const typed = new Set<string>(); // boxes the user wrote in since then: theirs, not Jarvis's
    const wrote = (event: Event) => { const key = (event.target as HTMLElement).dataset?.jarvisFill; if (key) typed.add(key); };
    document.addEventListener("input", wrote, true);
    document.addEventListener("change", wrote, true);
    const stop = listenForJarvisChange(() => {
      if (location.pathname === "/design/process") return;
      window.clearInterval(timer);
      const page = here(), since = Date.now();
      if (!waiting) typed.clear();
      const before = waiting ?? { boxes: readBoxes("boxes"), rows: readBoxes("rows") };
      waiting = before;
      let last = "";
      timer = window.setInterval(() => {
        if (here() !== page || Date.now() - since > WAIT_MS) { window.clearInterval(timer); waiting = null; return; }
        const boxes = changedBoxes(before.boxes, readBoxes("boxes")).filter((box) => !typed.has(box.key));
        const found = boxes.length ? boxes : changedBoxes(before.rows, readBoxes("rows")).filter((row) => row.value);
        const now = JSON.stringify(found);
        if (found.length && now === last) {
          window.clearInterval(timer);
          waiting = null;
          // Still pointing at the change before this one: this one comes after it.
          setPlay((current) => (current?.page === page ? { ...current, boxes: [...current.boxes, ...found] } : { boxes: found, index: 0, page }));
        }
        last = now;
      }, LOOK_MS);
    });
    return () => {
      stop();
      window.clearInterval(timer);
      document.removeEventListener("input", wrote, true);
      document.removeEventListener("change", wrote, true);
    };
  }, []);

  useEffect(() => {
    if (!play) return;
    const element = find(play.boxes[play.index].key);
    if (element) {
      element.closest("details:not([open])")?.setAttribute("open", "");
      const place = element.getBoundingClientRect();
      if (place.top < innerHeight * 0.15 || place.bottom > innerHeight * 0.75) element.scrollIntoView({ block: "center" });
    }
    const timer = window.setTimeout(() => setPlay(play.index + 1 < play.boxes.length ? { ...play, index: play.index + 1 } : null), framePace(play.boxes.length));
    const end = (event: Event) => { if (!(event.target instanceof Element && isBubuUi(event.target))) setPlay(null); };
    window.addEventListener("pointerdown", end, true);
    window.addEventListener("keydown", end, true);
    return () => { window.clearTimeout(timer); window.removeEventListener("pointerdown", end, true); window.removeEventListener("keydown", end, true); };
  }, [play]);

  const box = play && here() === play.page ? play.boxes[play.index] : null;
  const element = box ? find(box.key) : undefined;
  if (!play || !box || !element || !isRenderable(element)) return null;
  return <>
    <BubuPointer points={[{ id: box.key, label: box.label }]} />
    <button type="button" className="jarvis-fills" data-testid="jarvis-fills" title="Stop pointing at them" onClick={() => setPlay(null)}>
      Jarvis filled this in · {play.index + 1} of {play.boxes.length} · Skip
    </button>
  </>;
}
