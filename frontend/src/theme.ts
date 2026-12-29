export type AppearancePreference = "system" | "light" | "dark";
export type ResolvedAppearance = "light" | "dark";
// Spec 213: a curated accent set designed per appearance replaces the free custom HEX picker.
export type AccentPreset = "microalgae" | "leaf-chlorophyll" | "lagoon" | "glacier" | "iris" | "ember";

export type AccentPreference = Readonly<{
  preset: AccentPreset;
}>;

export const APPEARANCE_STORAGE_KEY = "jarvisos:appearance:v1";
export const APPEARANCE_OPTIONS: readonly AppearancePreference[] = ["system", "light", "dark"];
export const ACCENT_STORAGE_KEY = "jarvisos:accent:v1";
export const TEXT_SCALE_STORAGE_KEY = "jarvisos:text-scale:v1";
export type TextScaleOption = 100 | 115 | 125 | 135 | 150;
export const TEXT_SCALE_OPTIONS: readonly TextScaleOption[] = [100, 115, 125, 135, 150];
export const DEFAULT_TEXT_SCALE: TextScaleOption = 100;
export const THEME_MODE_STORAGE_KEY = "jarvisos:theme-mode:v1";
export type ThemeModePreference = "default" | "custom";
export const THEME_MODE_OPTIONS: readonly ThemeModePreference[] = ["default", "custom"];
// The external theme, when there is one, is what people see unless they chose the built-in one.
export const DEFAULT_THEME_MODE: ThemeModePreference = "custom";
export const EXTERNAL_THEME_LINK_ATTR = "data-jarvis-external-theme";
export const VISUAL_PREFERENCE_EVENT = "jarvisos:visual-preference-change";

export type ExternalThemeDescriptor = {
  configured: boolean;
  available: boolean;
  id: string | null;
  name: string | null;
  version: string | null;
  stylesheets: string[];
  presence_module: string | null;
  fallback_reason: string | null;
};

export type ExternalThemeState = Readonly<{
  mode: ThemeModePreference;
  descriptor: ExternalThemeDescriptor | null;
  active: boolean;
  presenceModuleUrl: string | null;
  loading: boolean;
  error: string | null;
}>;
export const DEFAULT_ACCENT_PRESET: AccentPreset = "microalgae";
// Lumen Dark keeps the approved chlorophyll seed; Lumen Light uses a cooler pine/fern green of the same family.
export const DEFAULT_ACCENT_HEX = "#8DB943";
export const DEFAULT_LIGHT_ACCENT_HEX = "#357D4D";
// Light seeds sit near OKLCH L 0.53 / C 0.10 (white text >= 4.5:1); dark seeds near L 0.77 / C 0.09-0.12.
export const ACCENT_PRESETS: Readonly<Record<AccentPreset, Readonly<Record<ResolvedAppearance, string>>>> = {
  microalgae: { light: DEFAULT_LIGHT_ACCENT_HEX, dark: DEFAULT_ACCENT_HEX },
  "leaf-chlorophyll": { light: "#4B763B", dark: "#8EC374" },
  lagoon: { light: "#1E7C72", dark: "#69C4B6" },
  glacier: { light: "#3770A3", dark: "#81BCE5" },
  iris: { light: "#7159A0", dark: "#BAA9E4" },
  ember: { light: "#AF5A21", dark: "#EAA76B" }
};
export const ACCENT_OPTIONS: readonly AccentPreset[] = [
  "microalgae",
  "leaf-chlorophyll",
  "lagoon",
  "glacier",
  "iris",
  "ember"
];

const ACCENT_FOREGROUND_LIGHT = "#FFFFFF";
const ACCENT_FOREGROUND_DARK = "#000000";
// Spec 198 Lumen: accent text must stay readable on the deepest light tint (panel top) and the raised dark surface.
const ACCENT_TEXT_LIGHT_SURFACE = "#D7F0DC";
const ACCENT_TEXT_DARK_SURFACE = "#142318";
const MIN_TEXT_CONTRAST = 4.5;

function isAppearancePreference(value: unknown): value is AppearancePreference {
  return value === "system" || value === "light" || value === "dark";
}

function isAccentPreset(value: unknown): value is AccentPreset {
  return ACCENT_OPTIONS.includes(value as AccentPreset);
}

