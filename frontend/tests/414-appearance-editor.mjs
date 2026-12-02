// Spec 414 PUBLIC-APPEARANCE-EDITOR-1: user appearance tokens, contrast math, asset URL guard, and Settings wiring.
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

// Mock browser environment
const store = new Map();
const rootDataset = {};
const rootStyleMap = new Map();

globalThis.window = {
  localStorage: {
    getItem: (k) => store.get(k) ?? null,
    setItem: (k, v) => { store.set(k, String(v)); }
  },
  dispatchEvent() {},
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
      setProperty: (k, v) => rootStyleMap.set(k, String(v)),
      removeProperty: (k) => rootStyleMap.delete(k)
    }
  },
  head: {
    appendChild() {},
    querySelectorAll: () => []
  }
};

const theme = load("src/theme.ts");
const clientMock = { API_BASE_URL: "" };
const appearanceApi = load("src/api/appearance.ts", {
  "./client": clientMock,
  "../theme": theme
});

// 1. Asset id & URL validation
const validPngId = "a".repeat(32) + ".png";
const validJpgId = "b".repeat(32) + ".jpg";
const validWebpId = "c".repeat(32) + ".webp";
assert.equal(appearanceApi.isValidAppearanceAssetId(validPngId), true);
assert.equal(appearanceApi.isValidAppearanceAssetId(validJpgId), true);
assert.equal(appearanceApi.isValidAppearanceAssetId(validWebpId), true);
assert.equal(appearanceApi.resolveAppearanceAssetUrl(validPngId), `/system/appearance/assets/${validPngId}`);

for (const badId of [
  "../secret.png",
  "https://evil.example/x.png",
  "a".repeat(32) + ".svg",
  "a".repeat(32) + ".css",
  "A".repeat(32) + ".png",
  "short.png"
]) {
  assert.equal(appearanceApi.isValidAppearanceAssetId(badId), false);
  assert.throws(() => appearanceApi.resolveAppearanceAssetUrl(badId));
}

// 2. Contrast math
const lowContrast = theme.evaluateAppearanceContrast({
  background_hex: "#777777",
  surface_hex: "#808080",
  text_hex: "#8E8E8E"
});
assert.equal(lowContrast.belowWcagAa, true);
assert.equal(lowContrast.warnings.length, 2);
assert.ok(lowContrast.textOnBackgroundRatio < 4.5);
assert.ok(lowContrast.textOnSurfaceRatio < 4.5);

const goodContrast = theme.evaluateAppearanceContrast({
  background_hex: "#FFFFFF",
  surface_hex: "#F5F7F5",
  text_hex: "#132318"
});
assert.equal(goodContrast.belowWcagAa, false);
assert.deepEqual(goodContrast.warnings, []);
assert.ok(goodContrast.textOnBackgroundRatio >= 4.5);

// 3. Safe application and clearing of user appearance profile tokens
theme.applyUserAppearanceProfile({
  id: "profile-1",
  settings: {
    background_hex: "#101820",
    surface_hex: "#182430",
    text_hex: "#F5F7FA",
    accent_hex: "#4EA8DE",
    text_scale: 150,
    sidebar_width_px: 240,
    sidecar_width_px: 420,
    panel_density: "spacious"
  },
  textures: {
    shell_background: validPngId,
    panel_surface: validJpgId,
    header_banner: "https://evil.example/banner.png"
  }
});

assert.equal(rootDataset.appearanceProfile, "profile-1");
assert.equal(rootDataset.panelDensity, "spacious");
assert.equal(rootStyleMap.get("--bg"), "#101820");
assert.equal(rootStyleMap.get("--surface"), "#182430");
assert.equal(rootStyleMap.get("--text"), "#F5F7FA");
assert.equal(rootStyleMap.get("--accent"), "#4EA8DE");
assert.equal(rootStyleMap.get("--sidebar-width"), "240px");
assert.equal(rootStyleMap.get("--sidecar-width"), "420px");
assert.equal(rootStyleMap.get("--jarvis-text-scale"), "1.5");
assert.equal(rootStyleMap.get("--jarvis-texture-shell-background"), `url("/system/appearance/assets/${validPngId}")`);
assert.equal(rootStyleMap.get("--jarvis-texture-panel-surface"), `url("/system/appearance/assets/${validJpgId}")`);
assert.equal(rootStyleMap.has("--jarvis-texture-header-banner"), false, "unsafe texture URL must be ignored");

