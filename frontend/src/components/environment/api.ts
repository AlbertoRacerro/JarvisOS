import { API_BASE_URL } from "../../api/client";
import type { FetchSource, Profile, SiteProfileCompareResponse, WeatherFetchRequest } from "./types";

export const environmentUrl = (workspaceId: string, path: string) =>
  `${API_BASE_URL}/workspaces/${encodeURIComponent(workspaceId)}/environment${path}`;

export async function environmentApi<T>(
  workspaceId: string,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(environmentUrl(workspaceId, path), {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  const contentType = response.headers.get("content-type") ?? "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : { detail: { error: await response.text() } };
  if (!response.ok) {
    throw new Error(body.detail?.error ?? body.detail ?? "Environment request failed.");
  }
  return body as T;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Environment operation failed.";
}

export function compareSiteProfiles(
  workspaceId: string,
  baselineProfileId: string,
  candidateProfileId: string,
): Promise<SiteProfileCompareResponse> {
  return environmentApi<SiteProfileCompareResponse>(workspaceId, "/compare-profiles", {
    method: "POST",
    body: JSON.stringify({
      baseline_profile_id: baselineProfileId,
      candidate_profile_id: candidateProfileId,
    }),
  });
}

export function listFetchSources(workspaceId: string): Promise<FetchSource[]> {
  return environmentApi<FetchSource[]>(workspaceId, "/fetch-sources");
}

export function fetchWeatherProfile(
  workspaceId: string,
  payload: WeatherFetchRequest,
): Promise<Profile> {
  return environmentApi<Profile>(workspaceId, "/fetch", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
