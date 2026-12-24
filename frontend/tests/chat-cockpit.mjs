import assert from "node:assert/strict";
import { compactTokens, contextFill, firstWords, seenInputs, sentByDefault, splitAnswer } from "../src/components/ai/chatPresentation.ts";
import { modelDisplayName } from "../src/components/ai/modelDisplayName.ts";

const answer = splitAnswer("Answer: 171 Pa.\nIt is turbulent.\n\n**Numbers:**\n- Re = 23,900\n- λ = 0.0254\n\nSources: Haaland (1983)\n\n## Caveats\nSmooth pipe.\n");
assert.equal(answer.lead, "171 Pa.\nIt is turbulent.");
assert.deepEqual(answer.sections.map(({ kind, count }) => [kind, count]), [["numbers", 2], ["sources", 1], ["caveats", 1]]);
assert.deepEqual(splitAnswer("Risposta: ok\nFonti: nessuna\nLimiti: tubo liscio").sections.map(({ kind, count }) => [kind, count]), [["sources", 0], ["caveats", 1]]);

assert.deepEqual(splitAnswer("It is 5 bar. Numbers: p = 5 bar. Sources: none").sections.map(({ body }) => body), ["p = 5 bar.", "none"]);

// A conclusion written after the numbers stays in view.
const after = splitAnswer("5 bar.\n\nNumbers:\n- p = 5 bar\n\n- Q = 2 L/s\n\nThe pump is undersized: do not start it.\n\n## Caveats\n- estimate\n\n## Next steps\n- measure");
assert.equal(after.lead, "5 bar.\n\nThe pump is undersized: do not start it.\n\n## Next steps\n- measure");
assert.deepEqual(after.sections.map(({ kind, count }) => [kind, count]), [["numbers", 2], ["caveats", 1]]);

assert.equal(splitAnswer("5 bar.\n\nSources:\n- ref 1\n\n**Conclusion:** use pump B, not A.").lead, "5 bar.\n\n**Conclusion:** use pump B, not A.");
assert.equal(splitAnswer("5 bar.\n\nSources:\n- ref 1\n**Conclusion:** use B.").lead, "5 bar.\n\n**Conclusion:** use B.");
assert.equal(splitAnswer("5 bar.\n\nSources:\n- ref 1\n\n1. Close V1\n2. Open V2").lead, "5 bar.\n\n1. Close V1\n2. Open V2");
assert.equal(splitAnswer("5 bar.\n\nSources:\n1. ref 1\n\n2. ref 2").lead, "5 bar.");

// Text that only mentions the words, code, or an answer made of sections alone stays whole.
for (const whole of ["Numbers in the table are wrong.\nSources differ.", "```\nNumbers: 1\n```", "Numbers:\n- 1"]) {
  assert.deepEqual(splitAnswer(whole), { lead: whole, sections: [] });
}

assert.deepEqual([842, 12_440, 20_000, 131_072].map(compactTokens), ["842", "12.4k", "20k", "131k"]);
assert.equal(contextFill(0, 65_536), null);
assert.deepEqual([10_000, 50_000, 62_000].map((used) => contextFill(used, 65_536)?.tone), ["ok", "high", "full"]);

assert.equal(modelDisplayName("Qwen4-35B-A3B-STQ-2.750bpw-12GB"), "Qwen 4 35B");
assert.equal(modelDisplayName("qwen4-35b-a3b-stq"), "Qwen 4 35B");
// Kept answers: the newest six go with a message, unless the user chose.
const kept = Array.from({ length: 9 }, (_, index) => ({ id: `k${index}` }));
const carried = { page: null, files: [], kept: [], records: false, images: 0 };
assert.equal(seenInputs(carried), "");
assert.equal(seenInputs({ ...carried, project: true }), "project sheet");
assert.equal(seenInputs({ ...carried, page: "Process draft", files: ["a.csv"], kept: ["Pump"], records: true, images: 2 }), "Process draft · a.csv · 2 images · project records · kept: Pump");
const sent = (chosen) => sentByDefault(kept, chosen).map(({ id }) => id).join(" ");
assert.equal(sent({}), "k0 k1 k2 k3 k4 k5");
assert.equal(sent({ k1: false, k8: true }), "k0 k2 k3 k4 k5 k8");
assert.equal(sent(Object.fromEntries(kept.map(({ id }) => [id, false]))), "");
assert.equal(firstWords("Use pump P2. It has the highest head of the three.", 30), "Use pump P2. It has the…");
assert.equal(firstWords("Use pump P2, it is best. It has the highest head.", 40), "Use pump P2, it is best.");
assert.equal(firstWords("  short ", 40), "short");
console.log("Chat cockpit presentation: PASS");
