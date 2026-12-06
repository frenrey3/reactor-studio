/** Consola de rodaje: rack de motores, conexión en vivo, plan con coste y lotes. */

import { useCallback, useEffect, useState } from "react";
import { useReactor, useStats } from "@reactor-team/js-sdk";
import type { ModelSpec, ReactorLiveSession, Scene, ShootPlan } from "../types";
import { api } from "../api";
import { useStudio } from "../store";
import { useShoot } from "../useShoot";

interface Props {
  shootModel: string;
  onModelChange: (model: string) => void;
  scene: Scene | null;
  onTakeCaptured?: (takeId: string) => void;
}

function ModelCard({
  spec,
  active,
  disabled,
  onSelect,
}: {
  spec: ModelSpec;
  active: boolean;
  disabled: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      disabled={disabled}
      className={`btn model-card${active ? " btn--primary" : ""}`}
      onClick={onSelect}
    >
      <span style={{ display: "flex", gap: 6, alignItems: "center", width: "100%" }}>
        <strong>{spec.label}</strong>
        <span className="spacer" />
        <span className="badge mono">${spec.usd_per_sec.toFixed(4)}/s</span>
      </span>
      <span className="hint" style={{ textAlign: "left", whiteSpace: "normal" }}>
        {spec.description}
      </span>
      <span className="counter">
        {spec.resolutions.join(" · ")} · {spec.fps} fps
        {spec.supports_audio ? " · Audio" : " · Mudo"}
        {spec.supports_references ? ` · Hasta ${spec.max_references} refs` : " · Solo texto"}
      </span>
    </button>
  );
}

