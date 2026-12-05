/** Bóveda de referencias visuales y de audio, con roles de keyframe por escena. */

import { useRef } from "react";
import type { Scene } from "../types";
import { api, fileToDataUri, referenceFileUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
}

export function ReferenceVault({ scene }: Props) {
  const { state, capabilities, run, refresh, setNotice } = useStudio();
  const imageInput = useRef<HTMLInputElement | null>(null);
  const audioInput = useRef<HTMLInputElement | null>(null);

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

  const toggle = async (refId: string, field: "reference_ids" | "audio_reference_ids", limit: number) => {
    if (!scene) return;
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
    <section className="panel" style={{ flex: "0 1 auto", maxHeight: "40%" }}>
      <div className="panel__head">
        <span className="panel__title">Bóveda · {references.length}</span>
        <span className="spacer" />
        <button className="btn btn--sm" type="button" onClick={() => imageInput.current?.click()}>
          + Imagen
        </button>
        <button className="btn btn--sm" type="button" onClick={() => audioInput.current?.click()}>
          + Audio
        </button>
      </div>

      <input
        ref={imageInput}
        type="file"
        accept="image/jpeg,image/png,image/webp"
        multiple
        className="hidden"
        onChange={(event) => void upload(event.target.files, "image")}
      />
      <input
        ref={audioInput}
        type="file"
        accept="audio/wav,audio/mpeg,audio/mp4,audio/aac,audio/ogg,audio/flac,audio/webm"
        multiple
        className="hidden"
        onChange={(event) => void upload(event.target.files, "audio")}
      />

      <div className="panel__body scroll-y">
        {!supportsReferences ? (
          <div className="hint" style={{ color: "var(--amber)", marginBottom: 6 }}>
            {spec?.label ?? "El motor activo"} no acepta referencias: la generación es solo desde texto.
          </div>
        ) : (
          <div className="hint" style={{ marginBottom: 6 }}>
            Pulsa para asignar a la escena activa. Máximo {maxRefs} imágenes y {maxAudio} audios.
            Nómbralas en el prompt como <code>Picture N</code> / <code>Audio N</code>.
          </div>
        )}

        {references.length === 0 ? <div className="empty">Bóveda vacía.</div> : null}

        <div className="vault">
          {references.map((reference) => {
            const isImage = reference.media === "image";
            const selected = scene
              ? (isImage ? scene.reference_ids : scene.audio_reference_ids).includes(reference.id)
              : false;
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
                <div className="vault__label">
                  {(isFirst ? "1er frame · " : "") + (isLast ? "últ frame · " : "") + reference.label}
                </div>
                {isImage && spec?.supports_keyframes ? (
                  <div className="row" style={{ gap: 2, padding: "0 3px 3px" }}>
                    <button
                      className="btn btn--sm btn--ghost"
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
                      className="btn btn--sm btn--ghost"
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
                    });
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
