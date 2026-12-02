import { useCallback, useEffect, useMemo, useState } from "react";

import {
  PANEL_DENSITY_OPTIONS,
  TEXTURE_AREA_OPTIONS,
  activateAppearanceProfile,
  createAppearanceProfile,
  deleteAppearanceProfile,
  duplicateAppearanceProfile,
  isValidAppearanceAssetId,
  listAppearanceProfiles,
  renameAppearanceProfile,
  resolveAppearanceAssetUrl,
  restoreAppearanceProfileRevision,
  updateAppearanceProfile,
  uploadAppearanceAsset,
  type AppearanceProfile,
  type AppearanceProfileSettings,
  type AppearanceTextures,
  type PanelDensity,
  type TextureArea
} from "../../api/appearance";
import {
  TEXT_SCALE_OPTIONS,
  accentForegroundHex,
  applyUserAppearanceProfile,
  clearUserAppearanceProfile,
  evaluateAppearanceContrast,
  normalizeAccentHex,
  type TextScaleOption
} from "../../theme";
import InlineNotice from "../ui/InlineNotice";
import NumericInput from "../ui/NumericInput";

type ColorKey = "background_hex" | "surface_hex" | "text_hex" | "accent_hex";

const COLOR_FIELDS: ReadonlyArray<Readonly<{ key: ColorKey; label: string; pickerFallback: string }>> = [
  { key: "background_hex", label: "Sfondo", pickerFallback: "#E8F1E9" },
  { key: "surface_hex", label: "Superficie", pickerFallback: "#F7FCF8" },
  { key: "text_hex", label: "Testo", pickerFallback: "#132318" },
  { key: "accent_hex", label: "Accento", pickerFallback: "#357D4D" }
];

const EMPTY_SETTINGS: AppearanceProfileSettings = {
  background_hex: null,
  surface_hex: null,
  text_hex: null,
  accent_hex: null,
  text_scale: 100,
  sidebar_width_px: null,
  sidecar_width_px: null,
  panel_density: "comfortable"
};

const EMPTY_TEXTURES: AppearanceTextures = {
  shell_background: null,
  panel_surface: null,
  header_banner: null
};

function cloneSettings(settings: AppearanceProfileSettings): AppearanceProfileSettings {
  return { ...settings };
}

function cloneTextures(textures: AppearanceTextures): AppearanceTextures {
  return { ...textures };
}

function hexInputsFromSettings(settings: AppearanceProfileSettings): Record<ColorKey, string> {
  return {
    background_hex: settings.background_hex ?? "",
    surface_hex: settings.surface_hex ?? "",
    text_hex: settings.text_hex ?? "",
    accent_hex: settings.accent_hex ?? ""
  };
}

function formatRevisionTimestamp(raw: string): string {
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString("it-IT", { dateStyle: "short", timeStyle: "short" });
}

function clampOptionalInt(raw: string, min: number, max: number): { value: number | null; valid: boolean } {
  const trimmed = raw.trim();
  if (!trimmed) return { value: null, valid: true };
  const parsed = Number(trimmed);
  if (!Number.isInteger(parsed) || parsed < min || parsed > max) {
    return { value: null, valid: false };
  }
  return { value: parsed, valid: true };
}

