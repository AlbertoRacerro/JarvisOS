import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { build } from "esbuild";

const dir = mkdtempSync(join(tmpdir(), "space3d-")), entry = join(dir, "entry.ts"), out = join(dir, "out.mjs");
const src = new URL("../src/", import.meta.url).pathname;
writeFileSync(entry, `export * from "${src}components/space3d/space3dLogic"; export * as time from "${src}components/dynamic/timeBarLogic"; export * as view from "${src}pages/designView"; export * as fluid from "${src}components/space3d/fluidRunLogic"; export * as next from "${src}components/dynamic/newTimeRunLogic";`);
await build({ entryPoints: [entry], outfile: out, bundle: true, format: "esm", platform: "node", jsx: "automatic", nodePaths: [new URL("../node_modules", import.meta.url).pathname], logLevel: "error" });
const m = await import(out);

// A quarter tube of radius 1 and length 10: pressure falls 100 -> 0, speed 2 on the axis and 0 at the wall.
const p = (x) => (10 - x) * 10, U = (y, z) => [2 * (1 - Math.hypot(y, z)), 0, 0];
const surface = (name, kind, points, polygons) => { const ps = points.map(([x]) => p(x)), us = points.map(([, y, z]) => U(y, z)); return { name, kind, provenance: "computed", points, polygons,
  fields: { p: { values: ps, min: Math.min(...ps), max: Math.max(...ps), units: "m2/s2" }, U: { values: us, magnitude_min: 0, magnitude_max: 2, units: "m/s" } } }; };
const quad = [[0, 1, 2, 3]];
const field = { status: "available", run_id: "r", time: "1", surfaces: [
  surface("wall", "wall", [[0, 1, 0], [10, 1, 0], [10, 0, 1], [0, 0, 1]], quad),
  surface("symmetry_y", "symmetry_plane", [[0, 0, 0], [10, 0, 0], [10, 0, 1], [0, 0, 1]], quad),
  surface("symmetry_z", "symmetry_plane", [[0, 0, 0], [10, 0, 0], [10, 1, 0], [0, 1, 0]], quad),
  surface("section_50", "section", [[5, 0, 0], [5, 1, 0], [5, 0, 1]], [[0, 1, 2]])],
  symmetry: { domain: "quarter", axis: "x", mirror_planes: ["y=0", "z=0"], basis: "" },
  reflection_operators: { "y=0": { position: [1, -1, 1], vector_field: [1, -1, 1], scalar: "unchanged" }, "z=0": { position: [1, 1, -1], vector_field: [1, 1, -1], scalar: "unchanged" } } };

// ---- An old run is never painted on a changed geometry ----
const tube = (length, outer, axis = 0) => { const min = [-outer, -outer, -outer], max = [outer, outer, outer]; min[axis] = 3; max[axis] = 3 + length; return { min, max }; };
assert.deepEqual(m.placeField(tube(10, 1.1), field), { axis: 0, origin: [3, 0, 0] });
assert.deepEqual(m.placeField(tube(10, 1.1, 2), field), { axis: 2, origin: [0, 0, 3] }, "a tube drawn along another axis is followed");
assert.equal(m.placeField(tube(12, 1.1), field), null, "another length: another tube");
assert.equal(m.placeField(tube(10, 0.8), field), null, "the computed bore does not fit in the part");

