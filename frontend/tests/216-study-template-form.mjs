// Spec 216 contract 8/9 + spec 455: the study template form is rendered from the backend contract schema and builds
// a server-valid typed contract from the derived domain only.
import assert from "node:assert/strict";
import fs from "node:fs";
import { boundsText, buildStudyContract, fieldId, fieldProblem, formFromStudyContract, initialStudyTemplateForm, inletChoices, isCoarseMesh,
  leafFields, normalizeStudyTemplateForm, serverFieldErrors, shortDigest, sourceLabel, wallTreatmentsFor } from "../src/pages/studyTemplateForm.ts";

const schema = JSON.parse(fs.readFileSync(new URL("./fixtures/pipe-study-contract-schema.json", import.meta.url), "utf8"));
const fields = leafFields(schema);
const byPath = Object.fromEntries(fields.map((field) => [field.path, field]));

const domain = { domain_version: "cfd_pipe_fluid_domain_v1", geometry_digest: "geometry_spec:" + "a".repeat(64),
  source_part_id: "tube-1", inner_diameter_m: 0.046, length_m: 2.6, patches: ["inlet", "outlet", "wall"] };
const withValues = (patch, inletChoice = "inlet.mean_velocity_m_s") => {
  const base = initialStudyTemplateForm(fields);
  return normalizeStudyTemplateForm({ values: { ...base.values, "inlet.mean_velocity_m_s": "0.5", ...patch }, inletChoice });
};

// Coverage: every leaf of the served schema (domain excepted) has a control, computed independently of leafFields.
const defs = schema.$defs;
const schemaLeaves = [];
const walk = (node, prefix) => {
  for (const [name, prop] of Object.entries(node.properties)) {
    const path = prefix ? `${prefix}.${name}` : name;
    if (!prefix && name === "domain") continue;
    const ref = prop.$ref ?? prop.allOf?.find((item) => item.$ref)?.$ref;
    if (ref) walk(defs[ref.split("/").pop()], path); else schemaLeaves.push(path);
  }
};
walk(schema, "");
assert.ok(schemaLeaves.length >= 15);
assert.deepEqual(schemaLeaves.filter((path) => !byPath[path]), [], "a contract leaf has no control");
assert.equal(fields.length, schemaLeaves.length);
for (const path of schemaLeaves) assert.ok(fieldId(path).startsWith("study-"), path);
assert.equal(new Set(schemaLeaves.map(fieldId)).size, schemaLeaves.length);

// units and bounds come from the schema
assert.equal(byPath["fluid.density_kg_m3"].unit, "kg/m³");
assert.equal(byPath["inlet.flow_rate_m3_s"].unit, "m³/s");
assert.equal(byPath["solver.wall_time_limit_s"].unit, "s");
assert.equal(byPath["outlet_pressure_pa"].unit, "Pa");
assert.deepEqual([byPath.mesh_level.min, byPath.mesh_level.max], [-2, 4]);
assert.equal(byPath["inlet.mean_velocity_m_s"].max, 50);
assert.equal(boundsText(byPath["fluid.density_kg_m3"]), "kg/m³; > 0, ≤ 5000");
assert.deepEqual(inletChoices(fields).map((field) => field.path), ["inlet.mean_velocity_m_s", "inlet.flow_rate_m3_s"]);
assert.ok(isCoarseMesh(-2) && isCoarseMesh(-1) && !isCoarseMesh(0));

const defaults = initialStudyTemplateForm(fields);
assert.equal(defaults.values["fluid.density_kg_m3"], "998.2");
assert.equal(defaults.values["fluid.dynamic_viscosity_pa_s"], "0.001002");
assert.equal(defaults.values["fluid.name"], "water_20C");
assert.equal(defaults.values["solver.max_iterations"], "20000");
assert.equal(defaults.values.mesh_level, "1");