export function normalizeAccentHex(value: string): string | null {
  const normalized = value.trim().toUpperCase();
  return /^#[0-9A-F]{6}$/.test(normalized) ? normalized : null;
}

function srgbChannelToLinear(channel: number): number {
  const normalized = channel / 255;
  return normalized <= 0.04045
    ? normalized / 12.92
    : ((normalized + 0.055) / 1.055) ** 2.4;
}

function relativeLuminance(hex: string): number {
  const normalized = normalizeAccentHex(hex) ?? DEFAULT_ACCENT_HEX;
  const red = srgbChannelToLinear(Number.parseInt(normalized.slice(1, 3), 16));
  const green = srgbChannelToLinear(Number.parseInt(normalized.slice(3, 5), 16));
  const blue = srgbChannelToLinear(Number.parseInt(normalized.slice(5, 7), 16));
  return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue);
}

export function contrastRatio(firstHex: string, secondHex: string): number {
  const first = relativeLuminance(firstHex);
  const second = relativeLuminance(secondHex);
  const lighter = Math.max(first, second);
  const darker = Math.min(first, second);
  return (lighter + 0.05) / (darker + 0.05);
}

const DEFAULT_LIGHT_BG_HEX = "#E8F1E9";
const DEFAULT_LIGHT_SURFACE_HEX = "#F7FCF8";
const DEFAULT_LIGHT_TEXT_HEX = "#132318";

export type UserAppearanceContrastSummary = Readonly<{
  threshold: number;
  textOnBackgroundRatio: number | null;
  textOnSurfaceRatio: number | null;
  belowWcagAa: boolean;
  warnings: string[];
}>;

export function evaluateAppearanceContrast(settings: {
  background_hex?: string | null;
  surface_hex?: string | null;
  text_hex?: string | null;
}): UserAppearanceContrastSummary {
  const textHex = settings.text_hex ? normalizeAccentHex(settings.text_hex) : null;
  const bgHex = settings.background_hex ? normalizeAccentHex(settings.background_hex) : null;
  const surfaceHex = settings.surface_hex ? normalizeAccentHex(settings.surface_hex) : null;
  const warnings: string[] = [];

  let textOnBackgroundRatio: number | null = null;
  if (textHex || bgHex) {
    const ratio = contrastRatio(textHex ?? DEFAULT_LIGHT_TEXT_HEX, bgHex ?? DEFAULT_LIGHT_BG_HEX);
    textOnBackgroundRatio = Math.round(ratio * 100) / 100;
    if (ratio < MIN_TEXT_CONTRAST) {
      warnings.push(`Contrasto testo/sfondo ${textOnBackgroundRatio.toFixed(2)}:1 inferiore al minimo WCAG AA (4.5:1).`);
    }
  }

  let textOnSurfaceRatio: number | null = null;
  if (textHex || surfaceHex) {
    const ratio = contrastRatio(textHex ?? DEFAULT_LIGHT_TEXT_HEX, surfaceHex ?? DEFAULT_LIGHT_SURFACE_HEX);
    textOnSurfaceRatio = Math.round(ratio * 100) / 100;
    if (ratio < MIN_TEXT_CONTRAST) {
      warnings.push(`Contrasto testo/superficie ${textOnSurfaceRatio.toFixed(2)}:1 inferiore al minimo WCAG AA (4.5:1).`);
    }
  }

  return {
    threshold: MIN_TEXT_CONTRAST,
    textOnBackgroundRatio,
    textOnSurfaceRatio,
    belowWcagAa: warnings.length > 0,
    warnings
  };
}

function mixHex(fromHex: string, toHex: string, amount: number): string {
  const channel = (hex: string, offset: number) => Number.parseInt(hex.slice(offset, offset + 2), 16);
  const mixed = [1, 3, 5].map((offset) => Math.round(channel(fromHex, offset) + ((channel(toHex, offset) - channel(fromHex, offset)) * amount)));
  return `#${mixed.map((value) => value.toString(16).padStart(2, "0")).join("").toUpperCase()}`;
}

