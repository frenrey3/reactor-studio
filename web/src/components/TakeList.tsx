/** Lista de tomas capturadas: reproducir, reasignar, abrir, extraer frame y borrar. */

import { useState } from "react";
import type { Scene, Take } from "../types";
import { api, fileToDataUri, takeVideoUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  takes: Take[];
  scenes: Scene[];
  activeTakeId: string | null;
  onSelect: (id: string | null) => void;
}

const STATUS_CLASS: Record<string, string> = {
  completed: "badge--ok",
  capturing: "badge--warn",
  generating: "badge--warn",
  queued: "",
  failed: "badge--error",
  cancelled: "badge--error",
};

/** Extrae un fotograma de una toma ya capturada y lo guarda en la bóveda. */
async function extractKeyframe(take: Take, atSeconds: number): Promise<string> {
  const video = document.createElement("video");
  video.crossOrigin = "same-origin";
  video.muted = true;
  video.preload = "auto";
  video.src = takeVideoUrl(take.id);

  await new Promise<void>((resolve, reject) => {
    video.onloadeddata = () => resolve();
    video.onerror = () => reject(new Error("No se pudo cargar la toma para extraer el fotograma."));
  });

  video.currentTime = Math.max(0, Math.min(atSeconds, video.duration || atSeconds));
  await new Promise<void>((resolve, reject) => {
    video.onseeked = () => resolve();
    video.onerror = () => reject(new Error("No se pudo buscar el fotograma."));
  });

  const canvas = document.createElement("canvas");
  canvas.width = video.videoWidth || 1280;
  canvas.height = video.videoHeight || 704;
  const context = canvas.getContext("2d");
  if (!context) throw new Error("El navegador no permite dibujar el fotograma.");
  context.drawImage(video, 0, 0, canvas.width, canvas.height);

  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.92));
  if (!blob) throw new Error("No se pudo codificar el fotograma.");
  video.src = "";
  return fileToDataUri(blob);
}

export function TakeList({ takes, scenes, activeTakeId, onSelect }: Props) {
  const { run, refresh } = useStudio();
  const [assignTarget, setAssignTarget] = useState<string>("");

  const ordered = [...takes].reverse();

  return (
    <section className="panel" style={{ flex: "0 1 auto", maxHeight: "34%" }}>
      <div className="panel__head">
        <span className="panel__title">Tomas · {takes.length}</span>
        <span className="spacer" />
        <span className="badge mono">
          {takes.filter((take) => take.status === "completed").length} listas
        </span>
      </div>
      <div className="panel__body scroll-y">
        {ordered.length === 0 ? (
          <div className="empty">Todavía no hay tomas capturadas.</div>
        ) : null}
        <div className="take-list">
          {ordered.map((take) => (
            <div
              key={take.id}
              className="take"
              style={take.id === activeTakeId ? { borderColor: "var(--amber-border)" } : undefined}
            >
              <div style={{ minWidth: 0 }}>
                <div className="take__title">{take.scene_title}</div>
                <div className="take__meta">
                  {take.model_label} · {Number(take.duration).toFixed(2)}s · {take.resolution}
                  {take.usd_spent != null ? ` · acum. $${take.usd_spent.toFixed(4)}` : ""}
                  {take.ready_seconds != null ? ` · ${take.ready_seconds}s READY` : ""}
                  {!take.supports_audio ? " · mudo" : ""}
                </div>
                {take.error ? <div className="take__meta" style={{ color: "var(--crimson)" }}>{take.error}</div> : null}
              </div>
              <div className="row" style={{ gap: 3, flexWrap: "wrap", justifyContent: "flex-end" }}>
                <span className={`badge ${STATUS_CLASS[take.status] ?? ""}`}>{take.status}</span>
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  disabled={!take.has_video}
                  onClick={() => onSelect(take.id)}
                >
                  ▶
                </button>
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  disabled={!take.has_video}
                  title="Extraer un fotograma a la bóveda (a la mitad de la toma)"
                  onClick={() =>
                    void run(async () => {
                      const dataUri = await extractKeyframe(take, Number(take.duration) / 2);
                      await api.addReference({
                        data_uri: dataUri,
                        label: `Keyframe · ${take.scene_title}`,
                        kind: "video_keyframe",
                        source_name: take.video_filename ?? take.id,
                        timestamp_sec: Number(take.duration) / 2,
                      });
                      await refresh();
                    }, "Fotograma guardado en la bóveda.")
                  }
                >
                  ⛶
                </button>
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  disabled={!take.has_video}
                  onClick={() => void run(() => api.openTake(take.id))}
                >
                  ⧉
                </button>
                <button
                  className="btn btn--sm btn--ghost btn--danger"
                  type="button"
                  disabled={!take.has_video}
                  title="Borrar el MP4 conservando el registro de la toma"
                  onClick={() =>
                    void run(async () => {
                      await api.deleteTakeVideo(take.id);
                      if (activeTakeId === take.id) onSelect(null);
                      await refresh();
                    })
                  }
                >
                  🗑
                </button>
              </div>
              <div className="row" style={{ gridColumn: "1 / -1", gap: 4 }}>
                <select
                  className="select"
                  style={{ flex: "1 1 auto", fontSize: 10.5 }}
                  value={assignTarget}
                  onChange={(event) => setAssignTarget(event.target.value)}
                >
                  <option value="">Mover toma a…</option>
                  {scenes.map((scene) => (
                    <option key={scene.id} value={scene.id}>
                      {scene.title}
                    </option>
                  ))}
                </select>
                <button
                  className="btn btn--sm"
                  type="button"
                  disabled={!assignTarget || !take.has_video}
                  onClick={() =>
                    void run(async () => {
                      await api.assignTake(take.id, assignTarget);
                      setAssignTarget("");
                      await refresh();
                    }, "Toma reasignada.")
                  }
                >
                  Asignar
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