// turbulent velocity inlet: model and wall treatment carried, domain copied verbatim from the server value
const t = buildStudyContract(withValues({}), fields, domain);
assert.deepEqual(t.problems, []);
assert.deepEqual(t.fieldErrors, {});
assert.equal(t.contract.domain, domain);
assert.equal(t.contract.inlet.mean_velocity_m_s, 0.5);
assert.equal("flow_rate_m3_s" in t.contract.inlet, false);
assert.equal(t.contract.regime, "turbulent_rans");
assert.equal(t.contract.turbulence_model, "kOmegaSST");
assert.equal(t.contract.wall_treatment, "low_re_resolved");
assert.equal(t.contract.outlet_pressure_pa, 0);
assert.equal(t.contract.mesh_level, 1);
assert.deepEqual(t.contract.solver, { max_iterations: 20000, residual_target: 1e-6, wall_time_limit_s: 1800 });
assert.equal(t.contract.fluid.name, "water_20C");
assert.ok(Math.abs(t.reynolds - 0.5 * 0.046 * 998.2 / 1.002e-3) < 1e-6);

// laminar: no turbulence model, resolved wall
const l = buildStudyContract(withValues({ regime: "laminar", "inlet.mean_velocity_m_s": "0.005" }), fields, domain);
assert.deepEqual(l.problems, []);
assert.equal(l.contract.turbulence_model, null);
assert.equal(l.contract.wall_treatment, "resolved");

// flow-rate inlet: only the flow rate is sent; Reynolds uses the velocity it implies
const q = 0.5 * Math.PI * 0.046 ** 2 / 4;
const flow = buildStudyContract(withValues({ "inlet.flow_rate_m3_s": String(q), "inlet.mean_velocity_m_s": "7" }, "inlet.flow_rate_m3_s"), fields, domain);
assert.deepEqual(flow.fieldErrors, {});
assert.equal(flow.contract.inlet.flow_rate_m3_s, q);
assert.equal("mean_velocity_m_s" in flow.contract.inlet, false);
assert.ok(Math.abs(flow.reynolds - t.reynolds) < 1e-6);

// non-default solver, inlet turbulence, outlet pressure, fluid name and coarse mesh round-trip through the form
const advanced = buildStudyContract(withValues({ "solver.max_iterations": "500", "solver.residual_target": "0.00001", "solver.wall_time_limit_s": "600",
  "inlet.turbulence_intensity": "0.1", "inlet.mixing_length_over_d": "0.1", outlet_pressure_pa: "-250.5", "fluid.name": "brine_1", mesh_level: "-2" }), fields, domain);
assert.deepEqual(advanced.fieldErrors, {});
assert.equal(advanced.contract.mesh_level, -2);
assert.equal(advanced.contract.outlet_pressure_pa, -250.5);
assert.equal(advanced.contract.fluid.name, "brine_1");
assert.equal(advanced.contract.solver.max_iterations, 500);

// regime / model / wall compatibility
assert.deepEqual(wallTreatmentsFor("laminar", "kEpsilon"), ["resolved"]);
assert.deepEqual(wallTreatmentsFor("turbulent_rans", "kEpsilon"), ["wall_function"]);
assert.equal(withValues({ turbulence_model: "kEpsilon" }).values.wall_treatment, "wall_function");
assert.equal(withValues({ regime: "laminar" }).values.wall_treatment, "resolved");

