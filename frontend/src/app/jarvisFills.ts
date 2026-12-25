// Which boxes of an ordinary page Jarvis changed: the page before against the page after, box by box.
export type Box = Readonly<{ key: string; value: string; label: string }>;

/** The boxes to point at, in the order they are read on the page. An empty box that appeared is no news. */
export function changedBoxes(before: readonly Box[], after: readonly Box[]): Box[] {
  const old = new Map(before.map((box) => [box.key, box.value]));
  return after.filter((box) => (old.has(box.key) ? old.get(box.key) !== box.value : box.value !== ""));
}