export function accentForegroundHex(seedHex: string): string {
  const normalized = normalizeAccentHex(seedHex) ?? DEFAULT_ACCENT_HEX;
  const lightContrast = contrastRatio(normalized, ACCENT_FOREGROUND_LIGHT);
  const darkContrast = contrastRatio(normalized, ACCENT_FOREGROUND_DARK);
  return lightContrast >= darkContrast ? ACCENT_FOREGROUND_LIGHT : ACCENT_FOREGROUND_DARK;
}

export function accentTextForegroundHex(seedHex: string, appearance: ResolvedAppearance): string {
  const normalized = normalizeAccentHex(seedHex) ?? DEFAULT_ACCENT_HEX;
  const surface = appearance === "dark" ? ACCENT_TEXT_DARK_SURFACE : ACCENT_TEXT_LIGHT_SURFACE;
  if (contrastRatio(normalized, surface) >= MIN_TEXT_CONTRAST) return normalized;
  const lightContrast = contrastRatio(surface, ACCENT_FOREGROUND_LIGHT);
  const darkContrast = contrastRatio(surface, ACCENT_FOREGROUND_DARK);
  const target = lightContrast >= darkContrast ? ACCENT_FOREGROUND_LIGHT : ACCENT_FOREGROUND_DARK;
  // Keep the accent's hue: shade the seed toward the readable extreme only as far as AA text contrast requires.
  for (let step = 1; step < 20; step += 1) {
    const shaded = mixHex(normalized, target, step / 20);
    if (contrastRatio(shaded, surface) >= MIN_TEXT_CONTRAST) return shaded;
  }
  return target;
}

function safeStorage(): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

function notifyVisualPreferenceChange(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new Event(VISUAL_PREFERENCE_EVENT));
}

function safeColorSchemeQuery(): MediaQueryList | null {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return null;
  try {
    return window.matchMedia("(prefers-color-scheme: dark)");
  } catch {
    return null;
  }
}

export function readAppearancePreference(): AppearancePreference {
  const storage = safeStorage();
  if (!storage) return "system";
  try {
    const value = storage.getItem(APPEARANCE_STORAGE_KEY);
    return isAppearancePreference(value) ? value : "system";
  } catch {
    return "system";
  }
}

export function writeAppearancePreference(preference: AppearancePreference): void {
  const storage = safeStorage();
  if (storage) {
    try {
      storage.setItem(APPEARANCE_STORAGE_KEY, preference);
    } catch {
      // Appearance persistence is best-effort and carries no application authority.
    }
  }
  notifyVisualPreferenceChange();
}

function srgbToOklab(hex: string): readonly [number, number, number] {
  const normalized = normalizeAccentHex(hex) ?? DEFAULT_ACCENT_HEX;
  const [red, green, blue] = [1, 3, 5].map((offset) => srgbChannelToLinear(Number.parseInt(normalized.slice(offset, offset + 2), 16)));
  const l = Math.cbrt((0.4122214708 * red) + (0.5363325363 * green) + (0.0514459929 * blue));
  const m = Math.cbrt((0.2119034982 * red) + (0.6806995451 * green) + (0.1073969566 * blue));
  const s = Math.cbrt((0.0883024619 * red) + (0.2817188376 * green) + (0.6299787005 * blue));
  return [
    (0.2104542553 * l) + (0.793617785 * m) - (0.0040720468 * s),
    (1.9779984951 * l) - (2.428592205 * m) + (0.4505937099 * s),
    (0.0259040371 * l) + (0.7827717662 * m) - (0.808675766 * s)
  ];
}

// A stored pre-213 custom HEX migrates to the perceptually nearest curated preset (OKLab, either appearance).
export function nearestAccentPreset(hex: string): AccentPreset {
  const normalized = normalizeAccentHex(hex);
  if (!normalized) return DEFAULT_ACCENT_PRESET;
  const target = srgbToOklab(normalized);
  let best: AccentPreset = DEFAULT_ACCENT_PRESET;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (const preset of ACCENT_OPTIONS) {
    for (const seed of Object.values(ACCENT_PRESETS[preset])) {
      const candidate = srgbToOklab(seed);
      const distance = Math.hypot(target[0] - candidate[0], target[1] - candidate[1], target[2] - candidate[2]);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = preset;
      }
    }
  }
  return best;
}

