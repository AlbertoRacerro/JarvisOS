import { API_BASE_URL } from "./client";
import type { TextScaleOption } from "../theme";

export type PanelDensity = "compact" | "comfortable" | "spacious";
export type TextureArea = "shell_background" | "panel_surface" | "header_banner";

export const TEXTURE_AREA_OPTIONS: ReadonlyArray<Readonly<{ key: TextureArea; label: string }>> = [
  { key: "shell_background", label: "Sfondo shell" },
  { key: "panel_surface", label: "Superficie pannelli" },
  { key: "header_banner", label: "Banner intestazione" }
];

export const PANEL_DENSITY_OPTIONS: ReadonlyArray<Readonly<{ value: PanelDensity; label: string }>> = [
  { value: "compact", label: "Compatto" },
  { value: "comfortable", label: "Normale" },
  { value: "spacious", label: "Ampio" }
];

export type AppearanceProfileSettings = {
  background_hex: string | null;
  surface_hex: string | null;
  text_hex: string | null;
  accent_hex: string | null;
  text_scale: TextScaleOption;
  sidebar_width_px: number | null;
  sidecar_width_px: number | null;
  panel_density: PanelDensity;
};

export type AppearanceTextures = {
  shell_background: string | null;
  panel_surface: string | null;
  header_banner: string | null;
};

export type AppearanceContrastEvaluation = {
  threshold: number;
  text_on_background_ratio: number | null;
  text_on_surface_ratio: number | null;
  below_wcag_aa: boolean;
  warnings: string[];
};

export type AppearanceRevision = {
  revision: number;
  saved_at: string;
  settings: AppearanceProfileSettings;
  textures: AppearanceTextures;
};

export type AppearanceProfile = {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  settings: AppearanceProfileSettings;
  textures: AppearanceTextures;
  revisions: AppearanceRevision[];
  contrast: AppearanceContrastEvaluation;
};

export type AppearanceProfilesStateResponse = {
  profiles: AppearanceProfile[];
  active_profile_id: string | null;
  last_working_profile_id: string | null;
  active_profile: AppearanceProfile | null;
  fallback_used: boolean;
  fallback_reason: string | null;
};

export type AppearanceActiveStateResponse = {
  active_profile_id: string | null;
  last_working_profile_id: string | null;
  active_profile: AppearanceProfile | null;
  fallback_used: boolean;
  fallback_reason: string | null;
};

export type AppearanceDeleteResponse = AppearanceActiveStateResponse & {
  deleted_profile_id: string;
};

export type UploadedAppearanceAsset = {
  asset_id: string;
  media_type: string;
  width: number;
  height: number;
  url: string;
};

const SAFE_ASSET_ID_RE = /^[0-9a-f]{32}\.(png|jpg|webp)$/;

export function isValidAppearanceAssetId(value: unknown): value is string {
  return typeof value === "string" && SAFE_ASSET_ID_RE.test(value);
}

export function resolveAppearanceAssetUrl(assetId: string): string {
  if (!isValidAppearanceAssetId(assetId)) {
    throw new Error("Invalid appearance asset id");
  }
  return `${API_BASE_URL}/system/appearance/assets/${assetId}`;
}

async function parseErrorDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string" && body.detail.trim()) {
      return body.detail;
    }
    if (Array.isArray(body.detail) && body.detail.length > 0) {
      const first = body.detail[0] as { msg?: unknown };
      if (typeof first?.msg === "string" && first.msg.trim()) {
        return first.msg;
      }
    }
  } catch {
    // ignore malformed error payloads
  }
  return `Request failed with ${response.status}`;
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return response.json() as Promise<T>;
}

export function listAppearanceProfiles(): Promise<AppearanceProfilesStateResponse> {
  return requestJson<AppearanceProfilesStateResponse>("/system/appearance/profiles");
}

export function createAppearanceProfile(payload: {
  name: string;
  settings: AppearanceProfileSettings;
  textures: AppearanceTextures;
  activate?: boolean;
}): Promise<AppearanceProfile> {
  return requestJson<AppearanceProfile>("/system/appearance/profiles", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export function updateAppearanceProfile(
  profileId: string,
  payload: {
    name?: string;
    settings: AppearanceProfileSettings;
    textures: AppearanceTextures;
  }
): Promise<AppearanceProfile> {
  return requestJson<AppearanceProfile>(`/system/appearance/profiles/${encodeURIComponent(profileId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export function duplicateAppearanceProfile(
  profileId: string,
  payload: { name: string; activate?: boolean }
): Promise<AppearanceProfile> {
  return requestJson<AppearanceProfile>(
    `/system/appearance/profiles/${encodeURIComponent(profileId)}/duplicate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }
  );
}

export function renameAppearanceProfile(profileId: string, name: string): Promise<AppearanceProfile> {
  return requestJson<AppearanceProfile>(
    `/system/appearance/profiles/${encodeURIComponent(profileId)}/rename`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name })
    }
  );
}

export function restoreAppearanceProfileRevision(
  profileId: string,
  revision: number
): Promise<AppearanceProfile> {
  return requestJson<AppearanceProfile>(
    `/system/appearance/profiles/${encodeURIComponent(profileId)}/restore`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision })
    }
  );
}

export function deleteAppearanceProfile(profileId: string): Promise<AppearanceDeleteResponse> {
  return requestJson<AppearanceDeleteResponse>(
    `/system/appearance/profiles/${encodeURIComponent(profileId)}`,
    { method: "DELETE" }
  );
}

export function activateAppearanceProfile(profileId: string | null): Promise<AppearanceActiveStateResponse> {
  return requestJson<AppearanceActiveStateResponse>("/system/appearance/active", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ profile_id: profileId })
  });
}

export async function uploadAppearanceAsset(file: File): Promise<UploadedAppearanceAsset> {
  const form = new FormData();
  form.append("file", file, file.name);
  const response = await fetch(`${API_BASE_URL}/system/appearance/assets`, {
    method: "POST",
    body: form
  });
  if (!response.ok) {
    throw new Error(await parseErrorDetail(response));
  }
  return response.json() as Promise<UploadedAppearanceAsset>;
}
