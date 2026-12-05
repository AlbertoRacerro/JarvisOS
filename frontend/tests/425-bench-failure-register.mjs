import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const page = readFileSync(resolve(root, "src/pages/CodingWorkbench.tsx"), "utf8");
const api = readFileSync(resolve(root, "src/api/coding.ts"), "utf8");

assert.ok(api.includes("bench_failures: BenchFailureRegister"), "ControlRoom must carry the failure register");
assert.ok(api.includes('status: "absent" | "invalid" | "unavailable"'), "the register type must model unavailable states");
assert.ok(page.includes('function BenchFailures('), "the Runtime failure panel is missing");
assert.ok(page.includes('aria-label="Benchmark failures"'), "the failure panel must have an accessible label");
assert.ok(page.includes("<BenchFailures register={room?.bench_failures} />"), "the panel must use the control-room projection");
for (const field of ["failure_class", "task", "arm", "example", "proposed_fix", "verification_case", "status", "review_state"]) {
  assert.ok(page.includes(`entry.${field}`), `${field} must be rendered from the allow-listed projection`);
}
assert.ok(!page.includes("entry.source"), "the panel must not display register source metadata");
assert.ok(!page.includes("entry.answer"), "the panel must not display raw answers");

console.log("425 benchmark failure register: PASS");
