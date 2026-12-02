import { Component, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { failExternalThemeToDefault, getExternalThemeState, subscribeExternalTheme } from "../../theme";

export type PresenceState = "idle" | "thinking" | "answering" | "error";

export type PresenceMountContext = Readonly<{
  state: PresenceState;
  reducedMotion: boolean;
}>;

export type PresenceController =
  | void
  | (() => void)
  | {
      update?: (context: PresenceMountContext) => void;
      unmount?: () => void;
      destroy?: () => void;
    };

export type PresenceModule = {
  mountPresence?: (container: HTMLElement, context: PresenceMountContext) => PresenceController | Promise<PresenceController>;
};

export const PRESENCE_ANSWERING_SETTLE_MS = 6000;

export function derivePresenceState(input: {
  pending?: boolean;
  error?: string | null;
  failed?: boolean;
  answering?: boolean;
  speaking?: boolean;
  asleep?: boolean;
}): PresenceState {
  if (input.pending) return "thinking";
  if (input.error || input.failed) return "error";
  if (input.asleep) return "idle";
  if (input.answering || input.speaking) return "answering";
  return "idle";
}

function isAllowedModuleUrl(url: string | null): url is string {
  if (!url || url.includes("..") || url.includes("\\") || url.includes("?") || url.includes("#")) {
    return false;
  }
  if (url.startsWith("/system/theme/assets/")) return true;
  if (typeof window === "undefined") return false;
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.origin === window.location.origin && parsed.pathname.startsWith("/system/theme/assets/");
  } catch {
    return false;
  }
}

function readReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

type ErrorBoundaryProps = Readonly<{
  resetKey: string;
  fallback: ReactNode;
  onError?: () => void;
  children: ReactNode;
}>;

type ErrorBoundaryState = Readonly<{
  hasError: boolean;
}>;

class PresenceErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(): void {
    this.props.onError?.();
  }

  componentDidUpdate(prevProps: ErrorBoundaryProps): void {
    if (prevProps.resetKey !== this.props.resetKey && this.state.hasError) {
      this.setState({ hasError: false });
    }
  }

  render(): ReactNode {
    if (this.state.hasError) return this.props.fallback;
    return this.props.children;
  }
}

type CustomPresenceHostProps = Readonly<{
  moduleUrl: string;
  state: PresenceState;
  fallback: ReactNode;
  onFailure: () => void;
}>;

function cleanupController(controller: PresenceController | null, container: HTMLElement | null): void {
  try {
    if (typeof controller === "function") {
      controller();
    } else if (controller && typeof controller === "object") {
      if (typeof controller.unmount === "function") controller.unmount();
      else if (typeof controller.destroy === "function") controller.destroy();
    }
  } catch {
    // Cleanup errors must never crash the launcher.
  }
  container?.replaceChildren();
}

