/** Lista de tomas capturadas: reproducir, descargar MP4, asignar/añadir a línea de tiempo, extraer frame y eliminar. */

import { useState } from "react";
import type { Scene, Take } from "../types";
import { api, fileToDataUri, takeDownloadUrl, takeVideoUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  takes: Take[];
  scenes: Scene[];
  activeTakeId: string | null;
  onSelect: (id: string | null) => void;
  onSelectScene?: (sceneId: string) => void;
}

const STATUS_CLASS: Record<string, string> = {
  completed: "badge--ok",
  capturing: "badge--warn",
  generating: "badge--warn",
  queued: "",
  failed: "badge--error",
  cancelled: "badge--error",
};

const STATUS_LABEL: Record<string, string> = {
  completed: "Lista",
  capturing: "Capturando",
  generating: "Generando",
  queued: "En cola",
  failed: "Fallida",
  cancelled: "Cancelada",
};

function safeDownloadName(take: Take): string {
  const cleanTitle = take.scene_title.replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_|_$/g, "") || "toma";
  return `${cleanTitle}_${take.id.slice(0, 8)}.mp4`;
}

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

export function TakeList({ takes, scenes, activeTakeId, onSelect, onSelectScene }: Props) {
  const { run, refresh, busy } = useStudio();
  const [assignTargets, setAssignTargets] = useState<Record<string, string>>({});

  const ordered = [...takes].reverse();
  const readyCount = takes.filter((take) => take.has_video && take.status === "completed").length;
  const deadTakes = takes.filter((take) => !take.has_video);

  const removeTake = async (take: Take) => {
    await run(async () => {
      await api.deleteTake(take.id);
      if (activeTakeId === take.id) onSelect(null);
      await refresh();
    }, "Toma eliminada.");
  };

  const cleanupWithoutVideo = async () => {
    if (deadTakes.length === 0) return;
    await run(async () => {
      for (const take of deadTakes) {
        try {
          await api.deleteTake(take.id);
          if (activeTakeId === take.id) onSelect(null);
        } catch {
          // Ignora tomas activas en curso si las hubiera.
        }
      }
      await refresh();
    }, "Tomas sin vídeo eliminadas.");
  };

  const addTakeAsNewScene = async (take: Take) => {
    await run(async () => {
      const created = await api.createScene(`${take.scene_title} · Clip`);
      await api.assignTake(take.id, created.scene.id);
      await refresh();
      onSelectScene?.(created.scene.id);
    }, "Toma agregada como nueva escena en la línea de tiempo.");
  };

  return (
    <div className="inspector-pane stack" style={{ gap: 10 }}>
      <div className="row" style={{ gap: 6 }}>
        <span className="badge badge--ok mono">{readyCount} con vídeo</span>
        <span className="badge mono">{takes.length} total</span>
        <span className="spacer" />
        {deadTakes.length > 0 ? (
          <button
            className="btn btn--sm btn--ghost btn--danger"
            type="button"
            disabled={busy}
            title="Elimina del historial todas las tomas que no tienen archivo MP4"
            onClick={() => void cleanupWithoutVideo()}
          >
            Limpiar vacías ({deadTakes.length})
          </button>
        ) : null}
      </div>

      {ordered.length === 0 ? (
        <div className="empty">Todavía no hay tomas capturadas. Rueda una escena para ver tus clips aquí.</div>
      ) : null}

      <div className="take-list">
        {ordered.map((take) => {
          const isActive = take.id === activeTakeId;
          const assignTarget = assignTargets[take.id] ?? "";
          return (
            <article key={take.id} className={`take-card${isActive ? " take-card--active" : ""}`}>
              <div className="take-card__head">
                <div className="take-card__title" title={take.scene_title}>
                  {take.scene_title}
                </div>
                <span className={`badge ${STATUS_CLASS[take.status] ?? ""}`}>
                  {STATUS_LABEL[take.status] ?? take.status}
                </span>
              </div>

              <div className="take-card__meta">
                <span>{take.model_label}</span>
                <span>·</span>
                <span>{Number(take.duration).toFixed(2)}s</span>
                <span>·</span>
                <span>{take.resolution}</span>
                {take.usd_spent != null ? (
                  <>
                    <span>·</span>
                    <span className="take-card__cost">${take.usd_spent.toFixed(4)}</span>
                  </>
                ) : null}
                {!take.supports_audio ? (
                  <>
                    <span>·</span>
                    <span>mudo</span>
                  </>
                ) : null}
                {!take.has_video ? (
                  <>
                    <span>·</span>
                    <span>sin MP4</span>
                  </>
                ) : null}
              </div>

              {take.error ? <div className="take-card__error">{take.error}</div> : null}

              <div className="take-card__actions">
                <button
                  className={`btn btn--sm ${isActive ? "btn--primary" : ""}`}
                  type="button"
                  disabled={!take.has_video}
                  title="Ver y reproducir esta toma en el monitor integrado"
                  onClick={() => onSelect(take.id)}
                >
                  ▶ Ver
                </button>
                {take.has_video ? (
                  <a
                    className="btn btn--sm btn--primary"
                    href={takeDownloadUrl(take.id)}
                    download={safeDownloadName(take)}
                    style={{ textDecoration: "none" }}
                    title="Descargar archivo MP4"
                  >
                    ⬇ MP4
                  </a>
                ) : null}
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  disabled={!take.has_video || busy}
                  title="Extraer un fotograma a la bóveda (a la mitad de la toma)"
                  onClick={() =>
                    void run(async () => {
                      const dataUri = await extractKeyframe(take, Number(take.duration) / 2);
                      await api.addReference({
                        data_uri: dataUri,
                        label: `Keyframe · ${take.scene_title}`,
                        kind: "video_keyframe",
                        source_name: take.video_filename ?? take.id,
                        timestamp_sec: Number((Number(take.duration) / 2).toFixed(2)),
                      });
                      await refresh();
                    }, "Fotograma guardado en la bóveda.")
                  }
                >
                  ⛶ Frame
                </button>
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  disabled={!take.has_video}
                  title="Abrir MP4 en el reproductor del sistema"
                  onClick={() => void run(() => api.openTake(take.id))}
                >
                  ⧉
                </button>
                <span className="spacer" />
                <button
                  className="btn btn--sm btn--ghost btn--danger"
                  type="button"
                  disabled={busy}
                  title="Eliminar toma (y su MP4 local si existe)"
                  onClick={() => void removeTake(take)}
                >
                  🗑
                </button>
              </div>

              {take.has_video ? (
                <div className="row" style={{ gap: 5, marginTop: 4, flexWrap: "wrap" }}>
                  <select
                    className="select"
                    style={{ flex: "1 1 130px", fontSize: 11, padding: "4px 7px" }}
                    value={assignTarget}
                    onChange={(event) =>
                      setAssignTargets((prev) => ({ ...prev, [take.id]: event.target.value }))
                    }
                  >
                    <option value="">Asignar a escena en timeline…</option>
                    {scenes.map((scene) => (
                      <option key={scene.id} value={scene.id}>
                        {scene.title}
                        {scene.id === take.scene_id ? " (actual)" : ""}
                      </option>
                    ))}
                  </select>
                  <button
                    className="btn btn--sm"
                    type="button"
                    disabled={!assignTarget || busy}
                    onClick={() =>
                      void run(async () => {
                        await api.assignTake(take.id, assignTarget);
                        setAssignTargets((prev) => ({ ...prev, [take.id]: "" }));
                        await refresh();
                        onSelectScene?.(assignTarget);
                      }, "Toma asignada en la línea de tiempo.")
                    }
                  >
                    Asignar
                  </button>
                  <button
                    className="btn btn--sm btn--ghost"
                    type="button"
                    disabled={busy}
                    title="Crea una escena nueva en la línea de tiempo y le vincula esta toma"
                    onClick={() => void addTakeAsNewScene(take)}
                  >
                    + Escena
                  </button>
                </div>
              ) : null}
            </article>
          );
        })}
      </div>
    </div>
  );
}
