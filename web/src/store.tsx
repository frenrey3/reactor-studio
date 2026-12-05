/** Store global: bootstrap, estado del proyecto, sesión, telemetría y SSE. */

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";
import { ApiError, api } from "./api";
import type {
  Bootstrap,
  Capabilities,
  SessionSnapshot,
  StudioState,
  TelemetryEntry,
} from "./types";

const MAX_TELEMETRY = 200;

interface StudioContextValue {
  ready: boolean;
  version: string;
  capabilities: Capabilities | null;
  state: StudioState | null;
  session: SessionSnapshot | null;
  telemetry: TelemetryEntry[];
  error: string | null;
  notice: string | null;
  busy: boolean;
  setError: (message: string | null) => void;
  setNotice: (message: string | null) => void;
  refresh: () => Promise<void>;
  reloadCredentials: () => Promise<void>;
  run: <T>(action: () => Promise<T>, successMessage?: string) => Promise<T | undefined>;
}

const StudioContext = createContext<StudioContextValue | null>(null);

function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return String(error);
}

export function StudioProvider({ children }: { children: ReactNode }) {
  const [bootstrap, setBootstrap] = useState<Bootstrap | null>(null);
  const [session, setSession] = useState<SessionSnapshot | null>(null);
  const [telemetry, setTelemetry] = useState<TelemetryEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reloadToken, setReloadToken] = useState(0);
  const sourceRef = useRef<EventSource | null>(null);

  const applyBootstrap = useCallback((payload: Bootstrap) => {
    setBootstrap(payload);
    setSession(payload.session);
    setTelemetry(payload.telemetry ?? []);
  }, []);

  const refresh = useCallback(async () => {
    try {
      applyBootstrap(await api.bootstrap());
      setError(null);
    } catch (refreshError) {
      setError(describeError(refreshError));
    }
  }, [applyBootstrap]);

  useEffect(() => {
    void refresh();
  }, [refresh, reloadToken]);

  // Suscripción SSE con reconexión automática: el backend emite telemetría,
  // estado y coste por /api/events.
  useEffect(() => {
    let disposed = false;
    let retryTimer: number | undefined;

    const connect = () => {
      if (disposed) return;
      const source = new EventSource("/api/events");
      sourceRef.current = source;

      source.addEventListener("telemetry", (event) => {
        try {
          const envelope = JSON.parse((event as MessageEvent).data) as {
            payload: TelemetryEntry;
          };
          setTelemetry((previous) => {
            const next = [...previous, envelope.payload];
            return next.length > MAX_TELEMETRY ? next.slice(-MAX_TELEMETRY) : next;
          });
        } catch {
          /* se ignora un evento malformedo: la telemetría nunca debe romper la UI */
        }
      });

      source.addEventListener("state", (event) => {
        try {
          const envelope = JSON.parse((event as MessageEvent).data) as {
            payload: { state: StudioState; session: SessionSnapshot };
          };
          setBootstrap((previous) =>
            previous ? { ...previous, state: envelope.payload.state } : previous,
          );
          setSession(envelope.payload.session);
        } catch {
          /* idem */
        }
      });

      source.addEventListener("cost", (event) => {
        try {
          const envelope = JSON.parse((event as MessageEvent).data) as {
            payload: SessionSnapshot;
          };
          setSession(envelope.payload);
        } catch {
          /* idem */
        }
      });

      source.onerror = () => {
        source.close();
        sourceRef.current = null;
        if (!disposed) retryTimer = window.setTimeout(connect, 3000);
      };
    };

    connect();
    return () => {
      disposed = true;
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
      sourceRef.current?.close();
      sourceRef.current = null;
    };
  }, []);

  const run = useCallback(
    async <T,>(action: () => Promise<T>, successMessage?: string): Promise<T | undefined> => {
      setBusy(true);
      setError(null);
      try {
        const result = await action();
        if (successMessage) setNotice(successMessage);
        return result;
      } catch (actionError) {
        setError(describeError(actionError));
        return undefined;
      } finally {
        setBusy(false);
      }
    },
    [],
  );

  const reloadCredentials = useCallback(async () => {
    setBusy(true);
    try {
      applyBootstrap(await api.reloadCredentials());
      setNotice("Credenciales releídas del entorno.");
    } catch (credentialError) {
      setError(describeError(credentialError));
    } finally {
      setBusy(false);
    }
  }, [applyBootstrap]);

  const value = useMemo<StudioContextValue>(
    () => ({
      ready: bootstrap !== null,
      version: bootstrap?.version ?? "—",
      capabilities: bootstrap?.capabilities ?? null,
      state: bootstrap?.state ?? null,
      session,
      telemetry,
      error,
      notice,
      busy,
      setError,
      setNotice,
      refresh: () => {
        setReloadToken((token) => token + 1);
        return Promise.resolve();
      },
      reloadCredentials,
      run,
    }),
    [bootstrap, session, telemetry, error, notice, busy, reloadCredentials, run],
  );

  return <StudioContext.Provider value={value}>{children}</StudioContext.Provider>;
}

export function useStudio(): StudioContextValue {
  const context = useContext(StudioContext);
  if (context === null) throw new Error("useStudio debe usarse dentro de <StudioProvider>.");
  return context;
}
