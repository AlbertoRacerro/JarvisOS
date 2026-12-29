// The Requisiti panel closes with the page and with Esc; the external theme is the default when nobody chose.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => readFileSync(resolve(root, rel), "utf8");
const require = createRequire(import.meta.url);

const panel = read("src/components/design/DesignRequirements.tsx");
assert.match(panel, /const page = place\.split\(":"\)\[0\];/, "the page is the stage, not the selected part");
assert.match(panel, /useEffect\(\(\) => \{ setOpen\(false\);[^}]*\}, \[page\]\);/, "the panel closes when the page changes");
assert.match(panel, /window\.addEventListener\("keydown", onKey\)/);
assert.match(panel, /event\.key === "Escape" && !event\.defaultPrevented/, "Esc closes it wherever the focus is");

const store = new Map();
const links = [];
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.window = {
  localStorage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => { store.set(k, String(v)); } },
  dispatchEvent() {}, addEventListener() {}, removeEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
};
globalThis.document = {
  documentElement: { dataset: {}, style: { colorScheme: "", setProperty() {} } },
  head: { appendChild(el) { links.push(el); return el; }, querySelectorAll: () => links.filter((el) => el.attrs.get("data-jarvis-external-theme") === "1") },
  createElement: () => { const attrs = new Map(); const el = { attrs, setAttribute: (k, v) => attrs.set(k, String(v)), getAttribute: (k) => attrs.get(k) ?? null, addEventListener() {}, remove() { links.splice(links.indexOf(el), 1); } }; return el; },
};
const mod = { exports: {} };
new Function("require", "module", "exports", ts.transpileModule(read("src/theme.ts"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText.replace(/import\.meta\.env/g, "({ DEV: false })"))(require, mod, mod.exports);
const theme = mod.exports;

const available = { configured: true, available: true, id: "t", name: "T", version: "1", stylesheets: ["/system/theme/assets/a.css"], presence_module: null, fallback_reason: null };
const missing = { configured: false, available: false, id: null, name: null, version: null, stylesheets: [], presence_module: null, fallback_reason: "not_configured" };

assert.equal(theme.DEFAULT_THEME_MODE, "custom");
assert.equal(theme.readThemeModePreference(), "custom", "no choice: the external theme");
assert.equal((await theme.syncExternalTheme({ loadDescriptor: async () => available })).active, true);

// No external theme: the built-in one, no error, and nothing written, so a theme that arrives later still applies.
links.length = 0;
const none = await theme.syncExternalTheme({ loadDescriptor: async () => missing });
assert.equal(none.active, false);
assert.equal(links.length, 0);
assert.equal(store.has(theme.THEME_MODE_STORAGE_KEY), false, "a fallback without a choice stores nothing");
assert.equal((await theme.syncExternalTheme({ loadDescriptor: async () => { throw new Error("down"); } })).active, false);
assert.equal(store.has(theme.THEME_MODE_STORAGE_KEY), false);
assert.equal((await theme.syncExternalTheme({ loadDescriptor: async () => available })).active, true);

// An explicit choice of the built-in theme is respected.
store.set(theme.THEME_MODE_STORAGE_KEY, "default");
links.length = 0;
const chosen = await theme.syncExternalTheme({ loadDescriptor: async () => available });
assert.equal(chosen.active, false);
assert.equal(links.length, 0);

// An explicit custom choice that fails still falls back to the built-in one and remembers it.
store.set(theme.THEME_MODE_STORAGE_KEY, "custom");
await theme.syncExternalTheme({ loadDescriptor: async () => missing });
assert.equal(store.get(theme.THEME_MODE_STORAGE_KEY), "default");
console.log("ok");
