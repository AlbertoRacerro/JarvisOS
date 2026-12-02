import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Spec 412: the collapsed "Libreria di euristiche" section on MemorySearch.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const page = read("src/pages/MemorySearch.tsx");
const section = read("src/components/memory/HeuristicsLibrary.tsx");
const api = read("src/api/consult.ts");

assert.match(page, /<HeuristicsLibrary workspaceId=\{activeWorkspaceId\} \/>/, "mounted in MemorySearch");
assert.match(
  section,
  /<details[\s\S]*?<summary>Libreria di euristiche<\/summary>/,
  "collapsed details section title",
);
assert.match(section, /Cerca per situazione/, "situation query label");
assert.match(section, /aria-label="Dominio euristiche"/, "domain selector");
for (const domain of ["Tutti", "process", "cfd", "cad", "economics", "general"]) {
  assert.match(section, new RegExp(`label: "${domain}"`), `domain option ${domain}`);
}
assert.match(section, /Metodo/, "builtin source badge");
assert.match(section, /Consulto salvato/, "consult source badge");
assert.match(section, /requestSeqRef\.current/, "monotonic request sequence guard");
assert.match(api, /\/ai\/consult\/heuristics/, "calls backend heuristics route");

console.log("engineering heuristics library: ok");
