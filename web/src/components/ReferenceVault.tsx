/** Bóveda de referencias visuales y de audio, con extracción distribuida de vídeo y roles de keyframe. */

import { useRef, useState } from "react";
import type { Scene } from "../types";
import { api, fileToDataUri, referenceFileUrl } from "../api";
import { CollapseButton, useCollapsed } from "./collapse";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
  onSwitchToOmni?: () => void;
}

const FRAME_PRESETS = [3, 5, 8] as const;
const MAX_FRAME_WIDTH = 1280;

function seek(video: HTMLVideoElement, time: number): Promise<void> {
  if (Math.abs(video.currentTime - time) < 0.005 && video.readyState >= 2) {
    return Promise.resolve();
  }
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      video.removeEventListener("seeked", onSeeked);
      reject(new Error("El vídeo no respondió al buscar el fotograma."));
    }, 10000);
    function onSeeked() {
      window.clearTimeout(timer);
      video.removeEventListener("seeked", onSeeked);
      resolve();
    }
    video.addEventListener("seeked", onSeeked);
    video.currentTime = time;
  });
}

function formatTime(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m > 0 ? `${m}:${s.toFixed(1).padStart(4, "0")}` : `${s.toFixed(1)}s`;
}

/** Extrae `frameCount` fotogramas distribuidos a lo largo de TODA la duración del vídeo. */
async function extractDistributedFrames(
  file: File,
  frameCount: number,
): Promise<Array<{ dataUri: string; at: number; width: number; height: number }>> {
  const url = URL.createObjectURL(file);
  const video = document.createElement("video");
  video.muted = true;
  video.playsInline = true;
  video.preload = "auto";
  video.src = url;
  try {
    await new Promise<void>((resolve, reject) => {
      video.onloadedmetadata = () => resolve();
      video.onerror = () => reject(new Error(`No se pudo decodificar «${file.name}».`));
    });
    if (!video.videoWidth || !video.videoHeight || !Number.isFinite(video.duration) || video.duration <= 0) {
      throw new Error(`«${file.name}» no tiene vídeo ni duración utilizables.`);
    }

    const duration = video.duration;
    // Evita los extremos negros (0% / 100%) en vídeos > 1s muestreando entre 5% y 95%.
    const start = duration > 1.0 ? duration * 0.05 : 0;
    const end = duration > 1.0 ? duration * 0.95 : Math.max(0, duration - 0.05);
    const span = Math.max(0, end - start);

    const canvas = document.createElement("canvas");
    const scale = Math.min(1, MAX_FRAME_WIDTH / video.videoWidth);
    canvas.width = Math.max(2, Math.round(video.videoWidth * scale));
    canvas.height = Math.max(2, Math.round(video.videoHeight * scale));
    const context = canvas.getContext("2d");
    if (!context) throw new Error("El navegador no dejó crear el lienzo de extracción.");

    const count = Math.max(1, frameCount);
    const frames: Array<{ dataUri: string; at: number; width: number; height: number }> = [];
    for (let index = 0; index < count; index += 1) {
      const ratio = count === 1 ? 0.5 : index / (count - 1);
      const at = Math.min(Math.max(0, start + span * ratio), Math.max(0, duration - 0.04));
      await seek(video, at);
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const dataUri = canvas.toDataURL("image/jpeg", 0.92);
      frames.push({ dataUri, at, width: canvas.width, height: canvas.height });
    }
    return frames;
  } finally {
    video.removeAttribute("src");
    video.load();
    URL.revokeObjectURL(url);
  }
}

