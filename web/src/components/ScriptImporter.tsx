/** Importador de guiones multi-formato (.txt, .md, .fountain, .srt) con vista previa. */

import { useState } from "react";
import type { ScriptPreview } from "../types";
import { api } from "../api";
import { useStudio } from "../store";

interface Props {
  model: string;
  onClose: () => void;
  onImported: (firstSceneId: string | null) => void;
}

export function ScriptImporter({ model, onClose, onImported }: Props) {
  const { capabilities, run, refresh } = useStudio();
  const [filename, setFilename] = useState("guion.txt");
  const [content, setContent] = useState("");
  const [target, setTarget] = useState<"scenes" | "bible" | "both">("scenes");
  const [importModel, setImportModel] = useState(model);
  const [replaceEmpty, setReplaceEmpty] = useState(true);
  const [preview, setPreview] = useState<ScriptPreview | null>(null);

  const readFile = (file: File | undefined) => {
    if (!file) return;
    setFilename(file.name);
    const reader = new FileReader();
    reader.onload = () => setContent(String(reader.result ?? ""));
    reader.readAsText(file, "utf-8");
  };

  const doPreview = async () => {
    const result = await run(() => api.previewScript(filename, content, importModel));
    if (result) setPreview(result);
  };

  const doImport = async () => {
    const result = await run(async () => {
      const imported = await api.importScript({
        filename,
        content,
        target,
        model: importModel,
        replace_empty_scene: replaceEmpty,
      });
      await refresh();
      return imported;
    });
    if (result) onImported(result.imported_scenes[0]?.id ?? null);
  };

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="modal" onClick={(event) => event.stopPropagation()}>
        <div className="modal__head">
          <span className="modal__title">Importar guion</span>
          <span className="badge">.txt · .md · .fountain · .srt</span>
          <span className="spacer" />
          <button className="btn btn--sm btn--ghost" type="button" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="modal__body">
          <div className="row">
            <label className="btn btn--sm" style={{ cursor: "pointer" }}>
              Seleccionar archivo
              <input
                type="file"
                accept=".txt,.md,.fountain,.srt,text/plain"
                className="hidden"
                onChange={(event) => readFile(event.target.files?.[0])}
              />
            </label>
            <input
              className="input"
              style={{ flex: "1 1 auto" }}
              value={filename}
              onChange={(event) => setFilename(event.target.value)}
            />
          </div>

          <div className="field">
            <div className="row">
              <span className="field__label">Contenido</span>
              <span className="spacer" />
              <span className="counter">{content.length} caracteres</span>
            </div>
            <textarea
              className="textarea"
              rows={10}
              value={content}
              placeholder="Pega aquí el guion o el desglose, o selecciona un archivo."
              onChange={(event) => setContent(event.target.value)}
            />
          </div>

          <div className="rack">
            <div className="field">
              <span className="field__label">Destino</span>
              <select
                className="select"
                value={target}
                onChange={(event) => setTarget(event.target.value as "scenes" | "bible" | "both")}
              >
                <option value="scenes">Solo escenas</option>
                <option value="bible">Solo biblia</option>
                <option value="both">Escenas + biblia</option>
              </select>
            </div>
            <div className="field">
              <span className="field__label">Motor de las escenas</span>
              <select className="select" value={importModel} onChange={(event) => setImportModel(event.target.value)}>
                {capabilities?.models.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <label className="checkbox">
            <input
              type="checkbox"
              checked={replaceEmpty}
              onChange={(event) => setReplaceEmpty(event.target.checked)}
            />
            Reemplazar la escena vacía inicial
          </label>

          <div className="row">
            <button className="btn" type="button" disabled={!content.trim()} onClick={() => void doPreview()}>
              Previsualizar
            </button>
            <span className="spacer" />
            <button
              className="btn btn--primary"
              type="button"
              disabled={!content.trim()}
              onClick={() => void doImport()}
            >
              Importar
            </button>
          </div>

          {preview ? (
            <>
              <div className="divider" />
              <span className="field__label">
                {preview.scene_count} escena(s) detectadas · formato {preview.format}
              </span>
              <div className="assistant-block" style={{ maxHeight: 220 }}>
                {preview.scenes
                  .map((item, index) => `${index + 1}. ${item.title} — ${item.duration}s\n   ${item.prompt.slice(0, 160)}`)
                  .join("\n")}
              </div>
              {preview.bible_excerpt ? (
                <>
                  <span className="field__label">Extracto para la biblia</span>
                  <div className="assistant-block" style={{ maxHeight: 110 }}>
                    {preview.bible_excerpt}
                  </div>
                </>
              ) : null}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );
}
