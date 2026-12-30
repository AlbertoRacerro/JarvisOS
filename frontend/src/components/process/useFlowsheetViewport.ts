import { useCallback, useEffect, useRef, useState, type MutableRefObject, type PointerEvent as ReactPointerEvent } from "react";

/** Flowsheet-local zoom and pan (spec 181): only the SVG viewBox changes; page zoom never does. */
export type Box = { x: number; y: number; w: number; h: number };
type View = { cx: number; cy: number; zoom: number };
type Gesture = { pointers: Map<number, { x: number; y: number }>; start: View; moved: boolean; distance: number | null };

export const ZOOM_MIN = 0.25;
export const ZOOM_MAX = 4;
const clampZoom = (zoom: number) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom));

/** Seen from this far the text inside a block is too small to read: only the names stay, at a size that can be read. */
const FAR_ZOOM = 0.75;
const NAME_PX = 11;
/** Height, in drawing units, that shows a name at a readable size from far; null when the block's own text can be read. */
export const farNameSize = (zoom: number): number | null => (zoom < FAR_ZOOM ? NAME_PX / zoom : null);

export const FLOWSHEET_UNIT_W = 76;
export const FLOWSHEET_UNIT_H = 44;
export const FLOWSHEET_STREAM_R = 7;
export const FLOWSHEET_STREAM_BOX_W = 56;
export const FLOWSHEET_STREAM_BOX_H = 44;
export const FLOWSHEET_MARGIN_X = 36;
export const FLOWSHEET_MARGIN_Y = 36;
export const FLOWSHEET_GRID_ORIGIN_X = 110;
export const FLOWSHEET_GRID_ORIGIN_Y = 95;
export const FLOWSHEET_GRID_STEP_X = 210;
export const FLOWSHEET_GRID_STEP_Y = 120;
export const FLOWSHEET_GRID_COLS = 5;

export type LayoutBox = { x: number; y: number; w: number; h: number };
export type LayoutNode = LayoutBox & { id: string; kind: "unit" | "stream" };
export type LayoutEdge = { sourceId: string; targetId: string };

/** True when two center-anchored boxes overlap (including optional clearance margins). */
export function boxesOverlap(a: LayoutBox, b: LayoutBox, marginX = 0, marginY = 0): boolean {
  return (
    Math.abs(a.x - b.x) < (a.w + b.w) / 2 + marginX &&
    Math.abs(a.y - b.y) < (a.h + b.h) / 2 + marginY
  );
}

/** Finds the first grid position that does not overlap any existing node box. */
export function findNonOverlappingSpot(
  existing: ReadonlyArray<LayoutBox>,
  size: { w: number; h: number },
  preferredY = FLOWSHEET_GRID_ORIGIN_Y,
  marginX = FLOWSHEET_MARGIN_X,
  marginY = FLOWSHEET_MARGIN_Y,
): { x: number; y: number } {
  const stepX = Math.max(FLOWSHEET_GRID_STEP_X, size.w + marginX * 2);
  const stepY = Math.max(FLOWSHEET_GRID_STEP_Y, size.h + marginY * 2);
  for (let index = 0; index < existing.length + FLOWSHEET_GRID_COLS * 4; index += 1) {
    const col = index % FLOWSHEET_GRID_COLS;
    const row = Math.floor(index / FLOWSHEET_GRID_COLS);
    const candidate: LayoutBox = {
      x: Math.round(FLOWSHEET_GRID_ORIGIN_X + col * stepX),
      y: Math.round(preferredY + row * stepY),
      w: size.w,
      h: size.h,
    };
    if (!existing.some((other) => boxesOverlap(candidate, other, marginX, marginY))) {
      return { x: candidate.x, y: candidate.y };
    }
  }
  const maxY = existing.reduce((acc, item) => Math.max(acc, item.y + item.h / 2), preferredY);
  return { x: FLOWSHEET_GRID_ORIGIN_X, y: Math.round(maxY + size.h / 2 + marginY) };
}

