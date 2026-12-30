import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import * as presentation from "../src/components/ai/workspaceActionPresentation.ts";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const module = { exports: {} };
const code = ts.transpileModule(readFileSync(resolve(root, "src/components/ai/WorkspaceActionCards.tsx"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX }
}).outputText;
new Function("require", "module", "exports", code)(name => name === "./workspaceActionPresentation" ? presentation : name.startsWith(".") ? {} : require(name), module, module.exports);
const { default: Cards, doneOnComputer, rowTitle } = module.exports;

const action = (id, state, summary, extra = {}) => ({ action_id: id, surface: "local_shell", state, summary, reason: null, undo_available: false, changes: [], request: { actions: [] }, origin: { kind: "local" }, ...extra });
const read = action("a", "applied", "Comando eseguito (exit 0): ls");
const failed = action("b", "applied", "Comando eseguito (exit 2): ls nothing");
const changed = action("c", "applied", "Comando eseguito (exit 0): sed -i s/a/b/ f", { undo_available: true, changes: [{ label: "~/f", before: null, after: "--- ~/f (prima)\n+++ ~/f (dopo)\n@@ -1 +1 @@\n-a\n+b" }] });
const undone = action("d", "undone", "Comando eseguito (exit 0): rm f");

assert.equal(rowTitle(read), "ls");
assert.equal(rowTitle(failed), "Errore 2 · ls nothing");
// A command that was taken back was still run.
assert.equal(doneOnComputer([read, failed, changed, undone]), "4 comandi · 1 modifica annullabile · 1 annullata");
assert.equal(doneOnComputer([undone]), "1 comando · 1 annullata");
const none = async () => undefined;
const html = renderToStaticMarkup(React.createElement(Cards, { actions: [read, changed], onApply: none, onDismiss: none, onUndo: none }));
assert.ok(html.includes(">Annulla<") && html.includes("~/f") && !html.includes("(prima)") && !html.includes("Comando eseguito (exit 0): ls</summary>"));
console.log("done drawer: ok");
