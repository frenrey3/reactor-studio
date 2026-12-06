/** Línea de tiempo NLE: bloques proporcionales, clic para reproducir toma, secuencia y reordenación. */

import { useMemo, useState } from "react";
import type { Scene, Take } from "../types";
import { api } from "../api";
import { CollapseButton, useCollapsed } from "./collapse";
import { useStudio } from "../store";

interface Props {
  scenes: Scene[];
  takes: Take[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onPlayTake?: (takeId: string) => void;
  sequencePlaying?: boolean;
  playableSequenceCount?: number;
  onToggleSequence?: () => void;
}

const FPS = 24;
const PIXELS_PER_SECOND = 26;

/** HH:MM:SS:FF a 24 fps, igual que el monitor de un NLE. */
export function toTimecode(totalSeconds: number, fps: number = FPS): string {
  const safe = Math.max(0, totalSeconds);
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  const seconds = Math.floor(safe % 60);
  const frames = Math.round((safe - Math.floor(safe)) * fps);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}:${pad(frames)}`;
}

export function Timeline({
  scenes,
  takes,
  selectedId,
  onSelect,
  onPlayTake,
  sequencePlaying = false,
  playableSequenceCount = 0,
  onToggleSequence,
}: Props) {
  const { run, refresh } = useStudio();
  const [collapsed, toggleCollapsed] = useCollapsed();
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [overId, setOverId] = useState<string | null>(null);

  const totalSeconds = useMemo(
    () => scenes.reduce((total, scene) => total + Number(scene.duration || 0), 0),
    [scenes],
  );

  const takesByScene = useMemo(() => {
    const map = new Map<string, Take[]>();
    for (const take of takes) {
      const list = map.get(take.scene_id) ?? [];
      list.push(take);
      map.set(take.scene_id, list);
    }
    return map;
  }, [takes]);

  const reorder = async (sourceId: string, targetId: string) => {
    if (sourceId === targetId) return;
    const ids = scenes.map((scene) => scene.id);
    const from = ids.indexOf(sourceId);
    const to = ids.indexOf(targetId);
    if (from < 0 || to < 0) return;
    ids.splice(to, 0, ...ids.splice(from, 1));
    await run(async () => {
      await api.reorderScenes(ids);
      await refresh();
    });
  };

  return (
    <section className={`panel${collapsed ? " panel--collapsed" : ""}`} style={{ flex: "0 0 auto" }}>
      <div className="panel__head">
        <span className="panel__title">Línea de tiempo</span>
        <span className="badge mono">{scenes.length} bloque(s)</span>
        {onToggleSequence ? (
          <button
            className={`btn btn--sm ${sequencePlaying ? "btn--live" : "btn--primary"}`}
            type="button"
            disabled={playableSequenceCount === 0 && !sequencePlaying}
            title={
              playableSequenceCount > 0
                ? `Reproducir en orden las ${playableSequenceCount} escena(s) con toma MP4`
                : "Todavía no hay escenas con toma MP4 para reproducir en secuencia"
            }
            onClick={onToggleSequence}
          >
            {sequencePlaying ? "■ Detener secuencia" : `▶ Secuencia (${playableSequenceCount})`}
          </button>
        ) : null}
        <span className="spacer" />
        <span className="timeline__timecode">{toTimecode(totalSeconds)}</span>
        <span className="counter mono">@ {FPS} fps</span>
        <CollapseButton collapsed={collapsed} onToggle={toggleCollapsed} />
      </div>
      <div className="timeline">
        <div className="timeline__ruler">
          <span>00:00</span>
          <span>{toTimecode(totalSeconds / 2).slice(0, 5)}</span>
          <span>{toTimecode(totalSeconds).slice(0, 5)}</span>
        </div>
        <div className="timeline__track">
          {scenes.map((scene, index) => {
            const width = Math.max(96, Number(scene.duration || 0) * PIXELS_PER_SECOND);
            const sceneTakes = takesByScene.get(scene.id) ?? [];
            const playable = sceneTakes.filter((take) => take.has_video && take.status === "completed");
            const latestPlayable = playable[playable.length - 1] ?? null;
            const classes = [
              "timeline__block",
              scene.id === selectedId ? "timeline__block--active" : "",
              draggingId === scene.id ? "timeline__block--dragging" : "",
              playable.length > 0 ? "timeline__block--has-take" : "",
            ]
              .filter(Boolean)
              .join(" ");
            return (
              <div
                key={scene.id}
                className={classes}
                style={{ width }}
                draggable
                onDragStart={() => setDraggingId(scene.id)}
                onDragEnd={() => {
                  setDraggingId(null);
                  setOverId(null);
                }}
                onDragOver={(event) => {
                  event.preventDefault();
                  setOverId(scene.id);
                }}
                onDrop={(event) => {
                  event.preventDefault();
                  if (draggingId) void reorder(draggingId, scene.id);
                  setDraggingId(null);
                  setOverId(null);
                }}
                onClick={() => {
                  onSelect(scene.id);
                  if (latestPlayable) onPlayTake?.(latestPlayable.id);
                }}
                role="button"
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    onSelect(scene.id);
                    if (latestPlayable) onPlayTake?.(latestPlayable.id);
                  }
                }}
                title={
                  overId === scene.id && draggingId && draggingId !== scene.id
                    ? "Soltar para reordenar"
                    : latestPlayable
                      ? `${scene.title} · clic para reproducir su toma MP4`
                      : `${scene.title} · ${scene.duration}s (sin toma MP4)`
                }
              >
                <div className="timeline__block-title">
                  {String(index + 1).padStart(2, "0")} · {scene.title}
                </div>
                <div className="timeline__block-meta">
                  {Number(scene.duration).toFixed(scene.duration % 1 === 0 ? 0 : 3)}s · {scene.model.split("/")[1]}
                </div>
                <div className="timeline__block-meta" style={playable.length > 0 ? { color: "var(--emerald)" } : undefined}>
                  {playable.length > 0 ? `▶ ${playable.length} toma(s)` : "sin toma"}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