export function ReferenceVault({ scene, onSwitchToOmni }: Props) {
  const { state, capabilities, run, refresh, setNotice } = useStudio();
  const imageInput = useRef<HTMLInputElement | null>(null);
  const audioInput = useRef<HTMLInputElement | null>(null);
  const videoInput = useRef<HTMLInputElement | null>(null);
  const [frameCount, setFrameCount] = useState<number>(5);
  const [extracting, setExtracting] = useState(false);
  const [collapsed, toggleCollapsed] = useCollapsed();

  const references = state?.references ?? [];
  const spec = capabilities?.models.find((model) => model.id === (scene?.model ?? ""));
  const supportsReferences = Boolean(spec?.supports_references);
  const maxRefs = spec?.max_references ?? 0;
  const maxAudio = spec?.max_audio_references ?? 0;

  const upload = async (files: FileList | null, kind: "image" | "audio") => {
    if (!files || files.length === 0) return;
    await run(async () => {
      for (const file of Array.from(files)) {
        const dataUri = await fileToDataUri(file);
        await api.addReference({
          data_uri: dataUri,
          label: file.name.replace(/\.[^.]+$/, ""),
          kind: kind === "audio" ? "audio" : "image",
          source_name: file.name,
        });
      }
      await refresh();
    }, "Referencias añadidas a la bóveda.");
  };

  const uploadVideo = async (files: File[]) => {
    if (files.length === 0) return;
    setExtracting(true);
    try {
      await run(async () => {
        let total = 0;
        for (const file of Array.from(files)) {
          const frames = await extractDistributedFrames(file, frameCount);
          const base = file.name.replace(/\.[^.]+$/, "");
          for (const [index, frame] of frames.entries()) {
            await api.addReference({
              data_uri: frame.dataUri,
              label: `${base} · f${index + 1} @ ${formatTime(frame.at)}`,
              kind: "video_keyframe",
              source_name: file.name,
              timestamp_sec: Number(frame.at.toFixed(2)),
              width: frame.width,
              height: frame.height,
            });
            total += 1;
          }
        }
        await refresh();
        setNotice(`${total} fotograma(s) distribuidos extraídos de todo el vídeo.`);
      });
    } finally {
      setExtracting(false);
    }
  };

  const toggle = async (refId: string, field: "reference_ids" | "audio_reference_ids", limit: number) => {
    if (!scene) return;
    if (limit === 0) {
      setNotice("Cambia el motor de la escena a FastH3-Omni para vincular referencias.");
      return;
    }
    const current = scene[field] ?? [];
    const next = current.includes(refId) ? current.filter((id) => id !== refId) : [...current, refId];
    if (next.length > limit) {
      setNotice(`El motor actual admite como máximo ${limit} referencia(s) de ese tipo.`);
      return;
    }
    await run(async () => {
      await api.updateScene(scene.id, { [field]: next });
      await refresh();
    });
  };

  const setKeyframe = async (refId: string | null, field: "first_frame_id" | "last_frame_id") => {
    if (!scene) return;
    await run(async () => {
      await api.updateScene(scene.id, { [field]: refId });
      await refresh();
    });
  };

  return (
    <section
      className={`panel${collapsed ? " panel--collapsed" : ""}`}
      style={{ flex: collapsed ? "0 0 auto" : "1.15 1 0", minHeight: 0 }}
    >
      <div className="panel__head">
        <span className="panel__title">Bóveda</span>
        <span className="badge mono">{references.length}</span>
        <span className="spacer" />
        <CollapseButton collapsed={collapsed} onToggle={toggleCollapsed} />
      </div>

      <input
        ref={imageInput}
        type="file"
        accept="image/jpeg,image/png,image/webp"
        multiple
        className="hidden"
        onChange={(event) => {
          void upload(event.target.files, "image");
          event.target.value = "";
        }}
      />
      <input
        ref={audioInput}
        type="file"
        accept="audio/wav,audio/mpeg,audio/mp4,audio/aac,audio/ogg,audio/flac,audio/webm"
        multiple
        className="hidden"
        onChange={(event) => {
          void upload(event.target.files, "audio");
          event.target.value = "";
        }}
      />
      <input
        ref={videoInput}
        type="file"
        accept="video/mp4,video/webm,video/quicktime,video/x-m4v,video/x-msvideo"
        multiple
        className="hidden"
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          event.target.value = "";
          void uploadVideo(files);
        }}
      />

      <div className="panel__body scroll-y stack" style={{ gap: 8 }}>
        <div className="row" style={{ gap: 5 }}>
          <button
            className="btn btn--sm btn--ghost"
            type="button"
            style={{ flex: 1 }}
            onClick={() => imageInput.current?.click()}
          >
            + Img
          </button>
          <button
            className="btn btn--sm btn--ghost"
            type="button"
            style={{ flex: 1 }}
            onClick={() => audioInput.current?.click()}
          >
            + Audio
          </button>
          <button
            className="btn btn--sm btn--primary"
            type="button"
            style={{ flex: 1.35 }}
            disabled={extracting}
            title={`Extraer ${frameCount} fotogramas distribuidos a lo largo de todo el vídeo`}
            onClick={() => videoInput.current?.click()}
          >
            {extracting ? "Extrayendo…" : `+ Vídeo (${frameCount}f)`}
          </button>
        </div>
        <div className="row" style={{ gap: 6 }}>
          <span className="hint" style={{ flex: 1 }}>
            Muestreo vídeo (5%–95% total):
          </span>
          <div className="seg" style={{ width: 112 }}>
            {FRAME_PRESETS.map((n) => (
              <button
                key={n}
                type="button"
                className={`seg__btn${frameCount === n ? " seg__btn--on" : ""}`}
                onClick={() => setFrameCount(n)}
                title={`Extraer ${n} fotogramas repartidos por todo el vídeo`}
              >
                {n}f
              </button>
            ))}
          </div>
        </div>

        {!supportsReferences ? (
          <div className="callout callout--warn">
            <span>
              <strong>{spec?.label ?? "Este motor"}</strong> no acepta referencias (solo texto).
            </span>
            {onSwitchToOmni ? (
              <button className="btn btn--sm btn--primary" type="button" onClick={onSwitchToOmni}>
                Usar FastH3-Omni
              </button>
            ) : null}
          </div>
        ) : (
          <div className="hint">
            Haz clic para vincular a la escena (<code>Picture N</code> / <code>Audio N</code>). Máx. {maxRefs} img ·{" "}
            {maxAudio} audio.
          </div>
        )}

        {references.length === 0 ? (
          <div className="empty">
            Bóveda vacía. Sube imágenes, audio o un vídeo para muestrear keyframes de toda su duración.
          </div>
        ) : null}

        <div className="vault">
          {references.map((reference) => {
            const isImage = reference.media === "image";
            const selectedList = scene ? (isImage ? scene.reference_ids : scene.audio_reference_ids) : [];
            const selectedIndex = selectedList.indexOf(reference.id);
            const selected = selectedIndex >= 0;
            const isFirst = scene?.first_frame_id === reference.id;
            const isLast = scene?.last_frame_id === reference.id;

            return (
              <div
                key={reference.id}
                className={`vault__item${selected ? " vault__item--selected" : ""}`}
                onClick={() =>
                  void toggle(
                    reference.id,
                    isImage ? "reference_ids" : "audio_reference_ids",
                    isImage ? maxRefs : maxAudio,
                  )
                }
                role="button"
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    void toggle(
                      reference.id,
                      isImage ? "reference_ids" : "audio_reference_ids",
                      isImage ? maxRefs : maxAudio,
                    );
                  }
                }}
                title={`${reference.label} · ${reference.mime} · ${(reference.size_bytes / 1024).toFixed(0)} KB`}
              >
                {isImage ? (
                  <img className="vault__thumb" src={referenceFileUrl(reference.id)} alt={reference.label} />
                ) : (
                  <div className="vault__audio">♪</div>
                )}
                {selected ? (
                  <span className="vault__pill">
                    {isImage ? `Pic ${selectedIndex + 1}` : `Aud ${selectedIndex + 1}`}
                  </span>
                ) : null}
                <div className="vault__label">
                  {(isFirst ? "1º · " : "") + (isLast ? "ÚLT · " : "") + reference.label}
                </div>
                {isImage && spec?.supports_keyframes ? (
                  <div className="row" style={{ gap: 2, padding: "0 3px 4px" }}>
                    <button
                      className={`btn btn--sm ${isFirst ? "btn--primary" : "btn--ghost"}`}
                      type="button"
                      style={{ flex: 1, padding: "1px 2px", fontSize: 9.5 }}
                      onClick={(event) => {
                        event.stopPropagation();
                        void setKeyframe(isFirst ? null : reference.id, "first_frame_id");
                      }}
                    >
                      1º
                    </button>
                    <button
                      className={`btn btn--sm ${isLast ? "btn--primary" : "btn--ghost"}`}
                      type="button"
                      style={{ flex: 1, padding: "1px 2px", fontSize: 9.5 }}
                      onClick={(event) => {
                        event.stopPropagation();
                        void setKeyframe(isLast ? null : reference.id, "last_frame_id");
                      }}
                    >
                      ÚLT
                    </button>
                  </div>
                ) : null}
                <button
                  className="vault__remove"
                  type="button"
                  title="Eliminar de la bóveda"
                  onClick={(event) => {
                    event.stopPropagation();
                    void run(async () => {
                      await api.deleteReference(reference.id);
                      await refresh();
                    }, "Referencia eliminada.");
                  }}
                >
                  ✕
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
