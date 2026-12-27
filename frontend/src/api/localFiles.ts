import { API_BASE_URL } from "./client";

export type LocalFileRoots = {
  enabled: boolean;
  aliases: string[];
};

let cachedRootsPromise: Promise<LocalFileRoots> | null = null;

export function getLocalFileRoots(): Promise<LocalFileRoots> {
  if (!cachedRootsPromise) {
    cachedRootsPromise = fetch(`${API_BASE_URL}/local-files/roots`)
      .then(async (res) => {
        if (!res.ok) return { enabled: false, aliases: [] };
        return (await res.json()) as LocalFileRoots;
      })
      .catch(() => ({ enabled: false, aliases: [] }));
  }
  return cachedRootsPromise;
}

async function postLocalFileAction(endpoint: "/local-files/open" | "/local-files/reveal", path: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}${endpoint}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  });
  if (!response.ok) {
    let detail = `Impossibile aprire il file (${response.status})`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string" && body.detail) detail = body.detail;
    } catch { /* fallback to status text */ }
    throw new Error(detail);
  }
}

export function openLocalFile(path: string): Promise<void> {
  return postLocalFileAction("/local-files/open", path);
}

export function revealLocalFile(path: string): Promise<void> {
  return postLocalFileAction("/local-files/reveal", path);
}
