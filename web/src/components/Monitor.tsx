/** Monitor cinematográfico: vídeo en vivo por WebRTC o toma MP4 por HTTP Range. */

import { useEffect, useMemo, useRef, useState } from "react";
import { ReactorView, useReactor } from "@reactor-team/js-sdk";
import type { Scene, Take } from "../types";
import { api, takeVideoUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  scenes: Scene[];
  takes: Take[];
  activeTakeId: string | null;
  onActiveTakeChange: (id: string | null) => void;
  shootModel: string;
}

const SPEEDS = [0.5, 0.75, 1, 1.5, 2];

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

function isVertical(resolution: string | undefined): boolean {
  if (!resolution) return false;
  const [width, height] = resolution.split("x").map(Number);
  return Number(height) > Number(width);
}

export function Monitor({ scenes, takes, activeTakeId, onActiveTakeChange, shootModel }: Props) {
  const { run } = useStudio();
  const { status, tracks } = useReactor((state) => ({
    status: state.status,
    tracks: state.tracks,
  }));
  const [mode, setMode] = useState<"live" | "take">("take");
  const [loop, setLoop] = useState(true);
  const [speed, setSpeed] = useState(1);
  const [muted, setMuted] = useState(true);
  const [showGrid, setShowGrid] = useState(true);
  const videoRef = useRef<HTMLVideoElement | null>(null);

  const live = status === "ready" || status === "connecting" || status === "waiting";
  const hasLiveTracks = Object.keys(tracks ?? {}).length > 0;
  const showLive = mode === "live" && live;

  const playableTakes = useMemo(
    () => takes.filter((take) => take.has_video && take.status === "completed"),
    [takes],
  );
  const activeTake = useMemo(
    () => playableTakes.find((take) => take.id === activeTakeId) ?? null,
    [playableTakes, activeTakeId],
  );

  const resolution = activeTake?.resolution ?? scenes[0]?.resolution;
  const vertical = isVertical(resolution);
  const supportsAudio = shootModel === "reactor/fast-h3-omni";

  // Al entrar en vivo, el monitor cambia solo: es lo que el operador quiere ver.
  useEffect(() => {
    if (status === "ready" && hasLiveTracks) setMode("live");
  }, [status, hasLiveTracks]);

  useEffect(() => {
    if (videoRef.current) {
      videoRef.current.playbackRate = speed;
      videoRef.current.loop = loop;
      videoRef.current.muted = muted;
    }
  }, [speed, loop, muted, activeTakeId, mode]);

  return (
    <section className="panel" style={{ flex: "1 1 auto" }}>
      <div className="panel__head">
        <span className="panel__title">Monitor cinematográfico</span>
        <div className="seg" style={{ width: 150 }}>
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
        {showLive ? (
          <span className="badge badge--error">
            <span className="dot dot--live" /> REC · {shootModel.split("/")[1]}
          </span>
        ) : (
          <span className="badge mono">{resolution ?? "—"}</span>
        )}
      </div>

      <div className="panel__body" style={{ display: "flex", justifyContent: "center" }}>
        <div className={`monitor${vertical ? " monitor--vertical" : ""}`}>
          {showLive ? (
            <ReactorView
              track="main_video"
              audioTrack={supportsAudio ? "main_audio" : undefined}
              muted={muted}
              videoObjectFit="contain"
            />
          ) : activeTake ? (
            // El MP4 se sirve por HTTP Range desde outputs/; el moov va al principio
            // del archivo, así que el navegador puede buscar sin descargarlo entero.
            <video
              ref={videoRef}
              key={activeTake.id}
              src={takeVideoUrl(activeTake.id)}
              controls
              playsInline
              loop={loop}
              muted={muted}
            />
          ) : (
            <div className="monitor__empty">
              <span>Sin señal</span>
              <span style={{ textTransform: "none", fontSize: 11 }}>
                Conecta una sesión o captura una toma
              </span>
            </div>
          )}
          {showGrid ? <SafeAreaGrid /> : null}
          <div className="monitor__hud">
            <span className="badge mono">{vertical ? "9:16" : "16:9"}</span>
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
          <input type="checkbox" checked={loop} onChange={(event) => setLoop(event.target.checked)} />
          Bucle
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={muted} onChange={(event) => setMuted(event.target.checked)} />
          Silencio
        </label>
        <span className="counter">Velocidad</span>
        <div className="seg" style={{ width: 190 }}>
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
          style={{ width: 230 }}
          value={activeTake?.id ?? ""}
          onChange={(event) => {
            setMode("take");
            onActiveTakeChange(event.target.value || null);
          }}
        >
          <option value="">— seleccionar toma —</option>
          {playableTakes.map((take) => (
            <option key={take.id} value={take.id}>
              {take.scene_title} · {Number(take.duration).toFixed(2)}s ·{" "}
              {take.created_at?.slice(11, 19) ?? ""}
            </option>
          ))}
        </select>
        <button
          className="btn btn--sm"
          type="button"
          disabled={!activeTake}
          onClick={() => activeTake && void run(() => api.openTake(activeTake.id))}
        >
          Abrir en el sistema
        </button>
      </div>
    </section>
  );
}