export function safeAccentPreference(value: unknown): AccentPreference {
  if (!value || typeof value !== "object") return { preset: DEFAULT_ACCENT_PRESET };
  const { preset, customHex } = value as { preset?: unknown; customHex?: unknown };
  if (isAccentPreset(preset)) return { preset };
  if (preset === "custom" && typeof customHex === "string") return { preset: nearestAccentPreset(customHex) };
  return { preset: DEFAULT_ACCENT_PRESET };
}

export function readAccentPreference(): AccentPreference {
  const storage = safeStorage();
  if (!storage) return { preset: DEFAULT_ACCENT_PRESET };
  try {
    const raw = storage.getItem(ACCENT_STORAGE_KEY);
    return raw ? safeAccentPreference(JSON.parse(raw)) : { preset: DEFAULT_ACCENT_PRESET };
  } catch {
    return { preset: DEFAULT_ACCENT_PRESET };
  }
}

export function writeAccentPreference(preference: AccentPreference): AccentPreference {
  const safePreference = safeAccentPreference(preference);
  const storage = safeStorage();
  if (storage) {
    try {
      storage.setItem(ACCENT_STORAGE_KEY, JSON.stringify(safePreference));
    } catch {
      // Accent persistence is visual-only best effort.
    }
  }
  notifyVisualPreferenceChange();
  return safePreference;
}

export function accentHex(preference: AccentPreference, appearance: ResolvedAppearance): string {
  return ACCENT_PRESETS[safeAccentPreference(preference).preset][appearance];
}

function applyAccentSeed(root: HTMLElement, preference: AccentPreference, appearance: ResolvedAppearance): void {
  const seed = accentHex(preference, appearance);
  root.dataset.accent = preference.preset;
  root.style.setProperty("--accent-seed", seed);
  root.style.setProperty("--color-accent-on", accentForegroundHex(seed));
  root.style.setProperty("--color-accent-foreground", accentTextForegroundHex(seed, appearance));
}

export function applyAccentPreference(preference: AccentPreference): AccentPreference {
  const safePreference = safeAccentPreference(preference);
  if (typeof document === "undefined") return safePreference;
  const root = document.documentElement;
  applyAccentSeed(root, safePreference, root.dataset.theme === "dark" ? "dark" : "light");
  return safePreference;
}

export function applyStoredAccent(): AccentPreference {
  const preference = readAccentPreference();
  applyAccentPreference(preference);
  return preference;
}

export function resolveAppearance(preference: AppearancePreference): ResolvedAppearance {
  if (preference === "light" || preference === "dark") return preference;
  return safeColorSchemeQuery()?.matches ? "dark" : "light";
}

export function applyResolvedAppearance(resolved: ResolvedAppearance): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.dataset.theme = resolved;
  root.style.colorScheme = resolved;
  // Each curated accent has its own seed per appearance.
  applyAccentSeed(root, safeAccentPreference({ preset: root.dataset.accent ?? readAccentPreference().preset }), resolved);
}

export function applyAppearancePreference(preference: AppearancePreference): ResolvedAppearance {
  const resolved = resolveAppearance(preference);
  applyResolvedAppearance(resolved);
  return resolved;
}

export function applyStoredAppearance(): AppearancePreference {
  const preference = readAppearancePreference();
  applyAppearancePreference(preference);
  return preference;
}

export function applyStoredVisualPreferences(): void {
  applyStoredAppearance();
  applyStoredAccent();
  applyStoredTextScale();
}

function isTextScaleOption(value: unknown): value is TextScaleOption {
  return typeof value === "number" && (TEXT_SCALE_OPTIONS as readonly number[]).includes(value);
}

export function readTextScalePreference(): TextScaleOption {
  const storage = safeStorage();
  if (!storage) return DEFAULT_TEXT_SCALE;
  try {
    const raw = storage.getItem(TEXT_SCALE_STORAGE_KEY);
    if (!raw) return DEFAULT_TEXT_SCALE;
    const parsed = Number(raw);
    return isTextScaleOption(parsed) ? parsed : DEFAULT_TEXT_SCALE;
  } catch {
    return DEFAULT_TEXT_SCALE;
  }
}

