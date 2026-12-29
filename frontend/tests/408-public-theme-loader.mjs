// Spec 408 PUBLIC-THEME-LOADER-1: semantic tokens, text scaling, opt-in local theme loader, PresenceSlot, and Settings controls.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (rel) => readFileSync(resolve(root, rel), "utf8");
const require = createRequire(import.meta.url);

function load(rel, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(read(rel), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 }
  }).outputText.replace(/import\.meta\.env/g, "({ DEV: false })");
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}

// 1. Semantic CSS custom properties & root scaling rule in tokens.css
const tokens = read("src/styles/tokens.css");
for (const prop of [
  "--jarvis-text-scale: 1",
  "--jarvis-surface-base:",
  "--jarvis-surface-raised:",
  "--jarvis-surface-inset:",
  "--jarvis-text-primary:",
  "--jarvis-text-secondary:",
  "--jarvis-border-subtle:",
  "--jarvis-accent-primary:"
]) {
  assert.ok(tokens.includes(prop), `tokens.css missing ${prop}`);
}
assert.match(tokens, /html\[data-text-scale\]\s*\{[^}]*font-size:\s*calc\(100%\s*\*\s*var\(--jarvis-text-scale,\s*1\)\)/);

// 2. Mock browser environment for theme.ts behavior tests
const store = new Map();
const events = [];
const headChildren = [];
const rootDataset = {};
const rootStyleMap = new Map();

function makeElement(tag) {
  const attrs = new Map();
  const listeners = new Map();
  const el = {
    tagName: tag.toUpperCase(),
    rel: "",
    href: "",
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.get(k) ?? null; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(evt) {
      for (const fn of listeners.get(evt.type) ?? []) fn(evt);
    },
    remove() {
      const idx = headChildren.indexOf(el);
      if (idx >= 0) headChildren.splice(idx, 1);
    }
  };
  return el;
}

globalThis.window = {
  localStorage: {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => { store.set(k, String(v)); }
  },
  dispatchEvent(evt) { events.push(evt.type); },
  addEventListener() {},
  removeEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} })
};
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.document = {
  documentElement: {
    dataset: rootDataset,
    style: {
      colorScheme: "",
      setProperty: (k, v) => rootStyleMap.set(k, String(v))
    }
  },
  head: {
    appendChild(el) { headChildren.push(el); return el; },
    querySelectorAll(selector) {
      if (selector === 'link[data-jarvis-external-theme="1"]') {
        return headChildren.filter((el) => el.getAttribute("data-jarvis-external-theme") === "1");
      }
      return [];
    }
  },
  createElement: makeElement
};

const theme = load("src/theme.ts");
assert.equal(theme.TEXT_SCALE_STORAGE_KEY, "jarvisos:text-scale:v1");
assert.deepEqual([...theme.TEXT_SCALE_OPTIONS], [100, 115, 125, 135, 150]);
assert.equal(theme.THEME_MODE_STORAGE_KEY, "jarvisos:theme-mode:v1");

// Default text scale = 100
theme.applyStoredVisualPreferences();
assert.equal(theme.readTextScalePreference(), 100);
assert.equal(rootDataset.textScale, "100");
assert.equal(rootStyleMap.get("--jarvis-text-scale"), "1");

// Invalid stored value falls back to 100
store.set(theme.TEXT_SCALE_STORAGE_KEY, "999");
assert.equal(theme.readTextScalePreference(), 100);

// Persist & apply 125% and 150%
theme.writeTextScalePreference(125);
theme.applyTextScalePreference(125);
assert.equal(theme.readTextScalePreference(), 125);
assert.equal(rootDataset.textScale, "125");
assert.equal(rootStyleMap.get("--jarvis-text-scale"), "1.25");

theme.writeTextScalePreference(150);
theme.applyStoredVisualPreferences();
assert.equal(rootDataset.textScale, "150");
assert.equal(rootStyleMap.get("--jarvis-text-scale"), "1.5");

// An explicit default theme mode never injects external stylesheet even when backend has one available
const availableDescriptor = {
  configured: true,
  available: true,
  id: "synthetic-test-theme",
  name: "Synthetic Test Theme",
  version: "1.0.0",
  stylesheets: ["/system/theme/assets/fake.css"],
  presence_module: "/system/theme/assets/presence.mjs",
  fallback_reason: null
};
theme.writeThemeModePreference("default");
assert.equal(theme.readThemeModePreference(), "default", "an explicit built-in choice is respected");
const defaultState = await theme.syncExternalTheme({ loadDescriptor: async () => availableDescriptor });
assert.equal(defaultState.active, false);
assert.equal(defaultState.presenceModuleUrl, null);
assert.equal(headChildren.length, 0, "default mode must not inject external stylesheet links");

// Opt-in custom mode injects link and sets presenceModuleUrl
theme.writeThemeModePreference("custom");
const customState = await theme.syncExternalTheme({ loadDescriptor: async () => availableDescriptor });
assert.equal(customState.active, true);
assert.equal(customState.mode, "custom");
assert.equal(customState.presenceModuleUrl, "/system/theme/assets/presence.mjs");
assert.equal(headChildren.length, 1);
assert.equal(headChildren[0].getAttribute("data-jarvis-external-theme"), "1");
assert.equal(headChildren[0].href, "/system/theme/assets/fake.css");
assert.equal(rootDataset.externalTheme, "synthetic-test-theme");

