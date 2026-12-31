import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

// Failure recap for dynamic simulation runs: pure logic in dynamicLogic.ts and wiring in RunResultsView.tsx.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const js = ts.transpileModule(read("src/components/dynamic/dynamicLogic.ts"), {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
}).outputText;
const L = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

// 1. STATE_NEGATIVE from backend/app/modules/process_stack/dynamic_engine.py (_valid_state, lines 2219-2223)
{
  const recap = L.formatFailureRecap({
    code: "STATE_NEGATIVE",
    message: "N concentration became materially negative.",
    detail: { unit: "PBR_1", channel: "N", value: -0.025 },
  });
  assert.equal(recap.componentId, "PBR_1");
  assert.equal(recap.timeS, null);
  assert.match(recap.sentence, /N became negative/);
  assert.match(recap.sentence, /-0\.025 kg\/m3/);
  assert.match(recap.sentence, /on PBR_1/);
}

// 1b. STATE_NEGATIVE with lastTimeS must phrase honestly as "after reaching ..." and include unit kg/m3.
{
  const recap = L.formatFailureRecap(
    {
      code: "STATE_NEGATIVE",
      message: "N concentration became materially negative.",
      detail: { unit: "PBR_1", channel: "N", value: -0.025 },
    },
    { lastTimeS: 1800 },
  );
  assert.equal(recap.componentId, "PBR_1");
  assert.equal(recap.timeS, 1800);
  assert.match(recap.sentence, /-0\.025 kg\/m3/);
  assert.match(recap.sentence, /after reaching 30 min \(1800 s\)/);
  assert.doesNotMatch(recap.sentence, /\bat 30 min/);
}

// 2. STATE_NONPHYSICAL from backend/app/modules/process_stack/dynamic_engine.py (_valid_state, lines 2227-2231)
{
  const recap = L.formatFailureRecap({
    code: "STATE_NONPHYSICAL",
    message: "Culture temperature for PBR_2 became nonpositive.",
    detail: { unit: "PBR_2", channel: "T", value: 0 },
  });
  assert.equal(recap.componentId, "PBR_2");
  assert.equal(recap.timeS, null);
  assert.match(recap.sentence, /Culture temperature T became nonpositive \(0 K\) on PBR_2/);
}

// 3. SOLVER_FAILED from backend/app/modules/process_stack/dynamic_engine.py (line 2040)
{
  const recap = L.formatFailureRecap({
    code: "SOLVER_FAILED",
    message: "CVODE failed with flag -4",
    detail: { segment_s: [3600, 7200] },
  });
  assert.equal(recap.componentId, null);
  assert.equal(recap.timeS, 3600);
  assert.match(recap.sentence, /from 1 h \(3600 s\) to 2 h \(7200 s\)/);
  assert.match(recap.sentence, /cause is not recorded/);
}

// 4. OPTICS_TAU_MAX from backend/app/modules/process_stack/dynamic_engine.py (_valid_state, line 2251)
{
  const recap = L.formatFailureRecap({
    code: "OPTICS_TAU_MAX",
    message: "Optical depth exceeds the model limit.",
    detail: { unit: "PBR_1" },
  });
  assert.equal(recap.componentId, "PBR_1");
  assert.equal(recap.timeS, null);
  assert.match(recap.sentence, /Optical depth exceeded the model limit on PBR_1/);
}

// 5. STATE_NONFINITE from backend/app/modules/process_stack/dynamic_engine.py (_valid_state, line 2213)
{
  const recap = L.formatFailureRecap(
    { code: "STATE_NONFINITE", message: "CVODE produced a nonfinite state.", detail: {} },
    { lastTimeS: 1800 },
  );
  assert.equal(recap.componentId, null);
  assert.equal(recap.timeS, 1800);
  assert.match(recap.sentence, /non-finite state value/);
  assert.match(recap.sentence, /30 min \(1800 s\)/);
  assert.match(recap.sentence, /cause is not recorded/);
}

// 6. BALANCE_NOT_CLOSED from backend/app/modules/process_stack/dynamic_engine.py (lines 2124-2126)
{
  const recap = L.formatFailureRecap({
    code: "BALANCE_NOT_CLOSED",
    message: "The run's aggregate inventory balance does not close.",
    detail: {
      nitrogen_total: { residual_kg: 0.012, tolerance_kg: 0.001 },
    },
  });
  assert.equal(recap.componentId, null);
  assert.equal(recap.timeS, null);
  assert.match(recap.sentence, /nitrogen_total: residual 0\.012 kg, tolerance 0\.001 kg/);
}

// 7. Generic DYNAMIC_FAILED from backend/app/modules/process_stack/dynamic_engine.py (line 2180)
{
  const recap = L.formatFailureRecap(
    { code: "DYNAMIC_FAILED", message: "unexpected boom", detail: {} },
    { lastTimeS: 7200 },
  );
  assert.equal(recap.componentId, null);
  assert.equal(recap.timeS, 7200);
  assert.match(recap.sentence, /at step DYNAMIC_FAILED/);
  assert.match(recap.sentence, /after reaching 2 h \(7200 s\)/);
  assert.match(recap.sentence, /cause is not recorded/);
}

// 8. Source wiring in RunResultsView.tsx: recap first, conditional jump buttons, raw text under collapsed Technical details.
const view = read("src/components/dynamic/RunResultsView.tsx");
assert.match(view, /formatFailureRecap/);
assert.match(view, /data-failure-recap/);
assert.match(view, /data-failure-recap-sentence/);
assert.match(view, /data-jump-component=/);
assert.match(view, /data-jump-time=/);
assert.match(view, /<details className="dyn-failure-details" data-failure-technical-details>/);
assert.match(view, /<summary>Technical details<\/summary>/);
assert.match(view, /<Refusal code=\{run\.error\.code\}/);

console.log("dynamic-failure-recap ok");
