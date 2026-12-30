import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { designTarget } from "../../app/designTargets";
import { type GenericFieldKey } from "../../pages/cfdField3d";
import {
  buildGenericUvArray,
  buildColormapRampData,
  formatGenericProbeNumber,
  fieldBounds,
  fieldRange,
  fieldUnit,
  flowColor,
  flowGradient,
  GENERIC_FIELD_LABELS,
  genericAvailableFields,
  genericFieldBoundsGltf,
  genericFieldRange,
  genericFieldRhoAttribution,
  genericFieldUnit,
  genericProbeValue,
  genericProbeCoordinates,
  genericSurfaceMeshes,
  number,
  openedTube,
  placeField,
  sectionScale,
  type AvailableField,
  type AvailableGenericField,
  type Bounds,
  type FieldName,
  type GenericSurfacePatch,
  type Lens,
  type Motion,
} from "./space3dLogic";
import "./space3d.css";

export type CameraSyncState = Readonly<{
  position: readonly [number, number, number];
  target: readonly [number, number, number];
  sourceId: string;
  seq: number;
}>;

type Props = Readonly<{
  /** The part as drawn in the CAD, or null when it has no geometry yet. */
  geometryUrl: string | null; geometryState: GeometryState;
  lens: Lens;
  field: AvailableField | null;
  genericField?: AvailableGenericField | null;
  density: number | null;
  /** The run's physical scope, repeated with every value read on the part. */
  scope?: string | null;
  genericScope?: string | null;
  motion?: Motion | null;
  /** Position along the tube (m) shared with the charts below. */
  station: number | null;
  onStation(x: number): void;
  /** Optional controlled field / scale / camera sync for side-by-side generic comparison (spec 518). */
  genericFieldName?: GenericFieldKey;
  onGenericFieldNameChange?(name: GenericFieldKey): void;
  genericScaleRange?: { min: number; max: number } | null;
  cameraSync?: CameraSyncState | null;
  onCameraChange?(state: { position: [number, number, number]; target: [number, number, number] }): void;
  paneId?: string;
}>;
type Way = "heave" | "surge" | "pitch";
type Hover = Readonly<{ left: number; flip: boolean; top: number; value: string; where: string }>;
const WAYS: ReadonlyArray<readonly [Way, string]> = [["heave", "Su e giù"], ["surge", "Avanti e indietro"], ["pitch", "Beccheggio"]];
const VIEWS: ReadonlyArray<readonly [string, string, readonly [number, number, number]]> = [
  ["Tutto", "Inquadra tutto il pezzo", [0.55, 0.5, 1]], ["Fronte", "Vista di fronte", [0, 0, 1]],
  ["Alto", "Vista dall'alto", [0, 1, 0.0001]], ["Lato", "Vista di lato", [1, 0, 0]]];

const dispose = (root: THREE.Object3D) => root.traverse((item) => {
  const mesh = item as THREE.Mesh;
  mesh.geometry?.dispose?.();
  if (item.userData.rampTexture instanceof THREE.Texture) item.userData.rampTexture.dispose();
  for (const material of Array.isArray(mesh.material) ? mesh.material : mesh.material ? [mesh.material] : []) {
    material.dispose();
  }
});
const boundsOf = (box: THREE.Box3): Bounds => ({ min: box.min.toArray(), max: box.max.toArray() });

/** Why there is or is not a part to draw; only "none" and "undrawn" mean there is nothing to compare a computed field with. */
export type GeometryState = "none" | "loading" | "failed" | "undrawn" | "ready";
const GEOMETRY_WORD: Record<GeometryState, string | null> = { none: "Questo pezzo non ha ancora una geometria", loading: "Apro la geometria…",
  failed: "La geometria di questo pezzo non si è letta", undrawn: "La geometria di questo pezzo non ha un modello 3D da disegnare", ready: null };

