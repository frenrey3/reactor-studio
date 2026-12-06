/** Puente entre la sesión WebRTC del navegador y el backend (adjunción + latido). */

import { useCallback, useEffect, useRef } from "react";
import type { ReactNode } from "react";
import { ReactorProvider, useReactor } from "@reactor-team/js-sdk";
import type { JwtRequestContext, ReactorConnectOptions } from "@reactor-team/js-sdk";
import { api } from "./api";
import { useStudio } from "./store";

// autoConnect en false: la sesión solo arranca cuando el usuario pulsa "Conectar".
// Abrir una sesión sin querer es dinero quemado, porque Reactor factura desde READY.
const CONNECT_OPTIONS: ReactorConnectOptions = { autoConnect: false };

const HEARTBEAT_MS = 5000;

/** Margen de seguridad: el token se renueva antes de caducar, nunca en el límite. */
const TOKEN_REFRESH_MARGIN_MS = 60_000;

interface CachedToken {
  readonly model: string;
  readonly jwt: string;
  readonly expiresAtMs: number;
}

/** `exp` del JWT (RFC 7519, segundos de epoch): la caducidad la firma Reactor, no la suponemos. */
function jwtExpiryMs(jwt: string): number | null {
  const payload = jwt.split(".")[1];
  if (!payload) return null;
  try {
    const claims = JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/"))) as {
      exp?: unknown;
    };
    return typeof claims.exp === "number" && Number.isFinite(claims.exp) ? claims.exp * 1000 : null;
  } catch {
    return null;
  }
}

function isReusable(token: CachedToken | null | undefined, model: string): token is CachedToken {
  return (
    token != null &&
    token.model === model &&
    token.expiresAtMs - TOKEN_REFRESH_MARGIN_MS > Date.now()
  );
}

function describe(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Sincroniza el ciclo de vida de la sesión con el backend.
 *
 * En `ready` el backend se adjunta como segunda conexión para medir coste y
 * materializar los MP4; mientras dure la sesión se envía un latido cada 5 s, que
 * es lo que impide que el perro guardián la termine por inactividad.
 */
function SessionBridge({ model }: { model: string }) {
  const { status, sessionId } = useReactor((state) => ({
    status: state.status,
    sessionId: state.sessionId,
  }));
  const { setError, setNotice } = useStudio();
  const attachedRef = useRef(false);

  useEffect(() => {
    if (status !== "ready" || !sessionId) return;
    let cancelled = false;

    void (async () => {
      try {
        await api.sessionAttach(sessionId, model);
        if (!cancelled) {
          attachedRef.current = true;
          setNotice(`Backend adjunto a la sesión ${sessionId.slice(0, 8)}.`);
        }
      } catch (error) {
        if (!cancelled) setError(describe(error));
      }
    })();

    const timer = window.setInterval(() => {
      void api.sessionHeartbeat().catch(() => {
        /* un latido perdido no es fatal; el siguiente lo reintenta */
      });
    }, HEARTBEAT_MS);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      if (attachedRef.current) {
        attachedRef.current = false;
        void api.sessionDetach().catch(() => undefined);
      }
    };
  }, [status, sessionId, model, setError, setNotice]);

  return null;
}

export interface LiveSessionProps {
  model: string;
  children: ReactNode;
}

/** Envuelve la UI de rodaje con el proveedor WebRTC del modelo seleccionado. */
export function LiveSession({ model, children }: LiveSessionProps) {
  // El token creador tiene max_sessions=1: se emite uno nuevo en cada intento de
  // conexión, porque Reactor ya lo habrá consumido si una sesión llegó a crearse.
  // Para las peticiones de una sesión existente se reutiliza el token vinculado.
  const boundTokens = useRef(new Map<string, CachedToken>());

  // El resolver se memoiza: ReactorProvider reconstruye la conexión si cambia la identidad.
  const jwtResolver = useCallback(
    async (context?: JwtRequestContext): Promise<string> => {
      const sessionId = context?.sessionId;

      if (!sessionId) {
        const token = await api.sessionToken(model);
        return token.jwt;
      }

      const cached = boundTokens.current.get(sessionId);
      if (isReusable(cached, model)) return cached.jwt;
      const token = await api.sessionToken(model, sessionId);
      const expiresAtMs = jwtExpiryMs(token.jwt);
      if (expiresAtMs === null) boundTokens.current.delete(sessionId);
      else boundTokens.current.set(sessionId, { model, jwt: token.jwt, expiresAtMs });
      return token.jwt;
    },
    [model],
  );

  return (
    <ReactorProvider modelName={model} jwtToken={jwtResolver} connectOptions={CONNECT_OPTIONS}>
      <SessionBridge model={model} />
      {children}
    </ReactorProvider>
  );
}
