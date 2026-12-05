/** Cajón lateral del asistente creativo Meta + biblia de continuidad. */

import { useState } from "react";
import type { AssistantResult, Scene } from "../types";
import { api, referenceFileUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene;
  onClose: () => void;
}

export function AssistantDrawer({ scene, onClose }: Props) {
  const { state, capabilities, run, refresh, setNotice } = useStudio();
  const [task, setTask] = useState(capabilities?.assistant_tasks[0] ?? "");
  const [question, setQuestion] = useState("");
  const [bible, setBible] = useState(state?.character_bible ?? "");
  const [selectedRefs, setSelectedRefs] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [result, setResult] = useState<AssistantResult | null>(null);
  const [proposed, setProposed] = useState("");
  const [applyConfirmed, setApplyConfirmed] = useState(false);

  const maxVision = capabilities?.limits.max_vision_references ?? 6;
  const maxBible = capabilities?.limits.max_bible_chars ?? 8000;
  const imageRefs = (state?.references ?? []).filter((reference) => reference.media === "image");

  const toggleRef = (id: string) => {
    setSelectedRefs((previous) =>
      previous.includes(id)
        ? previous.filter((item) => item !== id)
        : previous.length >= maxVision
          ? previous
          : [...previous, id],
    );
  };

  const consult = async () => {
    const response = await run(() =>
      api.consultAssistant({
        scene_id: scene.id,
        task,
        question,
        character_bible: bible,
        reference_ids: selectedRefs,
        confirmed,
      }),
    );
    if (response) {
      setResult(response);
      setProposed(response.proposed_prompt);
      setApplyConfirmed(false);
      await refresh();
    }
  };

  const apply = async () => {
    if (!result) return;
    const response = await run(() =>
      api.applyAssistantPrompt({
        scene_id: scene.id,
        expected_original_prompt: result.original_prompt,
        proposed_prompt: proposed,
        confirmed: applyConfirmed,
      }),
    );
    if (response) {
      setNotice(`Prompt aplicado a «${response.scene.title}».`);
      await refresh();
      onClose();
    }
  };

  return (
    <>
      <div className="backdrop" style={{ background: "rgba(3,5,9,0.42)" }} onClick={onClose} />
      <aside className="drawer">
        <div className="modal__head">
          <span className="modal__title">Asistente creativo · Meta</span>
          <span className="badge">{capabilities?.meta_model ?? "sin modelo"}</span>
          <span className="spacer" />
          <button className="btn btn--sm btn--ghost" type="button" onClick={onClose}>
            ✕
          </button>
        </div>

        <div className="modal__body">
          {!capabilities?.meta_configured ? (
            <div className="hint" style={{ color: "var(--amber)" }}>
              Falta <code>MODEL_API_KEY</code>. Defínela en tu entorno y pulsa «Recargar claves».
            </div>
          ) : null}

          <div className="field">
            <span className="field__label">Escena</span>
            <input className="input" value={scene.title} readOnly />
          </div>

          <div className="field">
            <span className="field__label">Tarea creativa</span>
            <select className="select" value={task} onChange={(event) => setTask(event.target.value)}>
              {capabilities?.assistant_tasks.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <div className="row">
              <span className="field__label">Biblia de personajes y continuidad</span>
              <span className="spacer" />
              <span className="counter">
                {bible.length} / {maxBible}
              </span>
            </div>
            <textarea
              className="textarea"
              rows={5}
              value={bible}
              onChange={(event) => setBible(event.target.value.slice(0, maxBible))}
            />
            <button
              className="btn btn--sm btn--ghost"
              type="button"
              onClick={() => void run(() => api.saveBible(bible), "Biblia guardada.")}
            >
              Guardar biblia
            </button>
          </div>

          <div className="field">
            <div className="row">
              <span className="field__label">Indicación para el asistente</span>
              <span className="spacer" />
              <span className="counter">{question.length} / 3000</span>
            </div>
            <textarea
              className="textarea"
              rows={3}
              value={question}
              maxLength={3000}
              onChange={(event) => setQuestion(event.target.value)}
            />
          </div>

          <div className="field">
            <span className="field__label">
              Referencias visuales ({selectedRefs.length}/{maxVision})
            </span>
            <div className="vault">
              {imageRefs.map((reference) => (
                <div
                  key={reference.id}
                  className={`vault__item${selectedRefs.includes(reference.id) ? " vault__item--selected" : ""}`}
                  onClick={() => toggleRef(reference.id)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") toggleRef(reference.id);
                  }}
                >
                  <img className="vault__thumb" src={referenceFileUrl(reference.id)} alt={reference.label} />
                  <div className="vault__label">{reference.label}</div>
                </div>
              ))}
              {imageRefs.length === 0 ? <div className="empty">Sin imágenes en la bóveda.</div> : null}
            </div>
          </div>

          <label className="checkbox">
            <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
            Confirmo el coste de esta consulta a Meta
          </label>

          <button
            className="btn btn--primary"
            type="button"
            disabled={!capabilities?.meta_configured || !confirmed || !task}
            onClick={() => void consult()}
          >
            Consultar al asistente
          </button>

          {result ? (
            <>
              <div className="divider" />
              <span className="field__label">Análisis</span>
              <div className="assistant-block">{result.analysis || "(sin análisis)"}</div>

              <span className="field__label">Prompt propuesto (editable)</span>
              <textarea
                className="textarea"
                rows={7}
                value={proposed}
                onChange={(event) => setProposed(event.target.value)}
              />
              <span className="counter">
                {proposed.length} / {capabilities?.limits.max_prompt_chars ?? 5000}
              </span>

              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={applyConfirmed}
                  onChange={(event) => setApplyConfirmed(event.target.checked)}
                />
                Confirmo reemplazar el prompt de la escena
              </label>
              <button
                className="btn btn--primary"
                type="button"
                disabled={!applyConfirmed || !proposed.trim()}
                onClick={() => void apply()}
              >
                Aplicar prompt revisado
              </button>
              <span className="hint">
                Si la escena cambió desde la consulta, el backend rechazará la aplicación para no
                sobrescribir tu trabajo.
              </span>
            </>
          ) : null}
        </div>
      </aside>
    </>
  );
}