function AppearanceEditor() {
  const [profiles, setProfiles] = useState<AppearanceProfile[]>([]);
  const [activeProfileId, setActiveProfileId] = useState<string | null>(null);
  const [selectedProfileId, setSelectedProfileId] = useState<string>("");
  const [nameDraft, setNameDraft] = useState<string>("");
  const [settingsDraft, setSettingsDraft] = useState<AppearanceProfileSettings>(() => cloneSettings(EMPTY_SETTINGS));
  const [hexInputs, setHexInputs] = useState<Record<ColorKey, string>>(() => hexInputsFromSettings(EMPTY_SETTINGS));
  const [sidebarWidthInput, setSidebarWidthInput] = useState<string>("");
  const [sidecarWidthInput, setSidecarWidthInput] = useState<string>("");
  const [texturesDraft, setTexturesDraft] = useState<AppearanceTextures>(() => cloneTextures(EMPTY_TEXTURES));
  const [activateOnCreate, setActivateOnCreate] = useState<boolean>(true);

  const [loading, setLoading] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [uploadingArea, setUploadingArea] = useState<TextureArea | null>(null);
  const [fallbackNotice, setFallbackNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const selectedProfile = useMemo(
    () => profiles.find((item) => item.id === selectedProfileId) ?? null,
    [profiles, selectedProfileId]
  );

  const loadDraftFromProfile = useCallback((profile: AppearanceProfile | null) => {
    if (!profile) {
      setSelectedProfileId("");
      setNameDraft("");
      setSettingsDraft(cloneSettings(EMPTY_SETTINGS));
      setHexInputs(hexInputsFromSettings(EMPTY_SETTINGS));
      setSidebarWidthInput("");
      setSidecarWidthInput("");
      setTexturesDraft(cloneTextures(EMPTY_TEXTURES));
      return;
    }
    setSelectedProfileId(profile.id);
    setNameDraft(profile.name);
    setSettingsDraft(cloneSettings(profile.settings));
    setHexInputs(hexInputsFromSettings(profile.settings));
    setSidebarWidthInput(profile.settings.sidebar_width_px != null ? String(profile.settings.sidebar_width_px) : "");
    setSidecarWidthInput(profile.settings.sidecar_width_px != null ? String(profile.settings.sidecar_width_px) : "");
    setTexturesDraft(cloneTextures(profile.textures));
  }, []);

  const refreshProfiles = useCallback(
    async (preferredSelectedId?: string | null) => {
      setLoading(true);
      try {
        const data = await listAppearanceProfiles();
        setProfiles(data.profiles);
        setActiveProfileId(data.active_profile_id);
        if (data.active_profile) {
          applyUserAppearanceProfile(data.active_profile, { resolveAssetUrl: resolveAppearanceAssetUrl });
        } else {
          clearUserAppearanceProfile();
        }
        if (data.fallback_used) {
          setFallbackNotice(
            data.fallback_reason === "active_profile_invalid_fallback_to_last_working"
              ? "Il profilo attivo precedente non era valido; è stato ripristinato l'ultimo profilo funzionante."
              : "Il profilo attivo non era disponibile; è stato ripristinato l'aspetto predefinito."
          );
        } else {
          setFallbackNotice(null);
        }

        const targetId =
          preferredSelectedId !== undefined
            ? preferredSelectedId
            : data.active_profile_id ?? data.profiles[0]?.id ?? "";
        const found = targetId ? data.profiles.find((p) => p.id === targetId) ?? null : null;
        loadDraftFromProfile(found);
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : "Impossibile caricare i profili aspetto.");
      } finally {
        setLoading(false);
      }
    },
    [loadDraftFromProfile]
  );

  useEffect(() => {
    void refreshProfiles();
  }, [refreshProfiles]);

  const hexErrors = useMemo(() => {
    const invalid: Partial<Record<ColorKey, boolean>> = {};
    for (const field of COLOR_FIELDS) {
      const raw = hexInputs[field.key].trim();
      if (raw !== "" && !normalizeAccentHex(raw)) {
        invalid[field.key] = true;
      }
    }
    return invalid;
  }, [hexInputs]);

  const sidebarValidation = useMemo(() => clampOptionalInt(sidebarWidthInput, 180, 360), [sidebarWidthInput]);
  const sidecarValidation = useMemo(() => clampOptionalInt(sidecarWidthInput, 300, 640), [sidecarWidthInput]);
  const hasDraftInputErrors =
    Object.values(hexErrors).some(Boolean) || !sidebarValidation.valid || !sidecarValidation.valid;

  const effectiveSettings = useMemo<AppearanceProfileSettings>(
    () => ({
      ...settingsDraft,
      sidebar_width_px: sidebarValidation.valid ? sidebarValidation.value : settingsDraft.sidebar_width_px,
      sidecar_width_px: sidecarValidation.valid ? sidecarValidation.value : settingsDraft.sidecar_width_px
    }),
    [settingsDraft, sidebarValidation, sidecarValidation]
  );

  const contrast = useMemo(() => evaluateAppearanceContrast(effectiveSettings), [effectiveSettings]);

  const updateColorInput = (key: ColorKey, rawValue: string) => {
    setHexInputs((prev) => ({ ...prev, [key]: rawValue }));
    const trimmed = rawValue.trim();
    if (!trimmed) {
      setSettingsDraft((prev) => ({ ...prev, [key]: null }));
      return;
    }
    const normalized = normalizeAccentHex(trimmed);
    if (normalized) {
      setSettingsDraft((prev) => ({ ...prev, [key]: normalized }));
    }
  };

  const handleSelectProfile = (nextId: string) => {
    setError(null);
    setMessage(null);
    if (!nextId) {
      loadDraftFromProfile(null);
      return;
    }
    const found = profiles.find((item) => item.id === nextId) ?? null;
    loadDraftFromProfile(found);
  };

  const handleStartNew = () => {
    setError(null);
    setMessage(null);
    loadDraftFromProfile(null);
  };

  const handleCreateProfile = async () => {
    const cleanName = nameDraft.trim();
    if (!cleanName) {
      setError("Inserisci un nome per il nuovo profilo.");
      return;
    }
    if (hasDraftInputErrors) {
      setError("Correggi i valori colore o dimensioni non validi prima di salvare.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const created = await createAppearanceProfile({
        name: cleanName,
        settings: effectiveSettings,
        textures: texturesDraft,
        activate: activateOnCreate
      });
      await refreshProfiles(created.id);
      setMessage(`Profilo "${created.name}" creato.`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Creazione profilo non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleSaveProfile = async () => {
    if (!selectedProfile) return;
    if (hasDraftInputErrors) {
      setError("Correggi i valori colore o dimensioni non validi prima di salvare.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const updated = await updateAppearanceProfile(selectedProfile.id, {
        name: nameDraft.trim() || selectedProfile.name,
        settings: effectiveSettings,
        textures: texturesDraft
      });
      await refreshProfiles(updated.id);
      const latestRevision = updated.revisions[updated.revisions.length - 1]?.revision ?? 1;
      setMessage(`Modifiche salvate su "${updated.name}" (revisione ${latestRevision}).`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Salvataggio profilo non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const handleActivateProfile = async (profileId: string) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const state = await activateAppearanceProfile(profileId);
      setActiveProfileId(state.active_profile_id);
      if (state.active_profile) {
        applyUserAppearanceProfile(state.active_profile, { resolveAssetUrl: resolveAppearanceAssetUrl });
        setMessage(`Profilo "${state.active_profile.name}" attivato.`);
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Attivazione profilo non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleRenameProfile = async () => {
    if (!selectedProfile) return;
    const cleanName = nameDraft.trim();
    if (!cleanName) {
      setError("Il nome del profilo non può essere vuoto.");
      return;
    }
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const renamed = await renameAppearanceProfile(selectedProfile.id, cleanName);
      await refreshProfiles(renamed.id);
      setMessage(`Profilo rinominato in "${renamed.name}".`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Rinomina profilo non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleDuplicateProfile = async () => {
    if (!selectedProfile) return;
    const baseName = `${selectedProfile.name} (copia)`.slice(0, 80);
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const duplicated = await duplicateAppearanceProfile(selectedProfile.id, {
        name: baseName,
        activate: false
      });
      await refreshProfiles(duplicated.id);
      setMessage(`Profilo duplicato come "${duplicated.name}".`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Duplicazione profilo non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteProfile = async () => {
    if (!selectedProfile) return;
    const deletedName = selectedProfile.name;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await deleteAppearanceProfile(selectedProfile.id);
      await refreshProfiles();
      setMessage(`Profilo "${deletedName}" eliminato.`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Eliminazione profilo non riuscita.");
    } finally {
      setBusy(false);
    }
  };

  const handleRestoreRevision = async (revision: number) => {
    if (!selectedProfile) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const restored = await restoreAppearanceProfileRevision(selectedProfile.id, revision);
      await refreshProfiles(restored.id);
      setMessage(`Ripristinata revisione ${revision} su "${restored.name}".`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Ripristino revisione non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const handleResetDefault = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const state = await activateAppearanceProfile(null);
      setActiveProfileId(state.active_profile_id);
      clearUserAppearanceProfile();
      setFallbackNotice(null);
      setMessage("Aspetto predefinito ripristinato.");
    } catch (caught) {
      clearUserAppearanceProfile();
      setError(caught instanceof Error ? caught.message : "Ripristino aspetto predefinito non riuscito.");
    } finally {
      setBusy(false);
    }
  };

  const handleUploadTexture = async (area: TextureArea, file: File | null) => {
    if (!file) return;
    setUploadingArea(area);
    setError(null);
    setMessage(null);
    try {
      const uploaded = await uploadAppearanceAsset(file);
      if (!isValidAppearanceAssetId(uploaded.asset_id)) {
        throw new Error("Identificativo immagine non valido.");
      }
      setTexturesDraft((prev) => ({ ...prev, [area]: uploaded.asset_id }));
      setMessage(`Immagine caricata (${uploaded.width}×${uploaded.height}px). Ricorda di salvare il profilo.`);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Caricamento immagine non riuscito.");
    } finally {
      setUploadingArea(null);
    }
  };

  const previewStyle = useMemo<React.CSSProperties>(() => {
    const shellImg = isValidAppearanceAssetId(texturesDraft.shell_background)
      ? `url("${resolveAppearanceAssetUrl(texturesDraft.shell_background)}")`
      : undefined;
    return {
      backgroundColor: effectiveSettings.background_hex ?? "var(--color-bg-canvas)",
      backgroundImage: shellImg,
      backgroundSize: shellImg ? "cover" : undefined,
      backgroundPosition: shellImg ? "center" : undefined,
      color: effectiveSettings.text_hex ?? "var(--color-text-primary)",
      fontSize: `${effectiveSettings.text_scale}%`
    };
  }, [effectiveSettings, texturesDraft.shell_background]);

  const previewSurfaceStyle = useMemo<React.CSSProperties>(() => {
    const panelImg = isValidAppearanceAssetId(texturesDraft.panel_surface)
      ? `url("${resolveAppearanceAssetUrl(texturesDraft.panel_surface)}")`
      : undefined;
    const densityPadding =
      effectiveSettings.panel_density === "compact"
        ? "0.625rem"
        : effectiveSettings.panel_density === "spacious"
          ? "1.25rem"
          : "0.9rem";
    return {
      backgroundColor: effectiveSettings.surface_hex ?? "var(--color-bg-surface-raised)",
      backgroundImage: panelImg,
      backgroundSize: panelImg ? "cover" : undefined,
      backgroundPosition: panelImg ? "center" : undefined,
      color: effectiveSettings.text_hex ?? "var(--color-text-primary)",
      padding: densityPadding
    };
  }, [effectiveSettings, texturesDraft.panel_surface]);

  const previewBannerUrl = isValidAppearanceAssetId(texturesDraft.header_banner)
    ? resolveAppearanceAssetUrl(texturesDraft.header_banner)
    : null;

  return (
    <div className="appearance-editor">
      <div className="appearance-editor__header">
        <div>
          <p className="eyebrow">Personalizzazione locale</p>
          <h2 id="appearance-editor-title">Editor aspetto</h2>
          <p className="settings-muted">
            Crea e gestisci profili visivi salvati localmente nei dati privati dell'app. I token di stato, avviso ed errore restano invariati.
          </p>
        </div>
        <button
          type="button"
          className="button-secondary"
          disabled={busy}
          onClick={() => void handleResetDefault()}
        >
          Ripristina aspetto predefinito
        </button>
      </div>

      {fallbackNotice ? <InlineNotice tone="warning">{fallbackNotice}</InlineNotice> : null}
      {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      {message ? <InlineNotice tone="success">{message}</InlineNotice> : null}

      <div className="appearance-editor__toolbar">
        <label className="appearance-editor__field">
          <span>Profilo salvato</span>
          <select
            aria-label="Profilo aspetto"
            value={selectedProfileId}
            disabled={loading || busy}
            onChange={(event) => handleSelectProfile(event.target.value)}
          >
            <option value="">— Nuovo profilo —</option>
            {profiles.map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.name}
                {profile.id === activeProfileId ? " (attivo)" : ""}
              </option>
            ))}
          </select>
        </label>

        <label className="appearance-editor__field">
          <span>Nome profilo</span>
          <input
            type="text"
            aria-label="Nome profilo"
            maxLength={80}
            value={nameDraft}
            disabled={busy}
            placeholder="Es. Studio ad alto contrasto"
            onChange={(event) => setNameDraft(event.target.value)}
          />
        </label>

        <div className="appearance-editor__actions">
          <button type="button" className="button-secondary" disabled={busy} onClick={handleStartNew}>
            Nuovo
          </button>
          {!selectedProfile ? (
            <>
              <label className="appearance-editor__checkbox">
                <input
                  type="checkbox"
                  checked={activateOnCreate}
                  disabled={busy}
                  onChange={(event) => setActivateOnCreate(event.target.checked)}
                />
                <span>Attiva subito</span>
              </label>
              <button
                type="button"
                className="primary-button"
                disabled={busy || hasDraftInputErrors || !nameDraft.trim()}
                onClick={() => void handleCreateProfile()}
              >
                Crea profilo
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                className="primary-button"
                disabled={busy || hasDraftInputErrors}
                onClick={() => void handleSaveProfile()}
              >
                Salva modifiche
              </button>
              <button
                type="button"
                className="button-secondary"
                disabled={busy || selectedProfile.id === activeProfileId}
                onClick={() => void handleActivateProfile(selectedProfile.id)}
              >
                {selectedProfile.id === activeProfileId ? "Profilo attivo" : "Attiva profilo"}
              </button>
              <button
                type="button"
                className="button-secondary"
                disabled={busy || !nameDraft.trim()}
                onClick={() => void handleRenameProfile()}
              >
                Rinomina
              </button>
              <button
                type="button"
                className="button-secondary"
                disabled={busy}
                onClick={() => void handleDuplicateProfile()}
              >
                Duplica
              </button>
              <button
                type="button"
                className="button-secondary"
                disabled={busy}
                onClick={() => void handleDeleteProfile()}
              >
                Elimina
              </button>
            </>
          )}
        </div>
      </div>

      <div className="appearance-editor__grid">
        <div className="appearance-editor__controls">
          <fieldset className="settings-visual__group">
            <legend>Colori principali</legend>
            <div className="appearance-editor__colors">
              {COLOR_FIELDS.map((field) => {
                const currentHex = settingsDraft[field.key];
                const isInvalid = Boolean(hexErrors[field.key]);
                return (
                  <div key={field.key} className="appearance-editor__color-row">
                    <label htmlFor={`appearance-hex-${field.key}`}>{field.label}</label>
                    <div className="appearance-editor__color-inputs">
                      <input
                        type="color"
                        aria-label={`Selettore colore ${field.label}`}
                        value={currentHex ?? field.pickerFallback}
                        disabled={busy}
                        onChange={(event) => updateColorInput(field.key, event.target.value)}
                      />
                      <input
                        id={`appearance-hex-${field.key}`}
                        type="text"
                        aria-label={`Esadecimale ${field.label}`}
                        value={hexInputs[field.key]}
                        placeholder="#RRGGBB"
                        disabled={busy}
                        aria-invalid={isInvalid || undefined}
                        onChange={(event) => updateColorInput(field.key, event.target.value)}
                      />
                      <button
                        type="button"
                        className="button-secondary"
                        disabled={busy || !hexInputs[field.key]}
                        onClick={() => updateColorInput(field.key, "")}
                      >
                        Predefinito
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </fieldset>

          <fieldset className="settings-visual__group">
            <legend>Dimensione testo profilo</legend>
            <div className="settings-choice-row">
              {TEXT_SCALE_OPTIONS.map((option: TextScaleOption) => (
                <label key={option} className="settings-choice">
                  <input
                    type="radio"
                    name="editor-text-scale"
                    value={option}
                    checked={settingsDraft.text_scale === option}
                    disabled={busy}
                    onChange={() => setSettingsDraft((prev) => ({ ...prev, text_scale: option }))}
                  />
                  <span>{option}%</span>
                </label>
              ))}
            </div>
          </fieldset>

          <fieldset className="settings-visual__group">
            <legend>Dimensioni pannelli e densità</legend>
            <div className="appearance-editor__layout-grid">
              <label className="appearance-editor__field">
                <span>Barra laterale (180–360 px)</span>
                <NumericInput
                  integer
                  min={180}
                  max={360}
                  aria-label="Larghezza barra laterale (px)"
                  value={sidebarWidthInput}
                  placeholder="Predefinita"
                  disabled={busy}
                  aria-invalid={!sidebarValidation.valid || undefined}
                  onValueChange={(nextValue) => setSidebarWidthInput(nextValue)}
                />
              </label>
              <label className="appearance-editor__field">
                <span>Pannello contestuale (300–640 px)</span>
                <NumericInput
                  integer
                  min={300}
                  max={640}
                  aria-label="Larghezza pannello contestuale (px)"
                  value={sidecarWidthInput}
                  placeholder="Predefinita"
                  disabled={busy}
                  aria-invalid={!sidecarValidation.valid || undefined}
                  onValueChange={(nextValue) => setSidecarWidthInput(nextValue)}
                />
              </label>
              <label className="appearance-editor__field">
                <span>Densità pannelli</span>
                <select
                  aria-label="Densità pannelli"
                  value={settingsDraft.panel_density}
                  disabled={busy}
                  onChange={(event) =>
                    setSettingsDraft((prev) => ({
                      ...prev,
                      panel_density: event.target.value as PanelDensity
                    }))
                  }
                >
                  {PANEL_DENSITY_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </fieldset>

          <fieldset className="settings-visual__group">
            <legend>Texture locali (PNG, JPEG, WebP · max 5 MiB)</legend>
            <div className="appearance-editor__textures">
              {TEXTURE_AREA_OPTIONS.map((area) => {
                const assetId = texturesDraft[area.key];
                const isUploading = uploadingArea === area.key;
                return (
                  <div key={area.key} className="appearance-editor__texture-row">
                    <label className="appearance-editor__field">
                      <span>{area.label}</span>
                      <input
                        type="file"
                        accept=".png,.jpg,.jpeg,.webp,image/png,image/jpeg,image/webp"
                        aria-label={`Carica immagine per ${area.label}`}
                        disabled={busy || uploadingArea !== null}
                        onChange={(event) => {
                          const file = event.target.files?.[0] ?? null;
                          void handleUploadTexture(area.key, file);
                          event.target.value = "";
                        }}
                      />
                    </label>
                    <div className="appearance-editor__texture-meta">
                      {isUploading ? (
                        <span className="settings-muted">Verifica e salvataggio immagine…</span>
                      ) : assetId && isValidAppearanceAssetId(assetId) ? (
                        <>
                          <img
                            src={resolveAppearanceAssetUrl(assetId)}
                            alt={`Anteprima ${area.label}`}
                            className="appearance-editor__thumb"
                          />
                          <button
                            type="button"
                            className="button-secondary"
                            disabled={busy}
                            onClick={() => setTexturesDraft((prev) => ({ ...prev, [area.key]: null }))}
                          >
                            Rimuovi
                          </button>
                        </>
                      ) : (
                        <span className="settings-muted">Nessuna immagine impostata</span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </fieldset>
        </div>

        <div className="appearance-editor__preview-column">
          <div className="appearance-editor__contrast" data-appearance-contrast>
            <h3>Verifica contrasto WCAG AA (4.5:1)</h3>
            <dl className="settings-facts">
              <div>
                <dt>Testo / Sfondo</dt>
                <dd>
                  {contrast.textOnBackgroundRatio != null
                    ? `${contrast.textOnBackgroundRatio.toFixed(2)}:1`
                    : "Predefinito"}
                </dd>
              </div>
              <div>
                <dt>Testo / Superficie</dt>
                <dd>
                  {contrast.textOnSurfaceRatio != null
                    ? `${contrast.textOnSurfaceRatio.toFixed(2)}:1`
                    : "Predefinito"}
                </dd>
              </div>
            </dl>
            {contrast.belowWcagAa ? (
              <div data-appearance-contrast-warning>
                <InlineNotice tone="warning">
                  Contrasto inferiore a 4.5:1: {contrast.warnings.join(" ")}
                </InlineNotice>
              </div>
            ) : (
              <p className="settings-muted">Contrasto leggibile (≥ 4.5:1).</p>
            )}
          </div>

          <div className="appearance-editor__preview-shell" style={previewStyle} data-appearance-preview>
            {previewBannerUrl ? (
              <div
                className="appearance-editor__preview-banner"
                style={{ backgroundImage: `url("${previewBannerUrl}")` }}
                aria-hidden="true"
              />
            ) : null}
            <div className="appearance-editor__preview-surface" style={previewSurfaceStyle}>
              <strong>Anteprima dal vivo</strong>
              <p>
                Testo di esempio ({effectiveSettings.text_scale}% · densità {effectiveSettings.panel_density}).
              </p>
              <div className="appearance-editor__preview-badges">
                <span
                  className="appearance-editor__preview-accent"
                  style={{
                    backgroundColor: effectiveSettings.accent_hex ?? "var(--color-accent-primary)",
                    color: effectiveSettings.accent_hex
                      ? accentForegroundHex(effectiveSettings.accent_hex)
                      : "var(--color-accent-on)"
                  }}
                >
                  Accento
                </span>
                <span className="status-word status-word--available">Stato invariato</span>
                <span className="status-word status-word--error">Errore invariato</span>
              </div>
            </div>
          </div>

          {selectedProfile && selectedProfile.revisions.length > 0 ? (
            <div className="appearance-editor__revisions" data-appearance-revisions>
              <h3>Cronologia revisioni ({selectedProfile.revisions.length})</h3>
              <ul className="appearance-editor__revision-list">
                {[...selectedProfile.revisions].reverse().map((rev) => (
                  <li key={rev.revision} className="appearance-editor__revision-item">
                    <div>
                      <strong>Rev. {rev.revision}</strong>
                      <p className="settings-muted">
                        {formatRevisionTimestamp(rev.saved_at)} · {rev.settings.text_scale}% · {rev.settings.panel_density}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="button-secondary"
                      disabled={busy}
                      onClick={() => void handleRestoreRevision(rev.revision)}
                    >
                      Ripristina revisione {rev.revision}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

export default AppearanceEditor;
