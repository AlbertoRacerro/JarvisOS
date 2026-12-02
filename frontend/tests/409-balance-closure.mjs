import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const api = read("src/api/processDraft.ts");
const runResults = read("src/components/process/RunResults.tsx");
const runResultsCss = read("src/components/process/RunResults.css");
const dynResults = read("src/components/dynamic/RunResultsView.tsx");

// Spec 409: ResultsView carries optional balance_closure report
assert.ok(api.includes("export type BalanceClosureCheck"), "BalanceClosureCheck type exported");
assert.ok(api.includes("export type BalanceClosureReport"), "BalanceClosureReport type exported");
assert.ok(api.includes("balance_closure?: BalanceClosureReport;"), "ResultsView includes optional balance_closure");

// Spec 409: existing TABS literal strings remain untouched
assert.ok(
  runResults.includes('const TABS = ["Summary", "Boundary", "Streams", "Balances & findings"] as const;'),
  "ResultsWorkspace TABS array unchanged",
);

// Spec 409: RunResults.tsx renders balance-closure-banner above results-tabs when flagged
const viewStatusIdx = runResults.indexOf("<ViewStatus view={view} stale={stale} staleNote={staleNote} />");
const bannerIdx = runResults.indexOf('data-testid="balance-closure-banner"');
const tabsIdx = runResults.indexOf('className="results-tabs"');
assert.ok(viewStatusIdx > 0 && bannerIdx > viewStatusIdx && tabsIdx > bannerIdx,
  "balance-closure-banner renders below ViewStatus and above results-tabs");
assert.ok(runResults.includes('role="alert" className="balance-closure-alert" data-testid="balance-closure-banner"'),
  "balance-closure-banner has role=alert and balance-closure-alert class");
assert.ok(runResults.includes("Bilancio non chiuso — verificare prima di usare i risultati"),
  "Italian balance-closure banner headline present");
assert.ok(runResultsCss.includes(".balance-closure-alert"), "CSS class .balance-closure-alert defined");

// Spec 409: Balances & findings tab renders Verifica chiusura bilanci table with Italian status labels
assert.ok(runResults.includes("<h4>Verifica chiusura bilanci</h4>"), "Verifica chiusura bilanci heading present");
assert.ok(runResults.includes('data-testid="balance-closure-table"'), "balance-closure-table testid present");
for (const label of ["Chiuso", "Non chiuso", "Non modellato", "Non disponibile"]) {
  assert.ok(runResults.includes(`"${label}"`), `Italian closure status label ${label} present`);
}

// Spec 409: Dynamic RunResultsView renders dynamic-balance-closure-banner above Key figures
const dynBannerIdx = dynResults.indexOf('data-testid="dynamic-balance-closure-banner"');
const keyFiguresIdx = dynResults.indexOf("<h5>Key figures</h5>");
assert.ok(dynBannerIdx > 0 && keyFiguresIdx > dynBannerIdx,
  "dynamic-balance-closure-banner renders above Key figures");
assert.ok(dynResults.includes('role="alert" className="dyn-warning" data-testid="dynamic-balance-closure-banner"'),
  "dynamic-balance-closure-banner has role=alert and dyn-warning class");

console.log("409 balance closure checks passed");