// ---- The opened tube: the plane spans the diameter, the wall is only the half behind it, sections are whole ----
const patches = m.openedTube(field, "p", 1000);
const range = (patch, k) => { const v = patch.positions.filter((_, i) => i % 3 === k); return [Math.min(...v), Math.max(...v)]; };
const [wall, plane, section] = ["wall", "plane", "section"].map((role) => patches.filter((patch) => patch.role === role));
assert.equal(plane.length, 1, "only the plane facing the viewer");
assert.deepEqual(range(plane[0], 1), [-1, 1]);
assert.ok(range(wall[0], 2)[1] <= 0, "the near half of the wall is taken away");
assert.deepEqual([range(section[0], 1), range(section[0], 2), section[0].x], [[-1, 1], [-1, 1], 5]);
assert.equal(plane[0].positions.length, plane[0].values.length * 3);
assert.equal(Math.max(...plane[0].values), 100000, "kinematic pressure times the run's density");
const whole = { ...field, symmetry: { ...field.symmetry, mirror_planes: [] }, reflection_operators: {} };
assert.ok(m.openedTube(whole, "U", null).every((patch) => patch.positions.length > 0), "a run without mirror planes keeps its surfaces");

// ---- Charts read computed points; the unit says what they are ----
assert.deepEqual(m.axialProfile(field, "p", 1000), [{ x: 0, value: 100000 }, { x: 10, value: 0 }]);
assert.deepEqual(m.axialProfile(field, "U", null).map((row) => row.value), [2, 2], "speed on the axis, not averaged with the wall");
assert.equal(m.valueOnProfile(m.axialProfile(field, "p", 1000), 2.5), 75000);
assert.equal(m.fieldUnit("p", 1000), "Pa"); assert.equal(m.fieldUnit("p", null), "m²/s²", "without the density it is not called Pa");
assert.equal(m.sectionScale(tube(10, 5)), 1); assert.ok(m.sectionScale(tube(10, 0.05)) > 10);
const closed = m.openedTube(field, "p", 1000, true);
assert.ok(!closed.some((patch) => patch.role === "plane") && range(closed.find((patch) => patch.role === "wall"), 2)[1] > 0.9, "the closed tube shows the wall all around");
const run = (k) => Object.entries({ heave_amplitude: 0.36, heave_rao: 1.2, surge_amplitude: 0.3, pitch_amplitude: 0.1, heave_acceleration: 0.36 * (2 * Math.PI / 3) ** 2, mooring_tension: k * 0.3 }).map(([name, value]) => ({ name, value: { value, unit: "" } }));
assert.match(m.motionOf(run(5000)).conditions, /onda di ampiezza 0,3 m \(alta 0,6 m\) ogni 3 s e ormeggio da 5 kN\/m/, "the numbers say which sea they belong to");
assert.match(m.motionOf(run(0)).conditions, /senza rigidezza/);
assert.equal(m.motionOf([{ name: "heave_rao", value: { value: 1, unit: "" } }]), null, "no amplitudes, nothing drawn");
assert.equal(m.motionOf([["heave_amplitude", 0.4], ["surge_amplitude", 0.3], ["pitch_amplitude", 0.1], ["mooring_tension", 2500]].map(([name, value]) => ({ name, value: { value, unit: "" } }))).figures.at(-1).value, "2,5", "tension in kN");

