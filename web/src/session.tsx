/** Puente entre la sesión WebRTC del navegador y el backend (adjunción + latido). */

import { useCallback, useEffect, useRef } from "react";
import type { ReactNode } from "react";
import { ReactorProvider, useReactor } from "@reactor-team/js-sdk";
import type { ReactorConnectOptions } from "@reactor-team/js-sdk";
import { api } from "./api";
import { useStudio } from "./store";

// autoConnect en false: la sesión solo arranca cuando el usuario pulsa "Conectar".
// Abrir una sesión sin querer es dinero quemado, porque Reactor factura desde READY.
const CONNECT_OPTIONS: ReactorConnectOptions = { autoConnect: false };

const HEARTBEAT_MS = 5000;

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
  // El resolver se memoiza: ReactorProvider reconstruye la conexión si cambia la identidad.
  const jwtResolver = useCallback(async () => {
    const token = await api.sessionToken(model);
    return token.jwt;
  }, [model]);

  return (
    <ReactorProvider modelName={model} jwtToken={jwtResolver} connectOptions={CONNECT_OPTIONS}>
      <SessionBridge model={model} />
      {children}
    </ReactorProvider>
  );
}
