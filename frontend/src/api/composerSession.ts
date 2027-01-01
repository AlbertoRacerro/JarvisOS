// Keep the bootstrap in the pairing request and the paired token in the current request.
const listeners = new Set<() => void>();
let verified: boolean | null = null;
let latestCheck: symbol | undefined;
let latestPairing: symbol | undefined;

export function subscribeComposerSession(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function composerVerified() {
  return verified;
}

function publishVerification(value: boolean) {
  verified = value;
  listeners.forEach(listener => listener());
}

export function observeComposerResponse() {
  const check = latestCheck;
  return (response: Response) => {
    if (check === latestCheck && response.headers.get("X-Jarvis-Composer-Verified") === "false") {
      publishVerification(false);
    }
  };
}

export async function composerHeaders(base: string, file?: File): Promise<Record<string, string>> {
  const check = Symbol();
  if (file) latestPairing = check;
  latestCheck = check;
  const headers = await fetchComposerHeaders(base, file);
  const success = Boolean(headers["X-Jarvis-Composer-Token"]);
  // A cookie check started during pairing may have sent the old cookie.
  if (file && success && latestPairing === check) latestCheck = check;
  if (latestCheck === check) {
    publishVerification(success);
  }
  return headers;
}

async function fetchComposerHeaders(base: string, file?: File): Promise<Record<string, string>> {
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
