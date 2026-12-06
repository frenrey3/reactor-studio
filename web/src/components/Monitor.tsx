/** Monitor cinematográfico: vídeo en vivo por WebRTC, toma MP4 descargable o reproducción secuencial. */

import { useEffect, useMemo, useRef, useState } from "react";
import { ReactorView, useReactor } from "@reactor-team/js-sdk";
import type { Scene, Take } from "../types";
import { api, takeDownloadUrl, takeVideoUrl } from "../api";
import { CollapseButton, useCollapsed } from "./collapse";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
  takes: Take[];
  activeTakeId: string | null;
  onActiveTakeChange: (id: string | null) => void;
  shootModel: string;
  sequencePlaying?: boolean;
  onVideoEnded?: () => void;
}

const SPEEDS = [0.5, 0.75, 1, 1.5, 2];
const COMMON_ASPECTS = [
  { label: "16:9", ratio: 16 / 9 },
  { label: "1:1", ratio: 1 },
  { label: "9:16", ratio: 9 / 16 },
  { label: "4:3", ratio: 4 / 3 },
];

/** Retícula óptica: tercios, área segura de acción (93 %) y de títulos (80 %). */
function SafeAreaGrid() {
  return (
    <svg className="monitor__grid" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
      <line x1="33.33" y1="0" x2="33.33" y2="100" />
      <line x1="66.66" y1="0" x2="66.66" y2="100" />
      <line x1="0" y1="33.33" x2="100" y2="33.33" />
      <line x1="0" y1="66.66" x2="100" y2="66.66" />
      <rect x="3.5" y="3.5" width="93" height="93" />
      <rect x="10" y="10" width="80" height="80" />
    </svg>
  );
}

function aspectLabel(resolution: string | undefined): string {
  if (!resolution) return "—";
  const [width, height] = resolution.split("x").map(Number);
  if (!width || !height) return resolution;
  const ratio = width / height;
  const closest = COMMON_ASPECTS.reduce((best, aspect) =>
    Math.abs(aspect.ratio - ratio) < Math.abs(best.ratio - ratio) ? aspect : best,
  );
  return Math.abs(closest.ratio - ratio) < 0.06 ? closest.label : `${width}:${height}`;
}

function safeDownloadName(take: Take): string {
  const cleanTitle = take.scene_title.replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_|_$/g, "") || "toma";
  return `${cleanTitle}_${take.id.slice(0, 8)}.mp4`;
}