function CustomPresenceHost({ moduleUrl, state, fallback, onFailure }: CustomPresenceHostProps) {
  const hostRef = useRef<HTMLSpanElement | null>(null);
  const controllerRef = useRef<PresenceController | null>(null);
  const mountFnRef = useRef<PresenceModule["mountPresence"] | null>(null);
  const latestStateRef = useRef(state);
  latestStateRef.current = state;
  const onFailureRef = useRef(onFailure);
  onFailureRef.current = onFailure;

  const [reducedMotion, setReducedMotion] = useState<boolean>(readReducedMotion);
  const latestReducedMotionRef = useRef(reducedMotion);
  latestReducedMotionRef.current = reducedMotion;

  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    let query: MediaQueryList;
    try {
      query = window.matchMedia("(prefers-reduced-motion: reduce)");
    } catch {
      return;
    }
    const listener = (event: MediaQueryListEvent | MediaQueryList) => setReducedMotion(event.matches);
    setReducedMotion(query.matches);
    if (typeof query.addEventListener === "function") {
      query.addEventListener("change", listener);
      return () => query.removeEventListener("change", listener);
    }
    query.addListener(listener);
    return () => query.removeListener(listener);
  }, []);

  useEffect(() => {
    let cancelled = false;
    const container = hostRef.current;
    setMounted(false);
    controllerRef.current = null;

    if (!container || !isAllowedModuleUrl(moduleUrl)) {
      onFailureRef.current();
      return;
    }

    (async () => {
      try {
        const mod = (await import(/* @vite-ignore */ moduleUrl)) as PresenceModule;
        if (cancelled) return;
        if (typeof mod.mountPresence !== "function") {
          throw new Error("Presence module must export mountPresence");
        }
        mountFnRef.current = mod.mountPresence;
        container.replaceChildren();
        container.dataset.presenceState = latestStateRef.current;
        container.dataset.reducedMotion = String(latestReducedMotionRef.current);
        const controller = await mod.mountPresence(container, {
          state: latestStateRef.current,
          reducedMotion: latestReducedMotionRef.current
        });
        if (cancelled) {
          cleanupController(controller, container);
          return;
        }
        controllerRef.current = controller;
        setMounted(true);
      } catch {
        if (!cancelled) {
          cleanupController(controllerRef.current, container);
          controllerRef.current = null;
          mountFnRef.current = null;
          setMounted(false);
          onFailureRef.current();
        }
      }
    })();

    return () => {
      cancelled = true;
      cleanupController(controllerRef.current, container);
      controllerRef.current = null;
      mountFnRef.current = null;
    };
  }, [moduleUrl]);

  useEffect(() => {
    const container = hostRef.current;
    if (!mounted || !container) return;
    container.dataset.presenceState = state;
    container.dataset.reducedMotion = String(reducedMotion);
    const controller = controllerRef.current;
    if (controller && typeof controller === "object" && typeof controller.update === "function") {
      try {
        controller.update({ state, reducedMotion });
      } catch {
        cleanupController(controller, container);
        controllerRef.current = null;
        setMounted(false);
        onFailureRef.current();
      }
      return;
    }
    const mountFn = mountFnRef.current;
    if (typeof mountFn === "function") {
      let cancelled = false;
      cleanupController(controller, container);
      controllerRef.current = null;
      Promise.resolve(mountFn(container, { state, reducedMotion }))
        .then((nextController) => {
          if (cancelled) {
            cleanupController(nextController, container);
            return;
          }
          controllerRef.current = nextController;
        })
        .catch(() => {
          if (!cancelled) {
            cleanupController(controllerRef.current, container);
            controllerRef.current = null;
            setMounted(false);
            onFailureRef.current();
          }
        });
      return () => {
        cancelled = true;
      };
    }
  }, [mounted, state, reducedMotion]);

  return (
    <>
      {!mounted ? fallback : null}
      <span
        ref={hostRef}
        className="bubu-presence-slot"
        data-presence-slot="custom"
        data-presence-state={state}
        aria-hidden="true"
        hidden={!mounted}
      />
    </>
  );
}

type PresenceSlotProps = Readonly<{
  fallbackSrc: string;
  state: PresenceState;
}>;

export default function PresenceSlot({ fallbackSrc, state }: PresenceSlotProps) {
  const externalTheme = useSyncExternalStore(subscribeExternalTheme, getExternalThemeState, getExternalThemeState);
  const [failedModuleUrl, setFailedModuleUrl] = useState<string | null>(null);

  const activeModuleUrl =
    externalTheme.active && isAllowedModuleUrl(externalTheme.presenceModuleUrl)
      ? externalTheme.presenceModuleUrl
      : null;

  useEffect(() => {
    setFailedModuleUrl(null);
  }, [activeModuleUrl]);

  const fallbackImg = <img src={fallbackSrc} alt="" width={512} height={512} draggable={false} />;

  if (!activeModuleUrl || failedModuleUrl === activeModuleUrl) {
    return fallbackImg;
  }

  const handlePresenceFailure = () => {
    setFailedModuleUrl(activeModuleUrl);
    failExternalThemeToDefault("presence_module_failed");
  };

  return (
    <PresenceErrorBoundary resetKey={activeModuleUrl} fallback={fallbackImg} onError={handlePresenceFailure}>
      <CustomPresenceHost
        moduleUrl={activeModuleUrl}
        state={state}
        fallback={fallbackImg}
        onFailure={handlePresenceFailure}
      />
    </PresenceErrorBoundary>
  );
}