export function writeTextScalePreference(scale: TextScaleOption): TextScaleOption {
  const safeScale = isTextScaleOption(scale) ? scale : DEFAULT_TEXT_SCALE;
  const storage = safeStorage();
  if (storage) {
    try {
      storage.setItem(TEXT_SCALE_STORAGE_KEY, String(safeScale));
    } catch {
      // Text-scale persistence is visual-only best effort.
    }
  }
  notifyVisualPreferenceChange();
  return safeScale;
}

export function applyTextScalePreference(scale: TextScaleOption): TextScaleOption {
  const safeScale = isTextScaleOption(scale) ? scale : DEFAULT_TEXT_SCALE;
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.textScale = String(safeScale);
    root.style.setProperty("--jarvis-text-scale", String(safeScale / 100));
  }
  return safeScale;
}

export function applyStoredTextScale(): TextScaleOption {
  const scale = readTextScalePreference();
  applyTextScalePreference(scale);
  return scale;
}

function isThemeModePreference(value: unknown): value is ThemeModePreference {
  return value === "default" || value === "custom";
}

function hasStoredThemeMode(): boolean {
  try {
    return isThemeModePreference(safeStorage()?.getItem(THEME_MODE_STORAGE_KEY));
  } catch {
    return false;
  }
}

export function readThemeModePreference(): ThemeModePreference {
  const storage = safeStorage();
  if (!storage) return DEFAULT_THEME_MODE;
  try {
    const value = storage.getItem(THEME_MODE_STORAGE_KEY);
    return isThemeModePreference(value) ? value : DEFAULT_THEME_MODE;
  } catch {
    return DEFAULT_THEME_MODE;
  }
}

export function writeThemeModePreference(mode: ThemeModePreference): ThemeModePreference {
  const safeMode = isThemeModePreference(mode) ? mode : DEFAULT_THEME_MODE;
  const storage = safeStorage();
  if (storage) {
    try {
      storage.setItem(THEME_MODE_STORAGE_KEY, safeMode);
    } catch {
      // Theme mode persistence is visual-only best effort.
    }
  }
  notifyVisualPreferenceChange();
  return safeMode;
}

function isSafeThemeAssetPath(value: unknown): value is string {
  if (typeof value !== "string" || !value.startsWith("/system/theme/assets/")) return false;
  if (value.includes("..") || value.includes("\\") || value.includes("?") || value.includes("#")) return false;
  const rest = value.slice("/system/theme/assets/".length);
  return rest.length > 0 && !rest.includes(":");
}

const externalThemeListeners = new Set<() => void>();
let externalThemeGeneration = 0;
let externalThemeState: ExternalThemeState = {
  mode: readThemeModePreference(),
  descriptor: null,
  active: false,
  presenceModuleUrl: null,
  loading: false,
  error: null
};

function setExternalThemeState(next: ExternalThemeState): ExternalThemeState {
  externalThemeState = next;
  for (const listener of [...externalThemeListeners]) {
    listener();
  }
  return externalThemeState;
}

export function getExternalThemeState(): ExternalThemeState {
  return externalThemeState;
}

export function subscribeExternalTheme(listener: () => void): () => void {
  externalThemeListeners.add(listener);
  return () => {
    externalThemeListeners.delete(listener);
  };
}

export function removeExternalThemeLinks(): void {
  if (typeof document === "undefined") return;
  const links = document.head?.querySelectorAll?.(`link[${EXTERNAL_THEME_LINK_ATTR}="1"]`) ?? [];
  for (const link of links) {
    link.remove();
  }
  delete document.documentElement.dataset.externalTheme;
}

function fallbackToDefaultTheme(
  descriptor: ExternalThemeDescriptor | null,
  error: string | null
): ExternalThemeState {
  removeExternalThemeLinks();
  // Only a choice the person made is rewritten: with no choice, a theme that shows up later still applies.
  if (hasStoredThemeMode() && readThemeModePreference() !== "default") {
    writeThemeModePreference("default");
  }
  return setExternalThemeState({
    mode: "default",
    descriptor,
    active: false,
    presenceModuleUrl: null,
    loading: false,
    error
  });
}

export function failExternalThemeToDefault(reason: string): ExternalThemeState {
  externalThemeGeneration += 1;
  return fallbackToDefaultTheme(externalThemeState.descriptor, reason);
}

