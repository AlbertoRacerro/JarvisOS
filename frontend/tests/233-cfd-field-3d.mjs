import assert from "node:assert/strict";
import fs from "node:fs";
import { radialStretch, reflectedSample, transforms, validField3d } from "../src/pages/cfdField3d.ts";
const surface = { name: "wall", kind: "wall", provenance: "computed", points: [[1, 2, 3], [2, 2, 3], [1, 3, 3]], polygons: [[0, 1, 2]],
  fields: { p: { values: [4, 5, 6], min: 4, max: 6, units: "m2/s2" }, U: { values: [[7, 8, 9], [1, 2, 3], [2, 3, 4]], magnitude_min: 0, magnitude_max: 14, units: "m/s" } } };
const payload = { status: "available", run_id: "r", time: "1", surfaces: [surface],
  symmetry: { domain: "quarter", axis: "x", mirror_planes: ["y=0", "z=0"], basis: "quarter case" },
  reflection_operators: { "y=0": { position: [1, -1, 1], vector_field: [1, -1, 1], scalar: "unchanged" }, "z=0": { position: [1, 1, -1], vector_field: [1, 1, -1], scalar: "unchanged" } } };
assert.equal(radialStretch([surface]), 1);
assert.ok(Math.abs(radialStretch([{ ...surface, points: [[0, 0, 0], [2.6, 0.023, 0], [1.3, 0, 0.01]] }]) - 0.25 * 2.6 / 0.023) < 1e-9);
assert.equal(validField3d(payload), true);
assert.deepEqual(transforms(payload, false).map((copy) => copy.planes), [[]]);
assert.deepEqual(transforms(payload, true).map((copy) => copy.planes), [[], ["y=0"], ["z=0"], ["y=0", "z=0"]]);
const mirrored = reflectedSample(surface, 0, transforms(payload, true)[3]);
assert.deepEqual(mirrored.position, [1, -2, -3]);
assert.deepEqual(mirrored.U, [7, -8, -9]);
assert.equal(mirrored.p, 4);
assert.deepEqual(mirrored.source, [1, 2, 3]);
const noPlanes = structuredClone(payload);
noPlanes.symmetry.mirror_planes = [];
noPlanes.reflection_operators = {};
assert.equal(validField3d(noPlanes), true);
assert.equal(transforms(noPlanes, true).length, 1);
const missing = structuredClone(payload);
delete missing.reflection_operators["z=0"];
assert.equal(validField3d(missing), false);
// The field is painted on the part (one 3D space), no longer in a viewer of its own.
const canvas = fs.readFileSync(new URL("../src/components/space3d/SpaceCanvas.tsx", import.meta.url), "utf8");
assert.match(canvas, /Calcolato un quarto del tubo; il resto è la sua immagine speculare/);
assert.match(canvas, /space3d__mirror">¼ calcolato, il resto è specchiato/, "the notice is visible text, not only a tooltip");
assert.match(canvas, /mirrored\(local\) \? " · punto specchiato"/, "the probe says when a point is a mirror image");
assert.match(canvas, /painted\.symmetry\.mirror_planes\.length/);
assert.match(canvas, /Valori e posizioni restano quelli calcolati/);
assert.match(fs.readFileSync(new URL("../src/pages/DesignPartView.tsx", import.meta.url), "utf8"), /validField3d\(field\)/);
console.log("233 cfd field 3d ok");
