import assert from "node:assert/strict";
import { compactTokens, contextFill, splitAnswer } from "../src/components/ai/chatPresentation.ts";
import { modelDisplayName } from "../src/components/ai/modelDisplayName.ts";

const answer = splitAnswer("Answer: 171 Pa.\nIt is turbulent.\n\n**Numbers:**\n- Re = 23,900\n- λ = 0.0254\n\nSources: Haaland (1983)\n\n## Caveats\nSmooth pipe.\n");
assert.equal(answer.lead, "171 Pa.\nIt is turbulent.");
assert.deepEqual(answer.sections.map(({ kind, count }) => [kind, count]), [["numbers", 2], ["sources", 1], ["caveats", 1]]);
assert.equal(splitAnswer("Risposta: ok\nFonti: nessuna\nLimiti: tubo liscio").sections.length, 1);

assert.deepEqual(splitAnswer("It is 5 bar. Numbers: p = 5 bar. Sources: none").sections.map(({ body }) => body), ["p = 5 bar."]);

// Text that only mentions the words, code, or an answer made of sections alone stays whole.
for (const whole of ["Numbers in the table are wrong.\nSources differ.", "```\nNumbers: 1\n```", "Numbers:\n- 1"]) {
  assert.deepEqual(splitAnswer(whole), { lead: whole, sections: [] });
}

assert.deepEqual([842, 12_440, 20_000, 131_072].map(compactTokens), ["842", "12.4k", "20k", "131k"]);
assert.equal(contextFill(0, 65_536), null);
assert.deepEqual([10_000, 50_000, 62_000].map((used) => contextFill(used, 65_536)?.tone), ["ok", "high", "full"]);

assert.equal(modelDisplayName("Qwen4-35B-A3B-STQ-2.750bpw-12GB"), "Qwen 4 35B");
assert.equal(modelDisplayName("qwen4-35b-a3b-stq"), "Qwen 4 35B");
console.log("Chat cockpit presentation: PASS");
