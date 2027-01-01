// Keep the bootstrap in the pairing request and the paired token in the current request.
export async function composerHeaders(base: string, file?: File): Promise<Record<string, string>> {
  try {
    const url = new URL(`${base}/ai/composer-session`, location.href);
    if (url.origin !== location.origin || url.hostname !== "127.0.0.1") return {};
    const headers: Record<string, string> = {};
    if (file) {
      if (file.name !== "composer-bootstrap.token") return {};
      const bootstrap = (await file.text()).trim();
      if (!/^[A-Za-z0-9_-]+$/.test(bootstrap)) return {};
      headers["X-Jarvis-Composer-Bootstrap"] = bootstrap;
    }
    const response = await fetch(url, {
      headers, credentials: "same-origin", redirect: "error", cache: "no-store"
    });
    if (!response.ok) return {};
    const { token } = await response.json();
    return typeof token === "string" && /^[a-f0-9]{64}$/.test(token)
      ? { "X-Jarvis-Composer-Token": token } : {};
  } catch {
    return {};
  }
}
