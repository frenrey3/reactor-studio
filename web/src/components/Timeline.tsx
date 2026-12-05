/** Línea de tiempo NLE: bloques proporcionales, reordenación por arrastre y timecode. */

import { useMemo, useState } from "react";
import type { Scene, Take } from "../types";
import { api } from "../api";
import { useStudio } from "../store";

interface Props {
  scenes: Scene[];
  takes: Take[];
  selectedId: string | null;
  onSelect: (id: string) => void;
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

export function Timeline({ scenes, takes, selectedId, onSelect }: Props) {
  const { run, refresh } = useStudio();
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
    <section className="panel" style={{ flex: "0 0 auto" }}>
      <div className="panel__head">
        <span className="panel__title">Línea de tiempo</span>
        <span className="badge mono">{scenes.length} bloque(s)</span>
        <span className="spacer" />
        <span className="timeline__timecode">{toTimecode(totalSeconds)}</span>
        <span className="counter mono">@ {FPS} fps</span>
      </div>
      <div className="timeline">
        <div className="timeline__ruler">
          <span>00:00</span>
          <span>{toTimecode(totalSeconds / 2).slice(0, 5)}</span>
          <span>{toTimecode(totalSeconds).slice(0, 5)}</span>
        </div>
        <div className="timeline__track">
          {scenes.map((scene, index) => {
            const width = Math.max(46, Number(scene.duration || 0) * PIXELS_PER_SECOND);
            const sceneTakes = takesByScene.get(scene.id) ?? [];
            const completed = sceneTakes.filter((take) => take.status === "completed").length;
            const classes = [
              "timeline__block",
              scene.id === selectedId ? "timeline__block--active" : "",
              draggingId === scene.id ? "timeline__block--dragging" : "",
              completed > 0 ? "timeline__block--has-take" : "",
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
                onClick={() => onSelect(scene.id)}
                role="button"
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key === "Enter") onSelect(scene.id);
                }}
                title={
                  overId === scene.id && draggingId && draggingId !== scene.id
                    ? "Soltar para reordenar"
                    : `${scene.title} · ${scene.duration}s`
                }
              >
                <div className="timeline__block-title">
                  {String(index + 1).padStart(2, "0")} · {scene.title}
                </div>
                <div className="timeline__block-meta">
                  {Number(scene.duration).toFixed(scene.duration % 1 === 0 ? 0 : 3)}s ·{" "}
                  {scene.model.split("/")[1]}
                </div>
                <div className="timeline__block-meta">
                  {completed > 0 ? `${completed} toma(s) ✓` : scene.cut === "hard" ? "corte duro" : ""}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