// ---- Over time ----
const { quantitiesOf, sampleAt, shownText, instantText } = m.time;
const heated = quantitiesOf({ PBR_temperature: "K", PBR_T_K: "K", PBR_biomass_kg: "kg", PBR_X_mean: "kg/m3" }, ["PBR"]);
assert.deepEqual(heated.map((item) => [item.id, item.label]), [["T_K", "Temperatura"], ["temperature", "Temperatura imposta dal meteo"]], "the computed temperature comes first; loop totals are not drawn on one reactor");
const list = quantitiesOf({ PBR_temperature: "K", PBR_2_temperature: "K", PBR_foo_bar: "1", par: "x", t_s: "s" }, ["PBR", "PBR_2"]);
assert.deepEqual(list.map((item) => item.id), ["temperature", "foo_bar"], "PBR_2 is a unit, not a quantity of PBR; plant channels stay out");
assert.equal(shownText(298.15, list[0]), "25 °C");
const readable = quantitiesOf({ PBR_co2_aq_mol_m3: "mol/m3", PBR_par_eq_umol_m2_s: "umol/(m2*s)", PBR_V_m3: "m3", PBR_pH: "pH" }, ["PBR"]);
assert.deepEqual(readable.map((item) => [item.id, item.label, item.unit]), [
  ["pH", "pH", ""],
  ["co2_aq_mol_m3", "CO₂ disciolta", "mol/m³"],
  ["V_m3", "Volume", "m³"],
  ["par_eq_umol_m2_s", "Irradianza PAR equivalente", "µmol/(m²·s)"],
], "TimeBar maps internal channel suffixes to readable Italian labels and Unicode units");
// Unit conversion guards: never convert O2 if already mg/L or temperature if already °C.
const alreadyScaled = quantitiesOf({ PBR_O2: "mg/L", PBR_temperature: "°C" }, ["PBR"]);
assert.equal(shownText(8, alreadyScaled.find((q) => q.id === "O2")), "8 mg/L");
assert.equal(shownText(25, alreadyScaled.find((q) => q.id === "temperature")), "25 °C");
const fromSi = quantitiesOf({ PBR_O2: "kg/m3", PBR_T_K: "K" }, ["PBR"]);
assert.equal(shownText(0.008, fromSi.find((q) => q.id === "O2")), "8 mg/L");
assert.equal(shownText(298.15, fromSi.find((q) => q.id === "T_K")), "25 °C");
assert.deepEqual([0, 9, 10, 29, 99].map((t) => sampleAt([0, 10, 20, 30], t)), [0, 0, 1, 2, 3], "the saved sample at or before the instant");
assert.equal(instantText(90000, undefined), "giorno 2, 01:00");

// ---- Three spaces hold every stage once ----
assert.deepEqual(m.view.SPACES.flatMap((space) => space.stages).sort(), [...m.view.STAGES].sort());
assert.equal(m.view.spaceOf({ stage: "Plant", componentId: null }), "plant");
assert.equal(m.view.spaceOf({ stage: "Plant", componentId: "c" }), "model", "an old link to a component's parameters opens the 3D model");
console.log("space3d and time ok");

// ---- A run being computed: the events make the curves, the curves say how long is left ----
const f = m.fluid, start = Date.parse("2026-01-01T00:00:00Z");
const row = (i, value) => ({ kind: "residual", seq: i, iteration: i, initial: { Ux: value, p: value / 10, k: value / 2 }, final: {}, max_normalized_residual: value, emitted_at: new Date(start + i * 100).toISOString() });
const page = (id, events) => ({ run_id: id, events, cursor: events.at(-1)?.seq ?? 0, live: true });
const falling = (n, per) => f.follow(f.noFollow("a"), page("a", Array.from({ length: n }, (_, i) => row(i + 1, 10 ** (-(i + 1) / per)))));
const long = falling(100, 50);
assert.equal(long.points.length, 100);
assert.equal(f.follow(long, page("a", [row(100, 1)])), long, "a page read twice adds nothing");
assert.equal(f.follow(long, page("b", [row(101, 1)])), long, "another run's page changes nothing");
const left = f.timeLeft(long.points, 1e-4, 400);
assert.ok(Math.abs(left.seconds - 10) < 0.2 && Math.abs(left.reaches - 200) <= 1, "the time runs to the iteration that meets the target");
assert.deepEqual(f.timeLeft(long.points, 1e-4, 150), { seconds: 5, reaches: null }, "too few iterations for the target: the time runs to the last one");
assert.equal(f.timeLeft(long.points, 1e-1, 400).reaches, 100, "already under the target");
assert.equal(f.timeLeft(falling(10, 50).points, 1e-4, 400), null, "too early to say");
assert.deepEqual(f.residualSeries(long.points).map((line) => line.id), ["flow", "pressure", "turbulence"]);
assert.deepEqual([500, 3000, 9000].map(f.regimeFor), ["laminar", null, "turbulent_rans"]);
assert.match(f.entranceProblem("laminar", 1500, { length_m: 2, inner_diameter_m: 0.05 }), /corto/);
assert.equal(f.entranceProblem("turbulent_rans", 18000, { length_m: 2.6, inner_diameter_m: 0.046 }), null);
assert.deepEqual(f.changed({ a: "0.40", b: "x" }, { a: "0.4", b: "y" }, ["a", "b"]), ["b"], "the same number written otherwise is not a change");
assert.match(f.failureText({ state: "failed", message: "TOOL_TIMEOUT" }).text, /tempo massimo/);

