/** Consola de dirección: prompt con chips cinematográficos y rack de parámetros. */

import { useMemo } from "react";
import type { Scene } from "../types";
import { api } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
  model: string;
}

function formatDuration(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

export function DirectorDeck({ scene, model }: Props) {
  const { capabilities, run, refresh, setNotice } = useStudio();

  const spec = useMemo(
    () => capabilities?.models.find((item) => item.id === (scene?.model ?? model)),
    [capabilities, scene?.model, model],
  );
  const maxPrompt = capabilities?.limits.max_prompt_chars ?? 5000;

  if (!scene) {
    return (
      <section className="panel">
        <div className="panel__head">
          <span className="panel__title">Consola de dirección</span>
        </div>
        <div className="empty">Selecciona una escena.</div>
      </section>
    );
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
    <section className="panel" style={{ flex: "1 1 auto" }}>
      <div className="panel__head">
        <span className="panel__title">Consola de dirección</span>
        <span className="spacer" />
        <span className="badge">{spec?.label ?? scene.model}</span>
      </div>

      <div className="panel__body stack">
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
            <span className="field__label">Descripción cinematográfica</span>
            <span className="spacer" />
            <span className={`counter${overLimit ? " counter--over" : ""}`}>
              {promptLength} / {maxPrompt}
            </span>
          </div>
          <textarea
            className="textarea"
            rows={6}
            value={scene.prompt}
            placeholder="Qué se ve, qué se oye, cómo se mueve la cámara…"
            onChange={(event) => void patch({ prompt: event.target.value })}
          />
          {spec?.supports_references ? (
            <span className="hint">
              Nombra las referencias dentro del prompt como <code>Picture 1</code>,{" "}
              <code>Picture 2</code>… y los audios como <code>Audio 1</code>… Es la convención que
              exige el modelo.
            </span>
          ) : null}
        </div>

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

        <div className="divider" />

        <div className="field">
          <span className="field__label">Motor</span>
          <select className="select" value={scene.model} onChange={(event) => void patch({ model: event.target.value })}>
            {capabilities?.models.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label} — ${item.usd_per_sec.toFixed(4)}/s
              </option>
            ))}
          </select>
        </div>

        <div className="field">
          <span className="field__label">
            Duración {spec?.duration_semantics === "stream_window" ? "(ventana de stream)" : "(enum del modelo)"}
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

        <div className="field">
          <span className="field__label">Resolución</span>
          <select
            className="select"
            value={scene.resolution}
            disabled={!spec?.supports_canvas && (spec?.resolutions.length ?? 0) <= 1}
            onChange={(event) => void patch({ resolution: event.target.value })}
          >
            {(spec?.resolutions ?? []).map((resolution) => (
              <option key={resolution} value={resolution}>
                {spec?.resolution_labels?.[resolution] ?? resolution}
              </option>
            ))}
          </select>
          {spec && !spec.supports_canvas ? (
            <span className="hint">Este motor no expone set_canvas: la resolución es fija.</span>
          ) : null}
        </div>

        <div className="rack">
          {spec?.supports_audio ? (
            <label className="checkbox">
              <input
                type="checkbox"
                checked={scene.generate_audio}
                onChange={(event) => void patch({ generate_audio: event.target.checked })}
              />
              Generar audio
            </label>
          ) : null}

          <div className="field">
            <span className="field__label">Semilla</span>
            <input
              className="input input--mono"
              type="number"
              min={0}
              placeholder="auto"
              value={scene.seed ?? ""}
              onChange={(event) =>
                void patch({ seed: event.target.value === "" ? null : Number(event.target.value) })
              }
            />
          </div>
        </div>

        {!spec?.supports_audio ? (
          <div className="hint" style={{ color: "var(--amber)" }}>
            {spec?.label} no genera audio: las tomas serán mudas.
          </div>
        ) : null}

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
            <span className="hint">
              Blando conserva la memoria del modelo (movimiento, identidad, mundo). Duro la borra y
              reinicia: cuesta ~150-300 ms de transición.
            </span>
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
            <span className="hint">
              <code>latent</code> arrastra movimiento, cámara y sonido. <code>frame</code> fija el
              último frame como primero del siguiente. Solo vale con los 8 clips más recientes de la
              sesión.
            </span>
          </div>
        ) : null}

        <div className="field">
          <span className="field__label">Notas de dirección</span>
          <textarea
            className="textarea"
            rows={2}
            value={scene.notes}
            onChange={(event) => void patch({ notes: event.target.value })}
          />
        </div>
      </div>
    </section>
  );
}