function applyExternalStylesheets(
  hrefs: string[],
  generation: number,
  descriptor: ExternalThemeDescriptor
): void {
  if (typeof document === "undefined" || !document.head) return;
  const existing = [...document.head.querySelectorAll(`link[${EXTERNAL_THEME_LINK_ATTR}="1"]`)] as HTMLLinkElement[];
  const existingHrefs = existing.map((link) => link.getAttribute("data-theme-href") ?? link.href);
  if (existingHrefs.length === hrefs.length && existingHrefs.every((href, idx) => href === hrefs[idx])) {
    return;
  }
  removeExternalThemeLinks();
  for (const href of hrefs) {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    link.setAttribute(EXTERNAL_THEME_LINK_ATTR, "1");
    link.setAttribute("data-theme-href", href);
    link.addEventListener("error", () => {
      if (generation !== externalThemeGeneration) return;
      fallbackToDefaultTheme(descriptor, "stylesheet_load_failed");
    });
    document.head.appendChild(link);
  }
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isExternalThemeDescriptor(value: unknown): value is ExternalThemeDescriptor {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.configured === "boolean" &&
    typeof record.available === "boolean" &&
    isNullableString(record.id) &&
    isNullableString(record.name) &&
    isNullableString(record.version) &&
    Array.isArray(record.stylesheets) &&
    record.stylesheets.every((item) => typeof item === "string") &&
    isNullableString(record.presence_module) &&
    isNullableString(record.fallback_reason)
  );
}

export async function syncExternalTheme(options?: {
  loadDescriptor?: () => Promise<ExternalThemeDescriptor>;
  resolveAssetUrl?: (assetPath: string) => string;
}): Promise<ExternalThemeState> {
  const generation = ++externalThemeGeneration;
  const mode = readThemeModePreference();
  if (mode === "default") {
    removeExternalThemeLinks();
    setExternalThemeState({
      ...externalThemeState,
      mode: "default",
      active: false,
      presenceModuleUrl: null,
      loading: true,
      error: null
    });
  } else {
    setExternalThemeState({
      ...externalThemeState,
      mode: "custom",
      loading: true,
      error: null
    });
  }

  let rawDescriptor: unknown;
  let resolveAsset = options?.resolveAssetUrl;
  try {
    if (options?.loadDescriptor) {
      rawDescriptor = await options.loadDescriptor();
      if (!resolveAsset) {
        resolveAsset = (assetPath: string) => assetPath;
      }
    } else {
      const client = await import("./api/client");
      rawDescriptor = await client.getExternalTheme();
      if (!resolveAsset) {
        resolveAsset = client.resolveThemeAssetUrl;
      }
    }
  } catch {
    if (generation !== externalThemeGeneration) return externalThemeState;
    return fallbackToDefaultTheme(null, mode === "custom" ? "theme_descriptor_unavailable" : null);
  }

  if (generation !== externalThemeGeneration) return externalThemeState;

  if (!isExternalThemeDescriptor(rawDescriptor)) {
    return fallbackToDefaultTheme(null, "theme_descriptor_invalid");
  }
  const descriptor = rawDescriptor;

  const validStylesheets = Array.isArray(descriptor.stylesheets) && descriptor.stylesheets.every(isSafeThemeAssetPath);
  const validPresence = descriptor.presence_module === null || isSafeThemeAssetPath(descriptor.presence_module);
  if (mode !== "custom") {
    removeExternalThemeLinks();
    return setExternalThemeState({
      mode: "default",
      descriptor,
      active: false,
      presenceModuleUrl: null,
      loading: false,
      error: null
    });
  }

  if (!descriptor.available || !validStylesheets || !validPresence) {
    return fallbackToDefaultTheme(descriptor, descriptor.fallback_reason ?? "theme_unavailable");
  }

  try {
    const resolvedStylesheets = descriptor.stylesheets.map((sheet) => resolveAsset!(sheet));
    const resolvedPresence = descriptor.presence_module ? resolveAsset!(descriptor.presence_module) : null;
    applyExternalStylesheets(resolvedStylesheets, generation, descriptor);
    if (typeof document !== "undefined") {
      document.documentElement.dataset.externalTheme = descriptor.id ?? "custom";
    }
    return setExternalThemeState({
      mode: "custom",
      descriptor,
      active: true,
      presenceModuleUrl: resolvedPresence,
      loading: false,
      error: null
    });
  } catch {
    return fallbackToDefaultTheme(descriptor, "theme_asset_url_invalid");
  }
}