/** Separates any overlapping node boxes so every pair has at least (marginX, marginY) clearance. */
export function resolveOverlaps(
  nodes: ReadonlyArray<LayoutNode>,
  marginX = FLOWSHEET_MARGIN_X,
  marginY = FLOWSHEET_MARGIN_Y,
): Record<string, { x: number; y: number }> {
  if (!nodes.length) return {};
  const working = nodes.map((node, index) => ({ ...node, _idx: index }));
  // Relax without wall clamping so clusters near the origin never oscillate against a boundary.
  for (let pass = 0; pass < 200; pass += 1) {
    let moved = false;
    for (let i = 0; i < working.length; i += 1) {
      for (let j = i + 1; j < working.length; j += 1) {
        const a = working[i];
        const b = working[j];
        const reqX = (a.w + b.w) / 2 + marginX;
        const reqY = (a.h + b.h) / 2 + marginY;
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const overlapX = reqX - Math.abs(dx);
        const overlapY = reqY - Math.abs(dy);
        if (overlapX <= 0 || overlapY <= 0) continue;
        moved = true;
        if (overlapX <= overlapY) {
          const dir = dx === 0 ? ((i + j) % 2 === 0 ? 1 : -1) : Math.sign(dx);
          const shift = Math.ceil(overlapX / 2) + 1;
          a.x -= dir * shift;
          b.x += dir * shift;
        } else {
          const dir = dy === 0 ? ((i + j) % 2 === 0 ? 1 : -1) : Math.sign(dy);
          const shift = Math.ceil(overlapY / 2) + 1;
          a.y -= dir * shift;
          b.y += dir * shift;
        }
      }
    }
    if (!moved) break;
  }
  // Deterministic fallback if a dense cluster still has any overlap after relaxation.
  const accepted: LayoutBox[] = [];
  for (const node of working) {
    if (accepted.some((other) => boxesOverlap(node, other, marginX, marginY))) {
      const spot = findNonOverlappingSpot(accepted, { w: node.w, h: node.h }, FLOWSHEET_GRID_ORIGIN_Y, marginX, marginY);
      node.x = spot.x;
      node.y = spot.y;
    }
    accepted.push({ x: node.x, y: node.y, w: node.w, h: node.h });
  }
  // Shift the whole layout into positive coordinates once after convergence (preserves all pairwise clearances).
  const minLeft = Math.min(...working.map((n) => n.x - n.w / 2));
  const minTop = Math.min(...working.map((n) => n.y - n.h / 2));
  const shiftX = minLeft < 24 ? Math.ceil(24 - minLeft) : 0;
  const shiftY = minTop < 24 ? Math.ceil(24 - minTop) : 0;
  return Object.fromEntries(
    working.map((node) => [node.id, { x: Math.round(node.x + shiftX), y: Math.round(node.y + shiftY) }]),
  );
}