// schema bounds are refused with a field error; no contract is built
const bad = (patch, path, pattern, choice) => {
  const r = buildStudyContract(withValues(patch, choice), fields, domain);
  assert.equal(r.contract, null);
  assert.match(r.fieldErrors[path] ?? "", pattern, `${JSON.stringify(patch)} -> ${JSON.stringify(r.fieldErrors)}`);
};
bad({ "inlet.mean_velocity_m_s": "" }, "inlet.mean_velocity_m_s", /Required/);
bad({ "inlet.mean_velocity_m_s": "abc" }, "inlet.mean_velocity_m_s", /number/);
bad({ "inlet.mean_velocity_m_s": "51" }, "inlet.mean_velocity_m_s", /at most 50/);
bad({ "inlet.flow_rate_m3_s": "0" }, "inlet.flow_rate_m3_s", /above 0/, "inlet.flow_rate_m3_s");
bad({ "fluid.density_kg_m3": "0" }, "fluid.density_kg_m3", /above 0/);
bad({ "fluid.dynamic_viscosity_pa_s": "11" }, "fluid.dynamic_viscosity_pa_s", /at most 10/);
bad({ mesh_level: "5" }, "mesh_level", /at most 4/);
bad({ mesh_level: "-3" }, "mesh_level", /at least -2/);
bad({ mesh_level: "1.5" }, "mesh_level", /whole/);
bad({ "solver.max_iterations": "5" }, "solver.max_iterations", /at least 10/);
bad({ "solver.residual_target": "0.01" }, "solver.residual_target", /below 0.01/);
bad({ "fluid.name": "bad name!" }, "fluid.name", /Must match/);
assert.equal(fieldProblem(byPath.outlet_pressure_pa, "1e3"), null);
assert.equal(buildStudyContract(withValues({}), fields, null).contract, null);
assert.match(buildStudyContract(withValues({}), fields, null).problems[0], /fluid domain is unknown/);
// physics beyond the schema bounds (Reynolds range, development length) is left to the backend
assert.ok(buildStudyContract(withValues({ "inlet.mean_velocity_m_s": "0.01" }), fields, domain).contract);
assert.ok(buildStudyContract(withValues({}), fields, { ...domain, length_m: 0.2 }).contract);

assert.equal(shortDigest("sha256:" + "ab".repeat(32)), "abababababab");

// Saved templates of either inlet mode with non-default values open and rebuild to the same contract.
const rebuild = (saved) => buildStudyContract(formFromStudyContract(saved, fields), fields, domain).contract;
assert.deepEqual(rebuild(advanced.contract), advanced.contract);
assert.deepEqual(rebuild(flow.contract), flow.contract);
assert.deepEqual(rebuild(t.contract), t.contract);
const savedWithNulls = { ...t.contract, inlet: { ...t.contract.inlet, flow_rate_m3_s: null, turbulence_intensity: 0.05, mixing_length_over_d: 0.07 } };
assert.deepEqual(rebuild(savedWithNulls).inlet.mean_velocity_m_s, 0.5);
assert.equal(formFromStudyContract(flow.contract, fields).inletChoice, "inlet.flow_rate_m3_s");
// a setting the schema has no control for is refused instead of silently dropped
assert.equal(formFromStudyContract({ ...t.contract, extra_setting: 1 }, fields), null);

assert.deepEqual(serverFieldErrors("contract.solver.max_iterations: Input should be >= 10; contract: Value error, x"),
  { "solver.max_iterations": "Input should be >= 10" });

// the domain is never a form field, controls come from the schema, and the PUT sends the component revision and active version
const panel = fs.readFileSync(new URL("../src/pages/StudyTemplatesPanel.tsx", import.meta.url), "utf8");
assert.ok(!/domain\.(inner_diameter_m|length_m|geometry_digest)\s*=/.test(panel) && !/id="study-(diameter|length)/.test(panel));
assert.match(panel, /getComponentStudyContractSchema/);
assert.match(panel, /leafFields\(schema\)/);
const api = fs.readFileSync(new URL("../src/api/designProject.ts", import.meta.url), "utf8");
assert.match(api, /cfd-study-templates\/\$\{encodeURIComponent\(contract\.regime\)\}`, "PUT", \{\s*contract, expected_revision: component\.revision, expected_active_version_id: versionId/);
assert.match(api, /cfd-study-contract-schema/);
const runs = fs.readFileSync(new URL("../src/pages/CfdRunsPanel.tsx", import.meta.url), "utf8");
assert.match(runs, /Contract unavailable/);
assert.match(runs, /getComponentCfdRun\(/);
console.log("216 study template form: ok");

assert.equal(sourceLabel("user"), "User");
assert.equal(sourceLabel("agent"), "Agent action");
assert.equal(sourceLabel(undefined), "Unknown");
assert.equal(sourceLabel("agent:local:opaque"), "Unknown");
const templatePanel = fs.readFileSync(new URL("../src/pages/StudyTemplatesPanel.tsx", import.meta.url), "utf8");
assert.match(templatePanel, /sourceLabel\(item.source\)/);