for (const key of rootStyleMap.keys()) {
  assert.ok(!key.startsWith("--color-status-"), `status token must remain untouched: ${key}`);
  assert.ok(!key.startsWith("--palette-"), `palette token must remain untouched: ${key}`);
}

theme.clearUserAppearanceProfile();
assert.equal(rootDataset.appearanceProfile, undefined);
assert.equal(rootDataset.panelDensity, undefined);
for (const clearedVar of [
  "--bg",
  "--surface",
  "--text",
  "--accent",
  "--sidebar-width",
  "--sidecar-width",
  "--jarvis-texture-shell-background",
  "--jarvis-texture-panel-surface",
  "--jarvis-texture-header-banner"
]) {
  assert.equal(rootStyleMap.has(clearedVar), false, `${clearedVar} must be cleared on reset`);
}

// 4. Sync active profile helper
await theme.syncActiveAppearanceProfile({
  loadProfiles: async () => ({
    active_profile: {
      id: "profile-sync",
      settings: {
        background_hex: "#EEF6F0",
        surface_hex: "#FFFFFF",
        text_hex: "#132318",
        accent_hex: "#357D4D",
        text_scale: 125,
        sidebar_width_px: 200,
        sidecar_width_px: 340,
        panel_density: "compact"
      },
      textures: {
        shell_background: null,
        panel_surface: null,
        header_banner: validWebpId
      }
    }
  })
});
assert.equal(rootDataset.appearanceProfile, "profile-sync");
assert.equal(rootStyleMap.get("--jarvis-text-scale"), "1.25");
assert.equal(rootStyleMap.get("--jarvis-texture-header-banner"), `url("/system/appearance/assets/${validWebpId}")`);

await theme.syncActiveAppearanceProfile({
  loadProfiles: async () => ({ active_profile: null })
});
assert.equal(rootDataset.appearanceProfile, undefined);

// 5. Render AppearanceEditor SSR markup and verify Settings/main/CSS wiring
const InlineNoticeMod = load("src/components/ui/InlineNotice.tsx");
const numericStepMod = load("src/components/ui/numericStep.ts");
const NumericInputMod = load("src/components/ui/NumericInput.tsx", {
  "./numericStep": numericStepMod
});
const AppearanceEditorMod = load("src/components/settings/AppearanceEditor.tsx", {
  "../../api/appearance": appearanceApi,
  "../../theme": theme,
  "../ui/InlineNotice": InlineNoticeMod,
  "../ui/NumericInput": NumericInputMod
});
const editorMarkup = renderToStaticMarkup(React.createElement(AppearanceEditorMod.default));
for (const expectedText of [
  "Editor aspetto",
  "Ripristina aspetto predefinito",
  "Profilo salvato",
  "Nome profilo",
  "Colori principali",
  "Dimensione testo profilo",
  "Dimensioni pannelli e densità",
  "Texture locali (PNG, JPEG, WebP · max 5 MiB)",
  "Verifica contrasto WCAG AA (4.5:1)",
  "Anteprima dal vivo"
]) {
  assert.ok(editorMarkup.includes(expectedText), `AppearanceEditor markup missing: ${expectedText}`);
}

const settingsSource = read("src/pages/Settings.tsx");
assert.match(settingsSource, /<AppearanceEditor \/>/);
assert.match(settingsSource, /data-appearance-editor/);

const finalSettingsCss = read("src/styles/final-settings.css");
assert.match(finalSettingsCss, /\.final-settings--appearance \.settings-grid > \.settings-card\[data-appearance-editor\]/);

const mainSource = read("src/main.tsx");
assert.match(mainSource, /syncActiveAppearanceProfile\(\)/);

console.log("414 appearance editor acceptance: PASS");
