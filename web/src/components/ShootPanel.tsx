/** Consola de rodaje: rack de motores, conexión, plan con coste y captura. */

import { useCallback, useEffect, useState } from "react";
import { useReactor, useStats } from "@reactor-team/js-sdk";
import type { ModelSpec, Scene, ShootPlan } from "../types";
import { api } from "../api";
import { useStudio } from "../store";
import { useShoot } from "../useShoot";

interface Props {
  shootModel: string;
  onModelChange: (model: string) => void;
  scene: Scene | null;
}

function ModelCard({
  spec,
  active,
  onSelect,
}: {
  spec: ModelSpec;
  active: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      className={`btn${active ? " btn--primary" : ""}`}
      style={{ flexDirection: "column", alignItems: "flex-start", gap: 2, padding: "6px 9px", width: "100%" }}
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
        {spec.resolutions.join(" · ")} @ {spec.fps}fps
        {spec.supports_audio ? " · audio" : " · mudo"}
        {spec.supports_references ? ` · ≤${spec.max_references} refs` : " · sin refs"}
      </span>
    </button>
  );
}

export function ShootPanel({ shootModel, onModelChange, scene }: Props) {
  const { capabilities, session, run, setNotice, setError } = useStudio();
  const { status, connect, disconnect } = useReactor((state) => ({
    status: state.status,
    connect: state.connect,
    disconnect: state.disconnect,
  }));
  const stats = useStats();
  const { progress, startShoot, abort, canShoot } = useShoot(shootModel);
  const [plan, setPlan] = useState<ShootPlan | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [confirmShoot, setConfirmShoot] = useState(false);

  const models = capabilities?.models ?? [];
  const spec = models.find((model) => model.id === shootModel) ?? models[0];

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
  }, [loadPlan]);

  const statusBadge = () => {
    if (status === "ready") return <span className="badge badge--error"><span className="dot dot--live" />READY · FACTURANDO</span>;
    if (status === "connecting") return <span className="badge badge--warn"><span className="dot dot--warn" />CONECTANDO</span>;
    if (status === "waiting") return <span className="badge badge--warn"><span className="dot dot--warn" />ESPERANDO GPU</span>;
    return <span className="badge">DESCONECTADO</span>;
  };

  return (
    <section className="panel" style={{ flex: "0 0 auto" }}>
      <div className="panel__head">
        <span className="panel__title">Consola de rodaje</span>
        {spec ? <span className="badge">{spec.label}</span> : null}
        <span className="spacer" />
        {statusBadge()}
      </div>

      <div className="panel__body stack">
        <div className="stack" style={{ gap: 5 }}>
          <span className="field__label">Rack de motores</span>
          {models.map((model) => (
            <ModelCard
              key={model.id}
              spec={model}
              active={model.id === shootModel}
              onSelect={() => onModelChange(model.id)}
            />
          ))}
        </div>

        <div className="row">
          <button
            className="btn btn--primary"
            type="button"
            disabled={status !== "disconnected" || !capabilities?.reactor_configured}
            onClick={() => void run(() => connect())}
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
          <span className="spacer" />
          <button className="btn btn--sm btn--ghost" type="button" onClick={() => void loadPlan()}>
            ↻ Plan
          </button>
        </div>

        {!capabilities?.reactor_configured ? (
          <div className="hint" style={{ color: "var(--amber)" }}>
            Falta <code>REACTOR_API_KEY</code>. Defínela en tu entorno y pulsa «Recargar claves».
          </div>
        ) : null}

        <div className="divider" />

        {planError ? (
          <div className="hint" style={{ color: "var(--amber)" }}>
            {planError}
          </div>
        ) : null}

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
            {plan.run_seconds ? (
              <>
                <span className="kv__k">Run máx.</span>
                <span className="kv__v">{plan.run_seconds}s por arranque</span>
              </>
            ) : null}
          </div>
        ) : null}

        <label className="checkbox">
          <input type="checkbox" checked={confirmShoot} onChange={(event) => setConfirmShoot(event.target.checked)} />
          Confirmo el coste de este rodaje
        </label>

        <div className="row">
          <button
            className="btn btn--live"
            type="button"
            disabled={!canShoot || !confirmShoot || !plan}
            onClick={() => {
              setConfirmShoot(false);
              void startShoot();
            }}
          >
            ● Rodar secuencia
          </button>
          <button className="btn" type="button" disabled={!progress.running} onClick={abort}>
            Interrumpir
          </button>
          <span className="spacer" />
          <button
            className="btn btn--sm"
            type="button"
            disabled={!session?.attached || !scene}
            title="Captura los últimos N segundos de la sesión como toma de la escena activa"
            onClick={() =>
              scene &&
              void run(async () => {
                const result = await api.captureTake(scene.id, scene.duration, true);
                setNotice(`Toma capturada para «${result.take.scene_title}».`);
                await loadPlan();
              }, "Toma capturada.")
            }
          >
            Capturar escena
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
              {stats.candidateType ?? "—"} · RTT {stats.rtt != null ? `${Math.round(stats.rtt)}ms` : "—"} ·
              jitter {stats.jitter != null ? `${(stats.jitter * 1000).toFixed(0)}ms` : "—"}
            </span>
            <span className="kv__k">Vídeo</span>
            <span className="kv__v">
              {stats.framesPerSecond != null ? `${stats.framesPerSecond.toFixed(1)} fps` : "—"} · pérdida{" "}
              {stats.packetLossRatio != null ? `${(stats.packetLossRatio * 100).toFixed(2)}%` : "—"}
            </span>
            <span className="kv__k">Bitrate</span>
            <span className="kv__v">
              {stats.incomingBitrate != null ? `${(stats.incomingBitrate / 1_000_000).toFixed(2)} Mb/s` : "—"}
              {stats.connectionTimings
                ? ` · arranque ${(stats.connectionTimings.totalMs / 1000).toFixed(1)}s`
                : ""}
            </span>
          </div>
        ) : null}

        {session?.attached && session.idle_limit_seconds ? (
          <div className="hint">
            Guardián activo: la sesión se termina a los {session.idle_limit_seconds}s sin latido o al
            alcanzar ${session.cost.ceiling_usd.toFixed(2)}.
            {session.connection?.candidate_type === "relay"
              ? " Enlace por relay TURN: la latencia puede subir."
              : ""}
          </div>
        ) : null}
      </div>

      <div className="panel__foot">
        <button
          className="btn btn--sm btn--danger"
          type="button"
          disabled={!session?.attached}
          onClick={() => {
            setError(null);
            void run(() => api.sessionTerminate(), "Sesión terminada por el backend.");
          }}
        >
          ⏻ Terminar sesión (parar facturación)
        </button>
      </div>
    </section>
  );
}