export default function SpaceCanvas({
  geometryUrl, geometryState, lens, field, genericField = null, density, scope = null, genericScope = null, motion = null, station, onStation,
  genericFieldName: controlledGenericFieldName, onGenericFieldNameChange, genericScaleRange = null, cameraSync = null, onCameraChange, paneId = "main",
}: Props) {
  const mount = useRef<HTMLDivElement>(null);
  const [part, setPart] = useState<{ url: string; root: THREE.Group; bounds: Bounds } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [noView, setNoView] = useState(false);
  const [name, setName] = useState<FieldName>("U");
  const [localGenericFieldName, setLocalGenericFieldName] = useState<GenericFieldKey>("U");
  const genericFieldName = controlledGenericFieldName ?? localGenericFieldName;
  const setGenericFieldName = (next: GenericFieldKey) => {
    setLocalGenericFieldName(next);
    onGenericFieldNameChange?.(next);
  };
  const [hiddenSurfaces, setHiddenSurfaces] = useState<ReadonlySet<string>>(() => new Set());
  const [closed, setClosed] = useState(false);
  const [choice, setChoice] = useState<boolean | null>(null);
  // A long tube is unreadable at true proportion only when there is a field inside it to read.
  const enlarged = choice ?? lens === "fluid";
  const [way, setWay] = useState<Way>("heave");
  const [hover, setHover] = useState<Hover | null>(null);
  const view = useRef<{
    scene: THREE.Scene; content: THREE.Group;
    look(direction: readonly [number, number, number], userInitiated?: boolean): void;
    applyCamera(position: readonly [number, number, number], target: readonly [number, number, number]): void;
  } | null>(null);
  const framed = useRef<string | null>(null);
  const pickStation = useRef(onStation);
  pickStation.current = onStation;
  const notifyCamera = useRef(onCameraChange);
  notifyCamera.current = onCameraChange;
  const syncingRef = useRef(false);

  // The renderer lives as long as the space: changing lens repaints the part and keeps the point of view.
  const probe = useRef<{ targets: THREE.Mesh[]; read(hit: THREE.Intersection): { value: string; where: string; x: number } | null }>({ targets: [], read: () => null });
  useEffect(() => {
    const host = mount.current;
    if (!host) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); }
    catch { setNoView(true); return; }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    const scene = new THREE.Scene(), content = new THREE.Group();
    const camera = new THREE.PerspectiveCamera(32, 1, 0.001, 1000);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    const sun = new THREE.DirectionalLight(0xfff6e8, 2.1);
    sun.position.set(-0.6, 1, 0.8);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8b8272, 1.7), sun, content);
    renderer.domElement.setAttribute("role", "img");
    renderer.domElement.setAttribute("aria-label", "Pezzo in 3D: trascina per ruotare, rotella per avvicinare, passa sopra per leggere i valori");
    host.appendChild(renderer.domElement);
    let dirty = true, moved = false, last: readonly [number, number, number] | null = null;
    const POSE_EPS = 1e-6;
    let lastPose: [number, number, number, number, number, number] | null = null;
    const currentPose = (): [number, number, number, number, number, number] => [
      camera.position.x, camera.position.y, camera.position.z,
      controls.target.x, controls.target.y, controls.target.z,
    ];
    const poseChanged = (next: [number, number, number, number, number, number]) =>
      !lastPose || next.some((value, idx) => Math.abs(value - lastPose![idx]!) > POSE_EPS);
    const emitCamera = (force = false) => {
      if (syncingRef.current || !notifyCamera.current) return;
      const next = currentPose();
      if (!force && !poseChanged(next)) return;
      lastPose = next;
      notifyCamera.current({
        position: [next[0], next[1], next[2]],
        target: [next[3], next[4], next[5]],
      });
    };
    const snapControls = () => {
      const prevDamping = controls.enableDamping;
      controls.enableDamping = false;
      controls.update();
      controls.enableDamping = prevDamping;
    };
    const look = (direction: readonly [number, number, number], userInitiated = false) => {
      const box = new THREE.Box3().setFromObject(content);
      if (box.isEmpty()) return;
      last = direction; moved = userInitiated;
      const centre = box.getCenter(new THREE.Vector3()), towards = new THREE.Vector3(...direction).normalize();
      // Fit the box as this direction sees it, not its diagonal: a long tube fills the width.
      const seen = new THREE.PerspectiveCamera(camera.fov, camera.aspect);
      seen.position.copy(centre).add(towards); seen.lookAt(centre); seen.updateMatrixWorld();
      const inverse = seen.matrixWorldInverse.copy(seen.matrixWorld).invert();
      let distance = 0;
      const tan = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
      for (const x of [box.min.x, box.max.x]) for (const y of [box.min.y, box.max.y]) for (const z of [box.min.z, box.max.z]) {
        const corner = new THREE.Vector3(x, y, z).applyMatrix4(inverse);
        distance = Math.max(distance, 1 + corner.z + Math.max(Math.abs(corner.y) / tan, Math.abs(corner.x) / (tan * camera.aspect)));
      }
      const radius = box.getSize(new THREE.Vector3()).length();
      camera.position.copy(centre).addScaledVector(towards, distance * 1.12);
      camera.near = radius / 500; camera.far = radius * 50; camera.updateProjectionMatrix();
      controls.target.copy(centre);
      const prevSync = syncingRef.current;
      syncingRef.current = true;
      snapControls();
      syncingRef.current = prevSync;
      dirty = true;
      if (userInitiated) emitCamera(true);
      else lastPose = currentPose();
    };
    const applyCamera = (position: readonly [number, number, number], target: readonly [number, number, number]) => {
      syncingRef.current = true;
      camera.position.set(position[0], position[1], position[2]);
      controls.target.set(target[0], target[1], target[2]);
      snapControls();
      lastPose = currentPose();
      moved = true;
      dirty = true;
      syncingRef.current = false;
    };
    view.current = { scene, content, look, applyCamera };
    const resize = () => {
      const width = Math.max(host.clientWidth, 1), height = Math.max(host.clientHeight, 1);
      camera.aspect = width / height; camera.updateProjectionMatrix(); renderer.setSize(width, height); dirty = true;
      // Until the operator moves it, the part stays framed when the space around it changes size.
      if (last && !moved) look(last);
    };
    const observer = new ResizeObserver(resize); observer.observe(host); resize();
    const ray = new THREE.Raycaster();
    const read = (event: PointerEvent) => {
      const rect = renderer.domElement.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, 1 - ((event.clientY - rect.top) / rect.height) * 2), camera);
      const hit = ray.intersectObjects(probe.current.targets, false)[0];
      const found = hit ? probe.current.read(hit) : null;
      return found ? { ...found, left: event.clientX - rect.left, flip: event.clientX - rect.left > rect.width / 2, top: event.clientY - rect.top } : null;
    };
    let down: PointerEvent | null = null;
    const onMove = (event: PointerEvent) => { if (!event.buttons) setHover(read(event)); };
    const onDown = (event: PointerEvent) => { down = event; setHover(null); };
    const onUp = (event: PointerEvent) => {
      if (!down || Math.hypot(event.clientX - down.clientX, event.clientY - down.clientY) > 4) return;
      const found = read(event);
      if (found) { setHover(found); pickStation.current(found.x); }
    };
    const onLeave = () => setHover(null);
    const onWheel = () => { moved = true; };
    const canvas = renderer.domElement;
    canvas.addEventListener("pointermove", onMove); canvas.addEventListener("pointerdown", onDown);
    canvas.addEventListener("pointerup", onUp); canvas.addEventListener("pointerleave", onLeave);
    canvas.addEventListener("wheel", onWheel, { passive: true });
    // Reading a point is a click, not a move: only a turned or zoomed view stops the automatic framing.
    let held = false;
    controls.addEventListener("start", () => { held = true; });
    controls.addEventListener("end", () => { held = false; });
    controls.addEventListener("change", () => {
      dirty = true;
      if (syncingRef.current) return;
      if (held) moved = true;
      emitCamera();
    });
    let frame = 0;
    // Still unless something changed: a results view must not keep the graphics card busy.
    const draw = () => { frame = requestAnimationFrame(draw); controls.update(); if (dirty || scene.userData.dirty) { dirty = false; scene.userData.dirty = false; renderer.render(scene, camera); } };
    draw();
    return () => {
      cancelAnimationFrame(frame); observer.disconnect(); controls.dispose(); view.current = null; framed.current = null;
      canvas.removeEventListener("wheel", onWheel);
      dispose(content); renderer.dispose(); canvas.remove();
    };
  }, []);

  useEffect(() => {
    let live = true;
    setPart(null); setProblem(null);
    if (!geometryUrl) return;
    new GLTFLoader().load(geometryUrl, ({ scene: root }) => {
      if (!live) { dispose(root); return; }
      root.updateMatrixWorld(true);
      setPart({ url: geometryUrl, root, bounds: boundsOf(new THREE.Box3().setFromObject(root)) });
    }, undefined, () => { if (live) setProblem("La geometria non si è aperta."); });
    return () => { live = false; };
  }, [geometryUrl]);

  const genericPainted = lens === "fluid" && genericField ? genericField : null;
  const genericOptions = useMemo(() => (genericPainted ? genericAvailableFields(genericPainted) : []), [genericPainted]);
  const activeGenericField: GenericFieldKey = genericOptions.includes(genericFieldName)
    ? genericFieldName
    : (genericOptions[0] ?? "U");
  const visibleGenericSurfaces = useMemo(
    () => new Set((genericPainted?.surfaces ?? []).map((s) => s.name).filter((n) => !hiddenSurfaces.has(n))),
    [genericPainted, hiddenSurfaces],
  );
  const genericRhoRef = genericPainted?.rho_ref_kg_m3 ?? density;
  const ownGenericRange = useMemo(
    () => (genericPainted ? genericFieldRange(genericPainted, activeGenericField, genericRhoRef, visibleGenericSurfaces) : null),
    [genericPainted, activeGenericField, genericRhoRef, visibleGenericSurfaces],
  );
  const genericRange = genericScaleRange ?? ownGenericRange;
  useEffect(() => {
    if (!cameraSync || cameraSync.sourceId === paneId || !view.current) return;
    view.current.applyCamera(cameraSync.position, cameraSync.target);
  }, [cameraSync, paneId]);
  const genericPatches = useMemo(
    () => (genericPainted ? genericSurfaceMeshes(genericPainted, activeGenericField, genericRhoRef, visibleGenericSurfaces) : []),
    [genericPainted, activeGenericField, genericRhoRef, visibleGenericSurfaces],
  );

  const place = useMemo(() => !genericPainted && part && field ? placeField(part.bounds, field) : null, [genericPainted, part, field]);
  // Without a drawn part the computed tube still shows, alone.
  const painted = !genericPainted && lens === "fluid" && field && (place || geometryState === "none" || geometryState === "undrawn") ? field : null;
  const outdated = !genericPainted && lens === "fluid" && Boolean(field && part && !place);
  const range = useMemo(() => painted ? fieldRange(painted, name, density) : null, [painted, name, density]);
  const patches = useMemo(() => painted ? openedTube(painted, name, density, closed) : [], [painted, name, density, closed]);
  const bounds = useMemo<Bounds | null>(() => {
    if (part) return part.bounds;
    if (genericPainted) return genericFieldBoundsGltf(genericPainted);
    if (!painted) return null;
    const { length, radius } = fieldBounds(painted);
    return { min: [0, -radius, -radius], max: [length, radius, radius] };
  }, [part, genericPainted, painted]);
  const ratio = genericPainted ? 1 : bounds ? sectionScale(bounds) : 1;
  // Motion is drawn in true proportion: an enlarged section next to a true displacement would mislead.
  const moving = lens === "structure" && Boolean(motion);
  const scale = genericPainted ? 1 : enlarged && !moving ? ratio : 1;
  const sections = useMemo(() => patches.filter((patch) => patch.role === "section"), [patches]);
  const nearest = station === null || !sections.length ? null : sections.reduce((a, b) => Math.abs(a.x! - station) <= Math.abs(b.x! - station) ? a : b).x;

  useEffect(() => {
    setHiddenSurfaces(new Set());
  }, [genericField?.run_id, genericField?.postprocess_setup_digest]);

  useEffect(() => {
    const stage = view.current;
    if (!stage) return;
    const { content, scene } = stage;
    for (const child of [...content.children]) { content.remove(child); dispose(child); }
    probe.current = { targets: [], read: () => null };
    if (!bounds) { scene.userData.dirty = true; return; }
    const style = getComputedStyle(mount.current!);
    const token = (key: string, fallback: string) => new THREE.Color(style.getPropertyValue(key).trim() || fallback);
    const axis = place?.axis ?? 0;
    const world = new THREE.Group();
    const longest = bounds.max.map((value, index) => value - bounds.min[index]!).reduce((best, value, index, all) => value > all[best]! ? index : best, 0);
    world.scale.set(...[0, 1, 2].map((index) => index === longest ? 1 : scale) as [number, number, number]);
    content.add(world);

    const drawPart = (paint?: (mesh: THREE.Mesh) => THREE.Material) => {
      if (!part) return null;
      const copy = part.root.clone(true);
      copy.traverse((item) => {
        const mesh = item as THREE.Mesh;
        if (!mesh.isMesh) return;
        mesh.geometry = mesh.geometry.clone();
        mesh.material = paint ? paint(mesh) : new THREE.MeshStandardMaterial({ color: token("--space3d-part", "#cfd6cc"), roughness: 0.55, metalness: 0, side: THREE.DoubleSide });
      });
      world.add(copy);
      return copy;
    };
    const glass = () => new THREE.MeshPhysicalMaterial({ color: 0xffffff, roughness: 0.12, metalness: 0, transparent: true, opacity: 0.13, depthWrite: false, side: THREE.DoubleSide });

    if (genericPainted && genericRange) {
      drawPart(glass);
      const genericGroup = new THREE.Group();
      world.add(genericGroup);
      const targets: THREE.Mesh[] = [];
      const rampTexture = new THREE.DataTexture(buildColormapRampData(), 256, 1, THREE.RGBAFormat);
      rampTexture.magFilter = THREE.LinearFilter;
      rampTexture.minFilter = THREE.LinearFilter;
      rampTexture.wrapS = rampTexture.wrapT = THREE.ClampToEdgeWrapping;
      rampTexture.colorSpace = THREE.SRGBColorSpace;
      rampTexture.needsUpdate = true;
      genericGroup.userData.rampTexture = rampTexture;
      for (const patch of genericPatches) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.BufferAttribute(patch.positions, 3));
        geometry.setAttribute("uv", new THREE.BufferAttribute(buildGenericUvArray(patch.values, genericRange.min, genericRange.max), 2));
        geometry.computeVertexNormals();
        const mesh = new THREE.Mesh(
          geometry,
          new THREE.MeshBasicMaterial({
            map: rampTexture,
            side: THREE.DoubleSide,
            polygonOffset: patch.kind === "section",
            polygonOffsetFactor: 1,
          }),
        );
        mesh.userData = patch;
        targets.push(mesh);
        genericGroup.add(mesh);
      }
      const unit = genericFieldUnit(activeGenericField, genericRhoRef);
      const rhoNote = genericFieldRhoAttribution(activeGenericField, genericRhoRef);
      probe.current = {
        targets,
        read: (hit) => {
          const patch = hit.object.userData as GenericSurfacePatch;
          if (!hit.face) return null;
          const local = hit.object.worldToLocal(hit.point.clone());
          const at = (i: number) =>
            new THREE.Vector3(patch.positions[i * 3]!, patch.positions[i * 3 + 1]!, patch.positions[i * 3 + 2]!);
          const weights = THREE.Triangle.getBarycoord(local, at(hit.face.a), at(hit.face.b), at(hit.face.c), new THREE.Vector3());
          if (!weights) return null;
          const indices = [hit.face.a, hit.face.b, hit.face.c];
          const barycentric = [weights.x, weights.y, weights.z];
          const value = genericProbeValue(patch, indices, barycentric);
          const [cadX, cadY, cadZ] = genericProbeCoordinates(patch, indices, barycentric);
          return {
            value: `${formatGenericProbeNumber(value)} ${unit}${rhoNote ? ` (${rhoNote})` : ""}`,
            x: cadX,
            where: `${patch.name} · (${formatGenericProbeNumber(cadX)}, ${formatGenericProbeNumber(cadY)}, ${formatGenericProbeNumber(cadZ)}) m`,
          };
        },
      };
    } else if (painted && range) {
      drawPart(glass);
      const tube = new THREE.Group();
      if (place) {
        tube.position.set(...place.origin as [number, number, number]);
        if (axis === 1) tube.rotation.set(0, 0, Math.PI / 2);
        if (axis === 2) tube.rotation.set(0, -Math.PI / 2, 0);
      }
      world.add(tube);
      const planes = painted.symmetry.mirror_planes, edge = -1e-6 * fieldBounds(painted).radius;
      const mirrored = (point: THREE.Vector3) => (planes.includes("y=0") && point.y < edge) || (planes.includes("z=0") && point.z < edge);
      const targets: THREE.Mesh[] = [];
      for (const patch of patches) {
        const active = patch.role !== "section" || patch.x === nearest;
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.Float32BufferAttribute(patch.positions, 3));
        geometry.setAttribute("color", new THREE.Float32BufferAttribute(patch.values.flatMap((value) => flowColor(value, range.min, range.max)), 3));
        geometry.computeVertexNormals();
        const mesh = new THREE.Mesh(geometry, patch.role === "wall" && name === "U"
          ? new THREE.MeshStandardMaterial({ color: token("--space3d-shell", "#8b8272"), roughness: 0.8, transparent: true, opacity: 0.35, side: THREE.DoubleSide, depthWrite: false })
          : new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide, transparent: !active, opacity: active ? 1 : 0.28, polygonOffset: patch.role === "plane", polygonOffsetFactor: 1 }));
        mesh.userData = patch;
        if (patch.role === "wall" && name === "U") mesh.renderOrder = -1;
        else if (active) targets.push(mesh);
        tube.add(mesh);
        if (patch.role === "section") {
          const rim = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(Array.from({ length: 65 }, (_, i) => {
            const angle = (i / 64) * Math.PI * 2, r = fieldBounds(painted).radius * 1.002;
            return new THREE.Vector3(patch.x!, Math.cos(angle) * r, Math.sin(angle) * r);
          })), new THREE.LineBasicMaterial({ color: token(active ? "--space3d-selected" : "--space3d-line", active ? "#2e7d32" : "#7a6a55") }));
          tube.add(rim);
        }
      }
      const { length, radius } = fieldBounds(painted);
      const arrow = new THREE.Mesh(new THREE.ConeGeometry(radius * 0.32, radius * 1.1 * scale * 0.8, 20), new THREE.MeshStandardMaterial({ color: token("--space3d-flow", "#1f74b8"), roughness: 0.6 }));
      arrow.rotation.z = -Math.PI / 2; arrow.position.x = -length * 0.03;
      tube.add(arrow);
      probe.current = {
        targets,
        read: (hit) => {
          const patch = hit.object.userData as (typeof patches)[number];
          if (!hit.face) return null;
          const local = hit.object.worldToLocal(hit.point.clone());
          const at = (i: number) => new THREE.Vector3(patch.positions[i * 3], patch.positions[i * 3 + 1], patch.positions[i * 3 + 2]);
          const weights = THREE.Triangle.getBarycoord(local, at(hit.face.a), at(hit.face.b), at(hit.face.c), new THREE.Vector3());
          if (!weights) return null;
          const value = patch.values[hit.face.a]! * weights.x + patch.values[hit.face.b]! * weights.y + patch.values[hit.face.c]! * weights.z;
          return { value: `${number(value)} ${fieldUnit(name, density)}`, x: local.x,
            where: `a ${number(local.x)} m dall'ingresso, ${number(Math.hypot(local.y, local.z) * 1000)} mm dall'asse${mirrored(local) ? " · punto specchiato" : ""}` };
        }
      };
    } else if (lens === "structure" && motion && part) {
      drawPart();
      const s = bounds.max.map((value, index) => value - bounds.min[index]!), centre = bounds.max.map((value, index) => (value + bounds.min[index]!) / 2);
      const span = Math.max(...s);
      const water = new THREE.Mesh(new THREE.PlaneGeometry(span * 1.5, span * 0.9), new THREE.MeshStandardMaterial({ color: token("--space3d-flow", "#1f74b8"), transparent: true, opacity: 0.16, side: THREE.DoubleSide, depthWrite: false }));
      water.rotation.x = -Math.PI / 2; water.position.set(centre[0]!, centre[1]!, centre[2]!);
      content.add(water);
      // The two extremes the calculation gives, at true size: no invented phase, no animation.
      for (const sign of [-1, 1]) {
        const ghost = drawPart(() => new THREE.MeshStandardMaterial({ color: token("--space3d-selected", "#2e7d32"), transparent: true, opacity: 0.22, depthWrite: false }));
        if (!ghost) continue;
        const pivot = new THREE.Group();
        pivot.position.set(centre[0]!, centre[1]!, centre[2]!);
        world.remove(ghost); ghost.position.sub(pivot.position); pivot.add(ghost); world.add(pivot);
        if (way === "heave") pivot.position.y += (sign * motion.heave) / world.scale.y;
        if (way === "surge") pivot.position.x += (sign * motion.surge) / world.scale.x;
        if (way === "pitch") pivot.rotation[longest === 2 ? "x" : "z"] = sign * motion.pitch;
      }
      const drop = span * 0.35, reach = span * 0.3;
      const ends = longest === 2 ? [[centre[0]!, bounds.min[2]!, -1], [centre[0]!, bounds.max[2]!, 1]] : [[bounds.min[0]!, centre[2]!, -1], [bounds.max[0]!, centre[2]!, 1]];
      for (const [x, z, side] of ends) {
        const from = new THREE.Vector3(x, centre[1]!, z), to = longest === 2 ? new THREE.Vector3(x, centre[1]! - drop, z! + side! * reach) : new THREE.Vector3(x! + side! * reach, centre[1]! - drop, z);
        const middle = from.clone().lerp(to, 0.5); middle.y -= drop * 0.2;
        content.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(new THREE.QuadraticBezierCurve3(from, middle, to).getPoints(24)), new THREE.LineBasicMaterial({ color: token("--space3d-line", "#7a6a55") })));
      }
    } else drawPart();
    scene.userData.dirty = true;
    const key = `${geometryUrl ?? "field"}:${scale}:${!part && genericPainted ? "generic" : lens === "structure" && motion ? "motion" : "part"}`;
    if (framed.current !== key) { framed.current = key; stage.look(VIEWS[0]![2]); }
  }, [part, bounds, painted, patches, range, place, nearest, genericPainted, genericPatches, genericRange, activeGenericField, genericRhoRef, scale, lens, motion, way, name, density, geometryUrl]);

  useEffect(() => { setHover(null); }, [lens, name, activeGenericField, field, genericField, geometryUrl]);

  const toggleSurface = (surfaceName: string) => {
    setHiddenSurfaces((prev) => {
      const next = new Set(prev);
      if (next.has(surfaceName)) next.delete(surfaceName);
      else next.add(surfaceName);
      return next;
    });
  };

  const status = noView ? "Questo browser non riesce ad avviare la vista 3D." : problem ?? (geometryUrl && !part ? "Apro la geometria…" : !bounds || geometryState === "failed" ? GEOMETRY_WORD[geometryState] : null);
  return <section className="space3d" aria-label="Pezzo in 3D" {...(painted || genericPainted ? designTarget("design.panel.cfd-field-3d") : {})}>
    <div ref={mount} className="space3d__canvas" />
    {status ? <p role="status" className="space3d__status">{status}</p> : null}
    {outdated ? <p role="status" className="space3d__notice">La geometria è cambiata dopo questa simulazione: rifai la mesh e il calcolo per vedere il campo sul pezzo.</p> : null}
    {genericPainted ? <div className="space3d__legend space3d__legend--generic">
      <div role="group" aria-label="Campo mostrato" className="space3d__switch">
        {genericOptions.map((fname) => <button key={fname} type="button" aria-pressed={activeGenericField === fname}
          onClick={() => setGenericFieldName(fname)}>{GENERIC_FIELD_LABELS[fname]}</button>)}
      </div>
      {genericRange ? <div className="space3d__scale" aria-label="Scala dei colori">
        <span>{number(genericRange.min)}</span><i style={{ background: flowGradient }} /><span>{number(genericRange.max)} <small>{genericFieldUnit(activeGenericField, genericRhoRef)}</small></span>
        {genericFieldRhoAttribution(activeGenericField, genericRhoRef) ? <small className="space3d__rho-note">{genericFieldRhoAttribution(activeGenericField, genericRhoRef)}</small> : null}
      </div> : <span className="space3d__scale">Nessuna superficie visibile per questo campo</span>}
      {activeGenericField === "U" || activeGenericField === "wallShearStress" ? <small>Modulo interpolato dai valori ai vertici</small> : null}
      <div role="group" aria-label="Superfici e piani di taglio" className="space3d__surfaces">
        {genericPainted.surfaces.map((surf) => <button key={surf.name} type="button" aria-pressed={visibleGenericSurfaces.has(surf.name)}
          onClick={() => toggleSurface(surf.name)}>{surf.kind === "section" ? surf.name.replace(/^plane_/, "piano ") : surf.name}</button>)}
      </div>
    </div> : null}
    {painted && range ? <div className="space3d__legend">
      <div role="group" aria-label="Grandezza mostrata" className="space3d__switch">
        <button type="button" aria-pressed={name === "U"} onClick={() => setName("U")}>Velocità</button>
        <button type="button" aria-pressed={name === "p"} onClick={() => setName("p")}>Pressione</button>
      </div>
      <div className="space3d__scale" aria-label="Scala dei colori">
        <span>{number(range.min)}</span><i style={{ background: flowGradient }} /><span>{number(range.max)} <small>{fieldUnit(name, density)}</small></span>
      </div>
      {painted.symmetry.mirror_planes.length ? <span className="space3d__mirror">¼ calcolato, il resto è specchiato</span> : null}
      {painted.symmetry.mirror_planes.length ? <button type="button" className="space3d__info" aria-label="Come leggere questa vista"
        title="Calcolato un quarto del tubo; il resto è la sua immagine speculare. Il tubo è aperto a metà per vedere dentro; «Tubo intero» lo chiude.">i</button> : null}
    </div> : null}
    {lens === "structure" && motion && part ? <div className="space3d__legend">
      <div role="group" aria-label="Movimento mostrato" className="space3d__switch">
        {WAYS.map(([id, label]) => <button key={id} type="button" aria-pressed={way === id} onClick={() => setWay(id)}>{label}</button>)}
      </div>
      <strong className="space3d__amount">± {way === "pitch" ? `${number(THREE.MathUtils.radToDeg(motion.pitch))}°` : `${number(motion[way])} m`}</strong>
    </div> : null}
    {moving && part ? <p className="space3d__caption">Moto dell'intera struttura nella prova scelta a destra, in misura vera. Le linee d'ormeggio sono schematiche.</p> : null}
    {bounds ? <div className="space3d__tools" role="group" aria-label="Punto di vista">
      {VIEWS.map(([label, title, direction]) => <button key={label} type="button" title={title} onClick={() => view.current?.look(direction, true)}>{label}</button>)}
      {ratio > 1 && !moving ? <button type="button" aria-pressed={enlarged} title="Disegna la sezione più grande per leggerla. Valori e posizioni restano quelli calcolati."
        onClick={() => setChoice(!enlarged)}>Sezione ×{number(ratio)}</button> : null}
      {painted?.symmetry.mirror_planes.length ? <button type="button" aria-pressed={closed} title="Chiude il tubo e mostra la parete tutta intorno" onClick={() => setClosed(!closed)}>Tubo intero</button> : null}
    </div> : null}
    {hover ? <div className="space3d__probe" data-flip={hover.flip || undefined} role="status" style={{ left: hover.left, top: hover.top }}><strong>{hover.value}</strong><span>{hover.where}</span>{genericPainted ? (genericScope ? <small title={genericScope}>{genericScope.split(" · ")[0]}</small> : null) : <>{scope ? <small title={scope}>{scope.split(" · ")[0]}</small> : null}</>}</div> : null}
  </section>;
}