/** Computes a clean left-to-right non-overlapping layout for all flowsheet nodes. */
export function autoLayoutFlowsheet(
  nodes: ReadonlyArray<LayoutNode>,
  edges: ReadonlyArray<LayoutEdge> = [],
  marginX = FLOWSHEET_MARGIN_X,
  marginY = FLOWSHEET_MARGIN_Y,
): Record<string, { x: number; y: number }> {
  if (!nodes.length) return {};
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const outgoing = new Map<string, string[]>();
  const indegree = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  let validEdgeCount = 0;
  for (const edge of edges) {
    if (!byId.has(edge.sourceId) || !byId.has(edge.targetId) || edge.sourceId === edge.targetId) continue;
    const list = outgoing.get(edge.sourceId) ?? [];
    if (!list.includes(edge.targetId)) {
      list.push(edge.targetId);
      outgoing.set(edge.sourceId, list);
      indegree.set(edge.targetId, (indegree.get(edge.targetId) ?? 0) + 1);
      validEdgeCount += 1;
    }
  }

  const layer = new Map<string, number>();
  if (validEdgeCount === 0) {
    // Disconnected flowsheet: wrap nodes into a clean multi-column grid rather than one vertical stack.
    const sorted = [...nodes].sort((a, b) => a.y - b.y || a.x - b.x);
    sorted.forEach((node, index) => {
      layer.set(node.id, index % FLOWSHEET_GRID_COLS);
    });
  } else {
    const queue = nodes
      .filter((n) => (indegree.get(n.id) ?? 0) === 0)
      .sort((a, b) => a.x - b.x || a.y - b.y)
      .map((n) => n.id);
    for (const id of queue) layer.set(id, 0);

    let head = 0;
    while (head < queue.length) {
      const id = queue[head++];
      const currentLayer = layer.get(id) ?? 0;
      for (const nextId of outgoing.get(id) ?? []) {
        layer.set(nextId, Math.max(layer.get(nextId) ?? 0, currentLayer + 1));
        const nextDeg = (indegree.get(nextId) ?? 1) - 1;
        indegree.set(nextId, nextDeg);
        if (nextDeg <= 0) queue.push(nextId);
      }
    }

    // Assign any remaining cycle nodes sequentially across columns and propagate to their downstream targets (e.g. products).
    let nextCol = layer.size ? Math.max(...layer.values()) + 1 : 0;
    const unplaced = nodes.filter((n) => !layer.has(n.id)).sort((a, b) => a.x - b.x || a.y - b.y);
    for (const node of unplaced) {
      if (layer.has(node.id)) continue;
      // Walk forward along outgoing edges to give cycle members sequential left-to-right columns.
      const cycleQueue: string[] = [node.id];
      layer.set(node.id, nextCol++);
      while (cycleQueue.length) {
        const cur = cycleQueue.shift()!;
        const curCol = layer.get(cur)!;
        for (const nextId of outgoing.get(cur) ?? []) {
          if (!layer.has(nextId)) {
            layer.set(nextId, curCol + 1);
            nextCol = Math.max(nextCol, curCol + 2);
            cycleQueue.push(nextId);
          }
        }
      }
    }
  }

  const columns = new Map<number, LayoutNode[]>();
  for (const node of nodes) {
    const col = layer.get(node.id) ?? 0;
    const group = columns.get(col) ?? [];
    group.push(node);
    columns.set(col, group);
  }

  const sortedCols = [...columns.keys()].sort((a, b) => a - b);
  const placed: LayoutNode[] = [];
  let cursorX = FLOWSHEET_GRID_ORIGIN_X;
  for (const col of sortedCols) {
    const colNodes = columns.get(col)!.sort((a, b) => a.y - b.y || a.x - b.x);
    const maxW = Math.max(...colNodes.map((n) => n.w), FLOWSHEET_UNIT_W);
    const colCenterX = Math.round(cursorX + maxW / 2);
    let cursorY = FLOWSHEET_GRID_ORIGIN_Y;
    for (const node of colNodes) {
      const centerY = Math.round(cursorY + node.h / 2);
      placed.push({ ...node, x: colCenterX, y: centerY });
      cursorY += node.h + Math.max(marginY, 48);
    }
    cursorX += maxW + Math.max(marginX, 64);
  }

  return resolveOverlaps(placed, marginX, marginY);
}