export function Monitor({
  scene,
  takes,
  activeTakeId,
  onActiveTakeChange,
  shootModel,
  sequencePlaying = false,
  onVideoEnded,
}: Props) {
  const { run, setNotice } = useStudio();
  const { status, tracks } = useReactor((state) => ({
    status: state.status,
    tracks: state.tracks,
  }));
  const [mode, setMode] = useState<"live" | "take">("take");
  const [loop, setLoop] = useState(true);
  const [speed, setSpeed] = useState(1);
  const [muted, setMuted] = useState(false);
  const [showGrid, setShowGrid] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const monitorRef = useRef<HTMLDivElement | null>(null);
  const [collapsed, toggleCollapsed] = useCollapsed();

  const live = status === "ready" || status === "connecting" || status === "waiting";
  const hasLiveTracks = Object.keys(tracks ?? {}).length > 0;
  const showLive = mode === "live" && live && !sequencePlaying;

  const playableTakes = useMemo(
    () => takes.filter((take) => take.has_video && take.status === "completed"),
    [takes],
  );
  const activeTake = useMemo(
    () => playableTakes.find((take) => take.id === activeTakeId) ?? null,
    [playableTakes, activeTakeId],
  );

  const resolution = activeTake?.resolution ?? scene?.resolution;
  const aspectText = aspectLabel(resolution);
  const supportsAudio = shootModel === "reactor/fast-h3-omni";
  const effectiveLoop = sequencePlaying ? false : loop;

  const expandMonitor = () => {
    const monitor = monitorRef.current;
    if (!monitor?.requestFullscreen) {
      setNotice("Este navegador no permite ampliar el monitor a pantalla completa.");
      return;
    }
    void monitor.requestFullscreen().catch(() => {
      setNotice("No se pudo ampliar el monitor a pantalla completa.");
    });
  };

  useEffect(() => {
    if (status === "ready" && hasLiveTracks && !sequencePlaying) setMode("live");
  }, [status, hasLiveTracks, sequencePlaying]);

  useEffect(() => {
    if (activeTakeId || sequencePlaying) setMode("take");
  }, [activeTakeId, sequencePlaying]);

  useEffect(() => {
    if (videoRef.current) {
      videoRef.current.playbackRate = speed;
      videoRef.current.loop = effectiveLoop;
      videoRef.current.muted = muted;
    }
  }, [speed, effectiveLoop, muted, activeTakeId, mode]);

  return (
    <section
      className={`panel${collapsed ? " panel--collapsed" : ""}`}
      style={{ flex: collapsed ? "0 0 auto" : "1 1 auto" }}
    >
      <div className="panel__head">
        <span className="panel__title">Monitor</span>
        <div className="seg" style={{ width: 146 }}>
          <button
            type="button"
            className={`seg__btn${mode === "live" ? " seg__btn--on" : ""}`}
            onClick={() => setMode("live")}
            disabled={!live}
          >
            EN VIVO
          </button>
          <button
            type="button"
            className={`seg__btn${mode === "take" ? " seg__btn--on" : ""}`}
            onClick={() => setMode("take")}
          >
            TOMA
          </button>
        </div>
        <span className="spacer" />
        {sequencePlaying ? (
          <span className="badge badge--ok">▶ SECUENCIA</span>
        ) : showLive ? (
          <span className="badge badge--error">
            <span className="dot dot--live" /> REC · {shootModel.split("/")[1]}
          </span>
        ) : (
          <span className="badge mono">{resolution ?? "—"}</span>
        )}
        <CollapseButton collapsed={collapsed} onToggle={toggleCollapsed} />
      </div>

      <div className="monitor-stage">
        <div ref={monitorRef} className="monitor">
          {showLive ? (
            <ReactorView
              track="main_video"
              audioTrack={supportsAudio ? "main_audio" : undefined}
              muted={muted}
              videoObjectFit="contain"
            />
          ) : activeTake ? (
            <video
              ref={videoRef}
              key={activeTake.id}
              src={takeVideoUrl(activeTake.id)}
              controls
              autoPlay
              playsInline
              loop={effectiveLoop}
              muted={muted}
              onEnded={() => onVideoEnded?.()}
            />
          ) : (
            <div className="monitor__empty">
              <span>Sin señal</span>
              <span style={{ textTransform: "none", fontSize: 11.5 }}>
                Rueda una escena o selecciona una toma para previsualizar
              </span>
            </div>
          )}
          {showGrid ? <SafeAreaGrid /> : null}
          <div className="monitor__hud">
            <span className="badge mono">{aspectText}</span>
            {activeTake && !showLive ? (
              <span className="badge mono">
                {activeTake.scene_title} · {Number(activeTake.duration).toFixed(2)}s
              </span>
            ) : null}
          </div>
        </div>
      </div>

      <div className="monitor__controls">
        <label className="checkbox">
          <input type="checkbox" checked={showGrid} onChange={(event) => setShowGrid(event.target.checked)} />
          Retícula
        </label>
        <label className="checkbox">
          <input
            type="checkbox"
            checked={loop}
            disabled={sequencePlaying}
            onChange={(event) => setLoop(event.target.checked)}
          />
          Bucle
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={muted} onChange={(event) => setMuted(event.target.checked)} />
          Silencio
        </label>
        <div className="seg" style={{ width: 176 }}>
          {SPEEDS.map((value) => (
            <button
              key={value}
              type="button"
              className={`seg__btn${speed === value ? " seg__btn--on" : ""}`}
              onClick={() => setSpeed(value)}
            >
              {value}x
            </button>
          ))}
        </div>
        <span className="spacer" />
        <select
          className="select"
          style={{ width: 196, padding: "4px 8px", fontSize: 11.5 }}
          value={activeTake?.id ?? ""}
          onChange={(event) => {
            setMode("take");
            onActiveTakeChange(event.target.value || null);
          }}
        >
          <option value="">— seleccionar toma —</option>
          {playableTakes.map((take) => (
            <option key={take.id} value={take.id}>
              {take.scene_title} · {Number(take.duration).toFixed(2)}s · {take.created_at?.slice(11, 19) ?? ""}
            </option>
          ))}
        </select>
        {activeTake ? (
          <a
            className="btn btn--sm btn--primary"
            href={takeDownloadUrl(activeTake.id)}
            download={safeDownloadName(activeTake)}
            style={{ textDecoration: "none" }}
            title="Descargar MP4 al ordenador"
          >
            ⬇ MP4
          </a>
        ) : (
          <button className="btn btn--sm" type="button" disabled>
            ⬇ MP4
          </button>
        )}
        <button
          className="btn btn--sm btn--ghost"
          type="button"
          disabled={!activeTake && !showLive}
          onClick={expandMonitor}
          title="Pantalla completa"
        >
          ⛶
        </button>
        <button
          className="btn btn--sm btn--ghost"
          type="button"
          disabled={!activeTake}
          onClick={() => activeTake && void run(() => api.openTake(activeTake.id))}
          title="Abrir en el reproductor del sistema"
        >
          ⧉
        </button>
      </div>
    </section>
  );
}