export function subscribeToVisualPreferenceUpdates(listener: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  window.addEventListener(VISUAL_PREFERENCE_EVENT, listener);
  return () => window.removeEventListener(VISUAL_PREFERENCE_EVENT, listener);
}

export function subscribeToSystemAppearance(
  preference: AppearancePreference,
  onChange: (resolved: ResolvedAppearance) => void
): () => void {
  if (preference !== "system") return () => undefined;
  const query = safeColorSchemeQuery();
  if (!query) return () => undefined;

  const listener = (event: MediaQueryListEvent | MediaQueryList) => {
    onChange(event.matches ? "dark" : "light");
  };

  if (typeof query.addEventListener === "function") {
    query.addEventListener("change", listener);
    return () => query.removeEventListener("change", listener);
  }

  query.addListener(listener);
  return () => query.removeListener(listener);
}

export type UserAppearanceProfileVisual = Readonly<{
  id?: string;
  settings: Readonly<{
    background_hex: string | null;
    surface_hex: string | null;
    text_hex: string | null;
    accent_hex: string | null;
    text_scale: TextScaleOption;
    sidebar_width_px: number | null;
    sidecar_width_px: number | null;
    panel_density: "compact" | "comfortable" | "spacious";
  }>;
  textures: Readonly<{
    shell_background: string | null;
    panel_surface: string | null;
    header_banner: string | null;
  }>;
}>;

const SAFE_USER_ASSET_ID_RE = /^[0-9a-f]{32}\.(png|jpg|webp)$/;

const USER_PROFILE_CSS_VARS = [
  "--bg",
  "--surface",
  "--text",
  "--accent",
  "--sidebar-width",
  "--sidecar-width",
  "--color-bg-canvas",
  "--lumen-canvas-base",
  "--color-bg-surface",
  "--color-bg-surface-raised",
  "--lumen-panel-fill",
  "--color-text-primary",
  "--accent-seed",
  "--color-accent-primary",
  "--color-accent-on",
  "--color-accent-foreground",
  "--lumen-rail-width",
  "--shell-navigator-width",
  "--shell-sidecar-width",
  "--jarvis-texture-shell-background",
  "--jarvis-texture-panel-surface",
  "--jarvis-texture-header-banner"
] as const;

function removeRootProperties(root: HTMLElement, props: readonly string[]): void {
  const remove = (root.style as { removeProperty?: (name: string) => string }).removeProperty;
  for (const prop of props) {
    if (typeof remove === "function") {
      remove.call(root.style, prop);
    } else {
      root.style.setProperty(prop, "");
    }
  }
}

function clampInt(value: number | null, min: number, max: number): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.min(max, Math.max(min, Math.round(value)));
}