export function useFlowsheetViewport(svgRef: MutableRefObject<SVGSVGElement | null>, content: Box) {
  const [size, setSize] = useState({ w: 800, h: 480 });
  // null follows the content ("Fit all"); an explicit view stays put while the flowsheet is edited.
  const [view, setView] = useState<View | null>(null);
  const gesture = useRef<Gesture | null>(null);
  // The SVG mounts only after the draft loads, so listeners follow the element, not the first render.
  const [element, setElement] = useState<SVGSVGElement | null>(null);
  const attach = useCallback((node: SVGSVGElement | null) => {
    svgRef.current = node;
    setElement(node);
  }, [svgRef]);

  useEffect(() => {
    const svg = element;
    if (!svg) return;
    const measure = () => {
      const rect = svg.getBoundingClientRect();
      if (rect.width > 0 && rect.height > 0) setSize({ w: rect.width, h: rect.height });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(svg);
    return () => observer.disconnect();
  }, [element]);

  const fitted: View = {
    cx: content.x + content.w / 2,
    cy: content.y + content.h / 2,
    zoom: clampZoom(Math.min(size.w / content.w, size.h / content.h)),
  };
  const current = view ?? fitted;
  // The viewBox keeps the element's aspect ratio, so one SVG unit is exactly `zoom` CSS pixels.
  const viewBox: Box = { x: current.cx - size.w / current.zoom / 2, y: current.cy - size.h / current.zoom / 2, w: size.w / current.zoom, h: size.h / current.zoom };

  const zoomAt = useCallback((factor: number, clientX?: number, clientY?: number) => {
    const svg = svgRef.current;
    const rect = svg?.getBoundingClientRect();
    const base = view ?? fitted;
    const zoom = clampZoom(base.zoom * factor);
    if (!rect || clientX === undefined || clientY === undefined) return setView({ ...base, zoom });
    // Keep the SVG point under the cursor fixed on screen.
    const offsetX = clientX - rect.left - rect.width / 2;
    const offsetY = clientY - rect.top - rect.height / 2;
    const pointX = base.cx + offsetX / base.zoom;
    const pointY = base.cy + offsetY / base.zoom;
    setView({ cx: pointX - offsetX / zoom, cy: pointY - offsetY / zoom, zoom });
  }, [fitted, svgRef, view]);

  const panBy = useCallback((dx: number, dy: number) => {
    const base = view ?? fitted;
    setView({ cx: base.cx + dx / base.zoom, cy: base.cy + dy / base.zoom, zoom: base.zoom });
  }, [fitted, view]);

  // Inside the flowsheet box the wheel scrolls the flowsheet (shift for sideways), like a long document;
  // ctrl+wheel and trackpad pinch zoom it. A passive listener could not stop the page from moving instead.
  const zoomRef = useRef(zoomAt);
  zoomRef.current = zoomAt;
  const panRef = useRef(panBy);
  panRef.current = panBy;
  useEffect(() => {
    const svg = element;
    if (!svg) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      if (event.ctrlKey) zoomRef.current(Math.exp(-event.deltaY * 0.01), event.clientX, event.clientY);
      else if (event.shiftKey && !event.deltaX) panRef.current(event.deltaY, 0);
      else panRef.current(event.deltaX, event.deltaY);
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, [element]);

  const spread = (pointers: Gesture["pointers"]) => {
    const [a, b] = [...pointers.values()];
    return { distance: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  };

  /** Background pointer down: one pointer pans, two pinch-zoom at their midpoint. */
  const onBackgroundDown = (event: ReactPointerEvent) => {
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    const state = gesture.current ?? { pointers: new Map(), start: current, moved: false, distance: null };
    state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    state.start = current;
    state.distance = state.pointers.size === 2 ? spread(state.pointers).distance : null;
    gesture.current = state;
  };
  /** Returns true while a background gesture owns the pointer. */
  const onGestureMove = (event: ReactPointerEvent): boolean => {
    const state = gesture.current;
    const previous = state?.pointers.get(event.pointerId);
    if (!state || !previous) return false;
    if (state.pointers.size === 2 && state.distance) {
      state.pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
      const now = spread(state.pointers);
      state.moved = true;
      zoomAt(now.distance / state.distance, now.x, now.y);
      state.distance = now.distance;
      return true;
    }
    const first = [...state.pointers.values()][0];
    const dx = event.clientX - first.x;
    const dy = event.clientY - first.y;
    if (!state.moved && Math.hypot(dx, dy) < 3) return true;
    state.moved = true;
    setView({ cx: state.start.cx - dx / state.start.zoom, cy: state.start.cy - dy / state.start.zoom, zoom: state.start.zoom });
    return true;
  };
  /** Returns whether the finished gesture was a plain click (no pan or pinch). */
  const onGestureUp = (event: ReactPointerEvent): boolean | null => {
    const state = gesture.current;
    if (!state?.pointers.has(event.pointerId)) return null;
    state.pointers.delete(event.pointerId);
    if (state.pointers.size === 0) gesture.current = null;
    else {
      state.start = current;
      state.distance = null;
      const [rest] = [...state.pointers.entries()];
      state.pointers.set(rest[0], rest[1]);
    }
    return !state.moved;
  };

  return {
    attach,
    viewBox,
    zoom: current.zoom,
    fitted: view === null,
    zoomIn: () => zoomAt(1.25),
    zoomOut: () => zoomAt(1 / 1.25),
    fitAll: () => setView(null),
    reset: () => setView({ cx: fitted.cx, cy: fitted.cy, zoom: 1 }),
    onBackgroundDown,
    onGestureMove,
    onGestureUp,
  };
}
