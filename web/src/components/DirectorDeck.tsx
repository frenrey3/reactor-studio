/** Consola de dirección: prompt cinematográfico, rack de parámetros, biblia y presets plegables. */

import { useEffect, useMemo, useState } from "react";
import type { Scene } from "../types";
import { api } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
  model: string;
  onModelChange?: (model: string) => void;
  onOpenAssistant?: () => void;
}

function formatDuration(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

export function DirectorDeck({ scene, model, onModelChange, onOpenAssistant }: Props) {
  const { state, capabilities, run, refresh, setNotice } = useStudio();

  const spec = useMemo(
    () => capabilities?.models.find((item) => item.id === (scene?.model ?? model)),
    [capabilities, scene?.model, model],
  );
  const maxPrompt = capabilities?.limits.max_prompt_chars ?? 5000;
  const maxBible = capabilities?.limits.max_bible_chars ?? 8000;
  const stateBible = state?.character_bible ?? "";
  const [bible, setBible] = useState(stateBible);
  const [presetsOpen, setPresetsOpen] = useState(false);
  const [bibleOpen, setBibleOpen] = useState(false);

  useEffect(() => {
    setBible(stateBible);
  }, [stateBible]);

  if (!scene) {
    return <div className="empty">Selecciona una escena en el panel izquierdo.</div>;
  }

  const patch = (body: Record<string, unknown>) =>
    run(async () => {
      const result = await api.updateScene(scene.id, body);
      if (result.notice) setNotice(result.notice);
      await refresh();
    });

  const promptLength = scene.prompt.length;
  const overLimit = promptLength > maxPrompt;

  const appendSnippet = (snippet: string) => {
    const separator = scene.prompt.trim() ? " " : "";
    const next = `${scene.prompt}${separator}${snippet}`.slice(0, maxPrompt);
    void patch({ prompt: next });
  };

  return (
    <div className="inspector-pane stack" style={{ gap: 12 }}>
      <div className="field">
        <span className="field__label">Título de la escena</span>
        <input
          className="input"
          value={scene.title}
          maxLength={160}
          onChange={(event) => void patch({ title: event.target.value })}
        />
      </div>

      <div className="field">
        <div className="row">
          <span className="field__label">Prompt cinematográfico</span>
          <span className="spacer" />
          <span className={`counter${overLimit ? " counter--over" : ""}`}>
            {promptLength} / {maxPrompt}
          </span>
          {onOpenAssistant ? (
            <button className="btn btn--sm btn--accent" type="button" onClick={onOpenAssistant}>
              ✦ Mejorar
            </button>
          ) : null}
        </div>
        <textarea
          className="textarea"
          rows={7}
          value={scene.prompt}
          placeholder="Describe cámara, sujeto, acción, luz y atmósfera (en inglés suele dar mejor resultado)…"
          onChange={(event) => void patch({ prompt: event.target.value })}
        />
        {spec?.supports_references ? (
          <span className="hint">
            Referencias vinculadas: <strong>{scene.reference_ids.length}</strong> img ·{" "}
            <strong>{scene.audio_reference_ids.length}</strong> audio. Nómbralas como <code>Picture 1</code>,{" "}
            <code>Picture 2</code>…
          </span>
        ) : (
          <span className="hint" style={{ color: "var(--amber-bright)" }}>
            {spec?.label} es solo texto (sin referencias). No uses etiquetas <code>Picture N</code>.
          </span>
        )}
      </div>

      <div className="divider" />

      <div className="field">
        <span className="field__label">Motor de generación</span>
        <select
          className="select"
          value={scene.model}
          onChange={(event) => {
            const nextModel = event.target.value;
            onModelChange?.(nextModel);
            void patch({ model: nextModel });
          }}
        >
          {capabilities?.models.map((item) => (
            <option key={item.id} value={item.id}>
              {item.label} — ${item.usd_per_sec.toFixed(4)}/s
            </option>
          ))}
        </select>
      </div>

      <div className="field">
        <span className="field__label">Relación de aspecto · resolución</span>
        <div className="aspect-options" role="group" aria-label="Relación de aspecto">
          {(spec?.resolutions ?? []).map((resolution) => {
            const label = spec?.resolution_labels?.[resolution] ?? resolution;
            const [aspect, ...details] = label.split(" · ");
            return (
              <button
                key={resolution}
                type="button"
                className={`aspect-option${scene.resolution === resolution ? " aspect-option--active" : ""}`}
                aria-pressed={scene.resolution === resolution}
                title={details.join(" · ") || resolution}
                disabled={!spec?.supports_canvas && (spec?.resolutions.length ?? 0) <= 1}
                onClick={() => void patch({ resolution })}
              >
                <strong>{aspect}</strong>
                <span>{resolution}</span>
              </button>
            );
          })}
        </div>
        {spec?.supports_canvas ? (
          <span className="hint">9:16 TikTok/Reels · 16:9 cine/YouTube · 1:1 feed · 4:3 clásico.</span>
        ) : (
          <span className="hint">Este motor solo genera 16:9 fijo (1280×704).</span>
        )}
      </div>

      <div className="field">
        <span className="field__label">
          Duración {spec?.duration_semantics === "stream_window" ? "(ventana de stream)" : "(duración del clip)"}
        </span>
        <div className="seg" style={{ flexWrap: "wrap" }}>
          {(spec?.durations ?? []).map((value) => (
            <button
              key={value}
              type="button"
              className={`seg__btn${scene.duration === value ? " seg__btn--on" : ""}`}
              onClick={() => void patch({ duration: value })}
            >
              {formatDuration(value)}s
            </button>
          ))}
        </div>
      </div>

      <div className="rack">
        {spec?.supports_audio ? (
          <label className="checkbox">
            <input
              type="checkbox"
              checked={scene.generate_audio}
              onChange={(event) => void patch({ generate_audio: event.target.checked })}
            />
            Generar audio nativo
          </label>
        ) : (
          <span className="hint">Motor mudo (sin audio)</span>
        )}

        <div className="field">
          <span className="field__label">Semilla</span>
          <input
            className="input input--mono"
            type="number"
            min={0}
            placeholder="aleatoria"
            value={scene.seed ?? ""}
            onChange={(event) =>
              void patch({ seed: event.target.value === "" ? null : Number(event.target.value) })
            }
          />
        </div>
      </div>

      {spec && !spec.supports_continuation ? (
        <div className="field">
          <span className="field__label">Tipo de corte hacia esta escena</span>
          <div className="seg">
            <button
              type="button"
              className={`seg__btn${scene.cut === "soft" ? " seg__btn--on" : ""}`}
              onClick={() => void patch({ cut: "soft" })}
            >
              Blando (set_shot)
            </button>
            <button
              type="button"
              className={`seg__btn${scene.cut === "hard" ? " seg__btn--on" : ""}`}
              onClick={() => void patch({ cut: "hard" })}
            >
              Duro (scene_cut)
            </button>
          </div>
        </div>
      ) : null}

      {spec?.supports_continuation ? (
        <div className="field">
          <span className="field__label">Continuidad con el clip anterior</span>
          <div className="seg">
            {(["none", "latent", "frame"] as const).map((value) => (
              <button
                key={value}
                type="button"
                className={`seg__btn${scene.continuation === value ? " seg__btn--on" : ""}`}
                onClick={() => void patch({ continuation: value })}
              >
                {value}
              </button>
            ))}
          </div>
        </div>
      ) : null}

      <div className="divider" />

      {/* Chips cinematográficos plegables */}
      <div className="field">
        <button
          className="btn btn--sm btn--ghost"
          type="button"
          style={{ justifyContent: "space-between", width: "100%" }}
          onClick={() => setPresetsOpen((v) => !v)}
        >
          <span>Chips de dirección (cámara, óptica, luz)</span>
          <span>{presetsOpen ? "▾" : "▸"}</span>
        </button>
        {presetsOpen ? (
          <div className="stack" style={{ gap: 6, marginTop: 4 }}>
            {capabilities?.presets.map((group) => (
              <div key={group.category}>
                <div className="chip-group__label">{group.category}</div>
                <div className="chips">
                  {group.items.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      className="chip"
                      title={item.snippet}
                      onClick={() => appendSnippet(item.snippet)}
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      {/* Biblia de continuidad plegable */}
      <div className="field">
        <button
          className="btn btn--sm btn--ghost"
          type="button"
          style={{ justifyContent: "space-between", width: "100%" }}
          onClick={() => setBibleOpen((v) => !v)}
        >
          <span>Biblia de continuidad ({bible.length} / {maxBible})</span>
          <span>{bibleOpen ? "▾" : "▸"}</span>
        </button>
        {bibleOpen ? (
          <div className="stack" style={{ gap: 6, marginTop: 4 }}>
            <textarea
              className="textarea"
              rows={5}
              value={bible}
              placeholder="Personajes, vestuario, tono, reglas de mundo…"
              onChange={(event) => setBible(event.target.value.slice(0, maxBible))}
            />
            <button
              className="btn btn--sm btn--primary"
              type="button"
              onClick={() => void run(() => api.saveBible(bible), "Biblia guardada.")}
            >
              Guardar biblia
            </button>
          </div>
        ) : null}
      </div>

      <div className="field">
        <span className="field__label">Notas de dirección</span>
        <textarea
          className="textarea"
          rows={2}
          value={scene.notes}
          placeholder="Notas internas de rodaje (no se envían al motor)…"
          onChange={(event) => void patch({ notes: event.target.value })}
        />
      </div>
    </div>
  );
}