function safeTextureCssValue(assetId: string | null, resolveAssetUrl: (id: string) => string): string | null {
  if (!assetId || !SAFE_USER_ASSET_ID_RE.test(assetId)) return null;
  const resolved = resolveAssetUrl(assetId);
  if (!resolved || /["'()\s<>]/.test(resolved)) return null;
  return `url("${resolved}")`;
}

export function clearUserAppearanceProfile(): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  delete root.dataset.appearanceProfile;
  delete root.dataset.panelDensity;
  removeRootProperties(root, USER_PROFILE_CSS_VARS);
  applyStoredVisualPreferences();
}

export function applyUserAppearanceProfile(
  profile: UserAppearanceProfileVisual | null,
  options?: { resolveAssetUrl?: (assetId: string) => string }
): void {
  if (typeof document === "undefined") return;
  if (!profile) {
    clearUserAppearanceProfile();
    return;
  }

  const root = document.documentElement;
  removeRootProperties(root, USER_PROFILE_CSS_VARS);

  root.dataset.appearanceProfile = profile.id ?? "custom";
  root.dataset.panelDensity = profile.settings.panel_density;

  const bgHex = profile.settings.background_hex ? normalizeAccentHex(profile.settings.background_hex) : null;
  if (bgHex) {
    root.style.setProperty("--bg", bgHex);
    root.style.setProperty("--color-bg-canvas", bgHex);
    root.style.setProperty("--lumen-canvas-base", bgHex);
  }

  const surfaceHex = profile.settings.surface_hex ? normalizeAccentHex(profile.settings.surface_hex) : null;
  if (surfaceHex) {
    root.style.setProperty("--surface", surfaceHex);
    root.style.setProperty("--color-bg-surface", surfaceHex);
    root.style.setProperty("--color-bg-surface-raised", surfaceHex);
    root.style.setProperty("--lumen-panel-fill", surfaceHex);
  }

  const textHex = profile.settings.text_hex ? normalizeAccentHex(profile.settings.text_hex) : null;
  if (textHex) {
    root.style.setProperty("--text", textHex);
    root.style.setProperty("--color-text-primary", textHex);
  }

  const accentHexValue = profile.settings.accent_hex ? normalizeAccentHex(profile.settings.accent_hex) : null;
  if (accentHexValue) {
    const resolvedAppearance: ResolvedAppearance = root.dataset.theme === "dark" ? "dark" : "light";
    root.style.setProperty("--accent", accentHexValue);
    root.style.setProperty("--accent-seed", accentHexValue);
    root.style.setProperty("--color-accent-primary", accentHexValue);
    root.style.setProperty("--color-accent-on", accentForegroundHex(accentHexValue));
    root.style.setProperty("--color-accent-foreground", accentTextForegroundHex(accentHexValue, resolvedAppearance));
  }

  applyTextScalePreference(profile.settings.text_scale);

  const sidebarPx = clampInt(profile.settings.sidebar_width_px, 180, 360);
  if (sidebarPx !== null) {
    root.style.setProperty("--sidebar-width", `${sidebarPx}px`);
    root.style.setProperty("--lumen-rail-width", `${sidebarPx}px`);
    root.style.setProperty("--shell-navigator-width", `${sidebarPx}px`);
  }

  const sidecarPx = clampInt(profile.settings.sidecar_width_px, 300, 640);
  if (sidecarPx !== null) {
    root.style.setProperty("--sidecar-width", `${sidecarPx}px`);
    root.style.setProperty("--shell-sidecar-width", `${sidecarPx}px`);
  }

  const resolveUrl = options?.resolveAssetUrl ?? ((assetId: string) => `/system/appearance/assets/${assetId}`);
  const textureMap: ReadonlyArray<readonly [keyof UserAppearanceProfileVisual["textures"], string]> = [
    ["shell_background", "--jarvis-texture-shell-background"],
    ["panel_surface", "--jarvis-texture-panel-surface"],
    ["header_banner", "--jarvis-texture-header-banner"]
  ];
  for (const [key, cssVar] of textureMap) {
    const cssVal = safeTextureCssValue(profile.textures[key], resolveUrl);
    if (cssVal) {
      root.style.setProperty(cssVar, cssVal);
    }
  }
}

let appearanceSyncGeneration = 0;

export async function syncActiveAppearanceProfile(options?: {
  loadProfiles?: () => Promise<{ active_profile: UserAppearanceProfileVisual | null }>;
  resolveAssetUrl?: (assetId: string) => string;
}): Promise<UserAppearanceProfileVisual | null> {
  const generation = ++appearanceSyncGeneration;
  try {
    let payload: { active_profile: UserAppearanceProfileVisual | null };
    let resolveAssetUrl = options?.resolveAssetUrl;
    if (options?.loadProfiles) {
      payload = await options.loadProfiles();
    } else {
      const api = await import("./api/appearance");
      payload = await api.listAppearanceProfiles();
      if (!resolveAssetUrl) {
        resolveAssetUrl = api.resolveAppearanceAssetUrl;
      }
    }
    if (generation !== appearanceSyncGeneration) return null;
    if (payload.active_profile) {
      applyUserAppearanceProfile(payload.active_profile, { resolveAssetUrl });
      return payload.active_profile;
    }
    clearUserAppearanceProfile();
    return null;
  } catch {
    if (generation === appearanceSyncGeneration) {
      clearUserAppearanceProfile();
    }
    return null;
  }
}
