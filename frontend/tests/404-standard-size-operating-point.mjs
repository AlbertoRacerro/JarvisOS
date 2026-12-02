import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const require = createRequire(import.meta.url);
const mod = { exports: {} };
const code = ts.transpileModule(read("src/components/BenchRunsPanel.tsx"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX }
}).outputText;
new Function("require", "module", "exports", code)(
  (name) =>
    name === "../api/benchRuns"
      ? {}
      : name === "./ui/NumericInput"
        ? { __esModule: true, default: (props) => React.createElement("input", props) }
        : require(name),
  mod,
  mod.exports
);

const { evaluatorName } = mod.exports;
assert.equal(evaluatorName("fluids.standard_pipe_size"), "Diametro commerciale più vicino");
assert.equal(evaluatorName("pumps.operating_point"), "Punto di lavoro della pompa");
console.log("404 standard size and operating point: OK");
