import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Spec 398: the "Confronta versioni" section in the Versions fold.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const page = read("src/pages/DesignProject.tsx");
const section = read("src/components/design/VersionPareto.tsx");
const api = read("src/api/designProject.ts");

assert.match(page, /<summary>Versions<\/summary>[\s\S]*<VersionPareto projectId=\{projectId\} \/>/, "mounted in the Versions fold");
assert.match(section, /<details className="design-project__pareto"[\s\S]*?<summary>Confronta versioni<\/summary>/, "collapsed section title");
assert.match(section, />Calcola fronte<\/button>/, "compute button");
assert.match(section, /type="checkbox" aria-label=\{`Include \$\{kpi\.name\}`\}/, "include checkbox per KPI");
assert.match(section, /<option value="minimize">Minimise<\/option><option value="maximize">Maximise<\/option>/, "sense select");
assert.match(section, /<NumericInput min=\{0\} aria-label=\{`Weight for \$\{kpi\.name\}`\}/, "weight field");
assert.match(section, /Dominated by/, "dominated rows name the dominating version");
assert.match(section, /Versions without a comparable KPI/, "incomplete versions are listed");
assert.match(api, /\/pareto`/, "the call goes to the backend pareto route");
assert.doesNotMatch(section, /Math\.(min|max)|\.sort\(/, "the front is computed by the backend, not the browser");

console.log("version pareto section: ok");
