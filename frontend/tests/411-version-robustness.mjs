import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Spec 411: the "Robustezza sugli scenari" section in the Versions fold.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const page = read("src/pages/DesignProject.tsx");
const section = read("src/components/design/VersionRobustness.tsx");
const api = read("src/api/designProject.ts");

assert.match(
  page,
  /<summary>Versions<\/summary>[\s\S]*<VersionRobustness projectId=\{projectId\} \/>/,
  "mounted in the Versions fold",
);
assert.match(
  section,
  /<details className="design-project__robustness">[\s\S]*?<summary>Robustezza sugli scenari<\/summary>/,
  "collapsed section title",
);
assert.match(section, /aria-label="Robustness metric"/, "metric selector");
assert.match(section, /Richiedi scenari comuni/, "require common scenarios checkbox");
assert.match(section, />\s*Valuta robustezza\s*<\/button>/, "evaluate button");
assert.match(section, /fragile_best\.detected/, "fragile-best warning banner");
assert.match(section, /aria-label="Scenario robustness"/, "percentile table");
assert.match(section, /Versions with incomplete scenario coverage/, "incomplete versions list");
assert.match(api, /\/robustness`/, "the call goes to the backend robustness route");
assert.doesNotMatch(
  section,
  /Math\.(min|max)|\.sort\(/,
  "robustness statistics and ranking are computed by the backend, not the browser",
);

console.log("version robustness section: ok");