// ---- A new run over time starts from a saved one; a change never rewrites the scenario earlier runs read their dates from ----
const weather = { profile_id: "w", digest: "d", start: "2026-01-01T00:00:00Z", end: "2026-02-01T00:00:00Z" };
const scenario = { id: "uno", profiles: [{ profile_id: "w", digest: "d" }], start_utc: "2026-01-02T06:00:00Z", end_utc: "2026-01-09T06:00:00Z", feed_flows: { F: 1 } };
const plan = (wanted, taken = ["uno"]) => m.next.planScenario(scenario, { profile: weather, start: "2026-01-02", days: 7, ...wanted }, taken);
assert.deepEqual(plan({}), { scenario, save: false, why: null }, "nothing changed: the saved one runs as it is");
const moved = plan({ start: "2026-01-10", days: 2 });
assert.deepEqual([moved.scenario.id, moved.scenario.start_utc, moved.scenario.end_utc, moved.scenario.feed_flows, moved.save], ["prova-2", "2026-01-10T06:00:00Z", "2026-01-12T06:00:00Z", { F: 1 }, true]);
assert.match(plan({ days: 60 }).why, /Questo meteo va dal/);
assert.equal(plan({ days: 0 }).scenario, null);
assert.equal(plan({}, []).save, true, "a first scenario is saved before it runs");
assert.equal(m.next.runLeft(0.25, 10), 30);
// The tolerance is the operator's: a suggested value is offered and written as engineers read it.
assert.deepEqual(["0.0001", "0.00005", "1e-6", "", "abc"].map(m.fluid.toleranceText), ["10⁻⁴", "5·10⁻⁵", "10⁻⁶", "–", "–"]);
assert.deepEqual(["turbulent_rans", "laminar"].map(m.fluid.suggestedTolerance), ["0.0001", "0.00001"]);
{ // Typing a number passes through other regimes; what was chosen comes back, and a tolerance of one's own never changes.
  const T = m.fluid.TOLERANCE, kept = {}, mine = { regime: "turbulent_rans", turbulence_model: "kEpsilon", wall_treatment: "wall_function", [T]: "0.0001" };
  const passing = m.fluid.switchRegime(mine, "laminar", kept);
  assert.deepEqual([passing.wall_treatment, passing[T]], ["resolved", "0.00001"]);
  assert.deepEqual(m.fluid.switchRegime(passing, "turbulent_rans", kept), mine);
  assert.equal(m.fluid.switchRegime({ ...mine, [T]: "0.000003" }, "laminar", {})[T], "0.000003");
}
{ // A scenario with more than one weather keeps the others and says which one it runs on.
  const two = { ...scenario, profiles: [{ profile_id: "sea", digest: "s" }, { profile_id: "w", digest: "d" }], forcing_profile_id: "w" };
  const made = m.next.planScenario(two, { profile: { ...weather, profile_id: "w2", digest: "d2" }, start: "2026-01-02", days: 2 }, ["uno"]).scenario;
  assert.deepEqual([made.profiles.map((row) => row.profile_id), made.forcing_profile_id], [["w2", "sea"], "w2"]);
}
assert.match(f.stageText("finished", 10, true), /non a convergenza/);
assert.match(f.stopKeptText({ state: "finished", user_stopped_kept: true }), /non a convergenza/);
assert.equal(f.stopKeptText({ state: "finished", user_stopped_kept: false }), null);
