import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const module = { exports: {} };
const code = ts.transpileModule(readFileSync(resolve(root, "src/components/coding/UsageRing.tsx"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX }
}).outputText;
const AppLink = ({ navigate, ...props }) => React.createElement("a", props);
new Function("require", "module", "exports", code)(name => name === "../../api/coding" ? {} : name === "../../app/AppLink" ? { default: AppLink } : require(name), module, module.exports);
const { UsageRingView, tightestQuota } = module.exports;

const win = (kind, used, extra = {}) => ({ id: kind, label: null, kind, used_percent: used, remaining_percent: used === null ? null : 100 - used, resets_at: null, exhausted: false, stale: false, ...extra });
const data = { state: "ok", read_at: "2026-12-25T12:00:00Z", providers: [
  { provider: "claude", label: "Claude", status: "ok", windows: [win("five_hour", 24), win("weekly", 98), win("pool", 99)] },
  { provider: "codex", label: "Codex (ChatGPT)", status: "ok", windows: [win("weekly", 100, { exhausted: true }), win("five_hour", null)] },
  { provider: "antigravity", label: "Antigravity", status: "unavailable", windows: [win("weekly", 99)] }
] };
assert.equal(tightestQuota(data).provider, "Claude", "used-up, unread and pool quotas do not hide the one about to end");
assert.equal(tightestQuota(data).window.kind, "weekly");
assert.equal(tightestQuota(null), null);
const html = renderToStaticMarkup(React.createElement(UsageRingView, { data, navigate() {} }));
assert.ok(html.includes("/coding/runtime?view=quote") && html.includes("Claude, settimana, 2% rimasto") && html.includes('data-state="low"'));
const empty = renderToStaticMarkup(React.createElement(UsageRingView, { data: null, navigate() {} }));
assert.ok(empty.includes('data-state="empty"') && !empty.includes("0%"), "an unread quota is never shown as zero");
console.log("usage ring: ok");