// Stylesheet load error falls back to default and removes injected links
headChildren[0].dispatchEvent({ type: "error" });
assert.equal(headChildren.length, 0, "failed stylesheet link must be removed");
assert.equal(theme.readThemeModePreference(), "default");
assert.equal(theme.getExternalThemeState().active, false);

// Reject unsafe remote URLs in descriptor
theme.writeThemeModePreference("custom");
const remoteState = await theme.syncExternalTheme({
  loadDescriptor: async () => ({
    ...availableDescriptor,
    stylesheets: ["https://evil.example/a.css"]
  })
});
assert.equal(remoteState.active, false);
assert.equal(remoteState.mode, "default");
assert.equal(headChildren.length, 0);

// Reject unavailable theme and fall back cleanly
theme.writeThemeModePreference("custom");
const unavailableState = await theme.syncExternalTheme({
  loadDescriptor: async () => ({
    configured: false,
    available: false,
    id: null,
    name: null,
    version: null,
    stylesheets: [],
    presence_module: null,
    fallback_reason: "not_configured"
  })
});
assert.equal(unavailableState.active, false);
assert.equal(unavailableState.mode, "default");
assert.equal(headChildren.length, 0);

// 3. PresenceSlot state mapping & fallback rendering
const PresenceSlotMod = load("src/components/shell/PresenceSlot.tsx", {
  "../../theme": theme
});
assert.equal(PresenceSlotMod.derivePresenceState({}), "idle");
assert.equal(PresenceSlotMod.derivePresenceState({ pending: true }), "thinking");
assert.equal(PresenceSlotMod.derivePresenceState({ answering: true }), "answering");
assert.equal(PresenceSlotMod.derivePresenceState({ speaking: true }), "answering");
assert.equal(PresenceSlotMod.derivePresenceState({ error: "boom" }), "error");
assert.equal(PresenceSlotMod.derivePresenceState({ failed: true }), "error");
assert.equal(PresenceSlotMod.derivePresenceState({ pending: true, error: "old" }), "thinking");
assert.equal(PresenceSlotMod.derivePresenceState({ answering: true, asleep: true }), "idle");

const fallbackMarkup = renderToStaticMarkup(
  React.createElement(PresenceSlotMod.default, {
    fallbackSrc: "/mascots/bubu/bubu-listening.webp",
    state: "idle"
  })
);
assert.equal(
  fallbackMarkup,
  '<img src="/mascots/bubu/bubu-listening.webp" alt="" width="512" height="512" draggable="false"/>',
  "default PresenceSlot markup must keep exact Bubu img fallback"
);
const slotSource = read("src/components/shell/PresenceSlot.tsx");
assert.match(slotSource, /class PresenceErrorBoundary extends Component/);
assert.match(slotSource, /mod\.mountPresence\(/);
assert.match(slotSource, /failExternalThemeToDefault\("presence_module_failed"\)/);

// 4. Wiring checks in main.tsx, BubuLauncher.tsx, Settings.tsx, and api/client.ts
const mainSource = read("src/main.tsx");
assert.match(mainSource, /applyStoredVisualPreferences\(\)/);
assert.match(mainSource, /syncExternalTheme\(\)/);

const launcherSource = read("src/components/shell/BubuLauncher.tsx");
assert.match(launcherSource, /<PresenceSlot fallbackSrc=\{fallbackSrc\} state=\{presenceState\} \/>/);
const deriveCallMatch = launcherSource.match(/derivePresenceState\(\{[\s\S]*?\}\)/);
assert.ok(deriveCallMatch, "BubuLauncher.tsx must call derivePresenceState({...})");
assert.doesNotMatch(deriveCallMatch[0], /\bbubbleOpen\b/, "BubuLauncher.tsx must not pass bubbleOpen to derivePresenceState");
assert.doesNotMatch(deriveCallMatch[0], /\bspeaking:\s*listening\b/, "BubuLauncher.tsx must not pass speaking: listening to derivePresenceState");

// Malformed descriptor responses (null, array, missing fields) must fall back safely without throwing.
theme.writeThemeModePreference("custom");
const malformedNull = await theme.syncExternalTheme({
  loadDescriptor: async () => null
});
assert.equal(malformedNull.active, false);
assert.equal(malformedNull.mode, "default");
assert.equal(malformedNull.error, "theme_descriptor_invalid");
assert.equal(theme.readThemeModePreference(), "default");

theme.writeThemeModePreference("custom");
const malformedObj = await theme.syncExternalTheme({
  loadDescriptor: async () => ({ configured: true, available: true })
});
assert.equal(malformedObj.active, false);
assert.equal(malformedObj.mode, "default");
assert.equal(malformedObj.error, "theme_descriptor_invalid");

const settingsSource = read("src/pages/Settings.tsx");
assert.match(settingsSource, /<legend>Dimensione testo<\/legend>/);
assert.match(settingsSource, /TEXT_SCALE_OPTIONS\.map/);
assert.match(settingsSource, /<legend>Tema locale<\/legend>/);
assert.match(settingsSource, /Predefinito/);
assert.doesNotMatch(settingsSource, /saveAISetting\([^\n]*(textScale|themeMode|localTheme)/i);

const clientSource = read("src/api/client.ts");
assert.match(clientSource, /getJson<ExternalThemeDescriptor>\("\/system\/theme"\)/);
assert.match(clientSource, /resolveThemeAssetUrl/);

console.log("408 public theme loader acceptance: PASS");