export function ShootPanel({ shootModel, onModelChange, scene, onTakeCaptured }: Props) {
  const { capabilities, session, run, refresh, busy, setNotice, setError } = useStudio();
  const { status, connect, disconnect } = useReactor((state) => ({
    status: state.status,
    connect: state.connect,
    disconnect: state.disconnect,
  }));
  const stats = useStats();
  const { progress, startShoot, abort, recorderReady, canShoot } = useShoot(shootModel, onTakeCaptured);
  const [plan, setPlan] = useState<ShootPlan | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [confirmShoot, setConfirmShoot] = useState(false);
  const [batchConfirmed, setBatchConfirmed] = useState(false);
  const [liveSessions, setLiveSessions] = useState<ReactorLiveSession[] | null>(null);
  const [liveSessionsError, setLiveSessionsError] = useState<string | null>(null);
  const [capacityError, setCapacityError] = useState(false);

  const models = capabilities?.models ?? [];

  const loadPlan = useCallback(async () => {
    setPlanError(null);
    try {
      setPlan(await api.shootPlan(shootModel));
    } catch (error) {
      setPlan(null);
      setPlanError(error instanceof Error ? error.message : String(error));
    }
  }, [shootModel]);

  useEffect(() => {
    void loadPlan();
  }, [loadPlan, scene?.model, scene?.duration, scene?.prompt]);

  const loadLiveSessions = useCallback(async () => {
    setLiveSessionsError(null);
    try {
      const result = await api.reactorSessions();
      setLiveSessions(result.sessions);
    } catch (error) {
      setLiveSessionsError(error instanceof Error ? error.message : String(error));
      throw error;
    }
  }, []);

  const connectSession = useCallback(async () => {
    setCapacityError(false);
    try {
      await connect();
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      const isCapacityError = /429|capacity|no available|rate.?limit/i.test(message);
      setCapacityError(isCapacityError);
      if (isCapacityError) {
        try {
          await loadLiveSessions();
        } catch {
          // Conserva el error original de conexión.
        }
      }
      throw error;
    }
  }, [connect, loadLiveSessions]);

  useEffect(() => {
    if (!capabilities?.reactor_configured) return;
    void loadLiveSessions().catch(() => undefined);
  }, [capabilities?.reactor_configured, loadLiveSessions]);

  const statusBadge = () => {
    if (status === "ready") {
      return (
        <span className="badge badge--error">
          <span className="dot dot--live" />
          READY · FACTURANDO
        </span>
      );
    }
    if (status === "connecting") {
      return (
        <span className="badge badge--warn">
          <span className="dot dot--warn" />
          CONECTANDO
        </span>
      );
    }
    if (status === "waiting") {
      return (
        <span className="badge badge--warn">
          <span className="dot dot--warn" />
          ESPERANDO GPU
        </span>
      );
    }
    return <span className="badge">DESCONECTADO</span>;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", flex: "1 1 auto", minHeight: 0 }}>
      <div className="inspector-pane stack" style={{ gap: 11 }}>
        <div className="row">
          <span className="field__label">Motor de rodaje</span>
          <span className="spacer" />
          {statusBadge()}
        </div>

        <div className="stack" style={{ gap: 6 }}>
          {models.map((model) => (
            <ModelCard
              key={model.id}
              spec={model}
              active={model.id === shootModel}
              disabled={status !== "disconnected"}
              onSelect={() => onModelChange(model.id)}
            />
          ))}
        </div>

        {!capabilities?.reactor_configured ? (
          <div className="callout callout--warn">
            Falta <code>REACTOR_API_KEY</code>. Defínela en tu entorno y pulsa «↻ Claves».
          </div>
        ) : null}

        <div className="divider" />

        <div className="row">
          <span className="field__label">Plan de secuencia</span>
          <span className="spacer" />
          <button className="btn btn--sm btn--ghost" type="button" onClick={() => void loadPlan()}>
            ↻ Recalcular
          </button>
        </div>

        {planError ? <div className="callout callout--warn">{planError}</div> : null}

        {plan ? (
          <div className="kv">
            <span className="kv__k">Escenas</span>
            <span className="kv__v">{plan.scene_count}</span>
            <span className="kv__k">Vídeo</span>
            <span className="kv__v">{plan.total_video_seconds.toFixed(2)} s</span>
            <span className="kv__k">Coste est.</span>
            <span className="kv__v" style={{ color: "var(--amber-bright)" }}>
              {plan.estimated_usd !== null ? `$${plan.estimated_usd.toFixed(4)}` : "—"}
            </span>
            <span className="kv__k">Tarifa</span>
            <span className="kv__v">
              {plan.rate_usd_per_sec !== null ? `$${plan.rate_usd_per_sec.toFixed(4)}/s` : "—"}
            </span>
          </div>
        ) : null}

        {/* Rodaje por lotes (recomendado: no factura tiempo ocioso y guarda el MP4 de inmediato) */}
        <div className="callout callout--info">
          <strong style={{ color: "var(--text-primary)" }}>Rodaje por lotes (recomendado)</strong>
          <span>
            Abre una sesión efímera, genera y guarda el MP4 automáticamente en cada escena y cierra al instante.
          </span>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={batchConfirmed}
              onChange={(event) => setBatchConfirmed(event.target.checked)}
            />
            Confirmo el coste del rodaje por lotes
          </label>
          <button
            className="btn btn--primary"
            type="button"
            disabled={busy || !batchConfirmed || !plan || !capabilities?.reactor_configured}
            onClick={() => {
              setBatchConfirmed(false);
              void run(async () => {
                const result = await api.shootBatch(shootModel, true);
                await refresh();
                const firstTake = result.takes[0]?.id;
                if (firstTake) onTakeCaptured?.(firstTake);
                setNotice(
                  `Rodaje por lotes: ${result.takes.length} toma(s) guardadas en ${result.ready_seconds.toFixed(1)}s READY.`,
                );
                await loadPlan();
              });
            }}
          >
            ▣ Rodar plan por lotes
          </button>
        </div>

        <div className="divider" />

        {/* Sesión en vivo por WebRTC */}
        <span className="field__label">Sesión en vivo · monitor WebRTC</span>
        <div className="row">
          <button
            className="btn btn--primary"
            type="button"
            style={{ flex: 1 }}
            disabled={status !== "disconnected" || !capabilities?.reactor_configured}
            onClick={() => void run(connectSession)}
          >
            Conectar sesión
          </button>
          <button
            className="btn btn--danger"
            type="button"
            disabled={status === "disconnected"}
            onClick={() => void run(() => disconnect())}
          >
            Desconectar
          </button>
        </div>

        {status === "ready" && !recorderReady ? (
          <div className="callout callout--warn">
            Adjuntando el grabador del backend a la sesión… espera un momento antes de pulsar «Rodar en vivo» para que
            el MP4 se guarde automáticamente.
          </div>
        ) : null}

        <label className="checkbox">
          <input type="checkbox" checked={confirmShoot} onChange={(event) => setConfirmShoot(event.target.checked)} />
          Confirmo el coste del rodaje en vivo
        </label>

        <div className="row" style={{ flexWrap: "wrap" }}>
          <button
            className="btn btn--live"
            type="button"
            disabled={!canShoot || !confirmShoot || !plan}
            onClick={() => {
              setConfirmShoot(false);
              void startShoot();
            }}
          >
            ● Rodar en vivo
          </button>
          <button className="btn" type="button" disabled={!progress.running} onClick={abort}>
            Interrumpir
          </button>
          <button
            className="btn btn--sm"
            type="button"
            disabled={busy || !session?.attached || !scene}
            title="Guarda los últimos segundos ya generados de la escena activa como MP4"
            onClick={() =>
              scene &&
              void run(async () => {
                const result = await api.captureTake(scene.id, scene.duration, true);
                await refresh();
                if (result.take?.id) onTakeCaptured?.(result.take.id);
                setNotice(`Toma guardada para «${result.take.scene_title}».`);
                await loadPlan();
              })
            }
          >
            Capturar
          </button>
        </div>

        {progress.running || progress.phase !== "en espera" ? (
          <div className="kv">
            <span className="kv__k">Fase</span>
            <span className="kv__v">{progress.phase}</span>
            <span className="kv__k">Escena</span>
            <span className="kv__v">
              {progress.sceneIndex}/{progress.sceneCount} · {progress.sceneTitle}
            </span>
            {progress.chunksTotal ? (
              <>
                <span className="kv__k">Chunks</span>
                <span className="kv__v">
                  {progress.chunksDone}/{progress.chunksTotal}
                </span>
              </>
            ) : null}
            <span className="kv__k">Tomas</span>
            <span className="kv__v">{progress.takesDone}</span>
          </div>
        ) : null}

        {progress.log.length > 0 ? (
          <div className="assistant-block" style={{ maxHeight: 110, fontSize: 10.5 }}>
            {progress.log.slice(-12).join("\n")}
          </div>
        ) : null}

        {stats ? (
          <div className="kv">
            <span className="kv__k">Enlace</span>
            <span className="kv__v">
              {stats.candidateType ?? "—"} · RTT {stats.rtt != null ? `${Math.round(stats.rtt)}ms` : "—"}
            </span>
            <span className="kv__k">Vídeo</span>
            <span className="kv__v">
              {stats.framesPerSecond != null ? `${stats.framesPerSecond.toFixed(1)} fps` : "—"}
            </span>
          </div>
        ) : null}

        <div className="divider" />

        {/* Sesiones abiertas en la cuenta */}
        <div className="row">
          <span className="field__label">
            Sesiones abiertas en cuenta{liveSessions ? ` · ${liveSessions.length}` : ""}
          </span>
          <span className="spacer" />
          <button className="btn btn--sm btn--ghost" type="button" onClick={() => void run(loadLiveSessions)}>
            ↻ Consultar
          </button>
        </div>

        {liveSessionsError ? (
          <span className="hint" style={{ color: "var(--amber-bright)" }}>
            {liveSessionsError}
          </span>
        ) : liveSessions === null ? (
          <span className="hint">Consultando…</span>
        ) : liveSessions.length === 0 ? (
          <span className="hint" style={{ color: "var(--emerald)" }}>
            Sin sesiones abiertas en tu cuenta.
          </span>
        ) : (
          <div className="stack" style={{ gap: 5 }}>
            {liveSessions.map((item) => (
              <div className="row" key={item.session_id} style={{ gap: 6 }}>
                <span className="badge mono">{item.session_id.slice(0, 8)}</span>
                <span
                  className="counter"
                  style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
                >
                  {item.model.split("/")[1] ?? item.model} · {item.state}
                </span>
                <button
                  className="btn btn--sm btn--danger"
                  type="button"
                  onClick={() =>
                    void run(async () => {
                      await api.terminateReactorSession(item.session_id, item.model);
                      await loadLiveSessions();
                    }, "Sesión terminada.")
                  }
                >
                  Cerrar
                </button>
              </div>
            ))}
          </div>
        )}
        {capacityError ? (
          <span className="hint" style={{ color: "var(--amber-bright)" }}>
            Reactor rechazó la conexión por capacidad. Cierra sesiones abiertas o reintenta en unos segundos.
          </span>
        ) : null}
      </div>

      {session?.attached ? (
        <div className="panel__foot">
          <button
            className="btn btn--sm btn--danger"
            type="button"
            style={{ width: "100%" }}
            onClick={() => {
              setError(null);
              void run(() => api.sessionTerminate(), "Sesión terminada por el backend.");
            }}
          >
            ⏻ Terminar sesión (parar facturación)
          </button>
        </div>
      ) : null}
    </div>
  );
}
