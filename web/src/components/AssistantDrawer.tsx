/** Estudio del asistente creativo Meta: modal amplio en dos columnas (configuración + resultados legibles). */

import { useEffect, useState } from "react";
import type { AssistantResult, Scene } from "../types";
import { api, referenceFileUrl } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene;
  onClose: () => void;
  onSwitchToOmni?: () => void;
}

const BIBLE_EXTRACTION_TASK = "Extraer Biblia y prompt desde referencias visuales";
const IMPROVE_PROMPT_TASK = "Mejorar prompt para Reactor";

export function AssistantDrawer({ scene, onClose, onSwitchToOmni }: Props) {
  const { state, capabilities, run, refresh, setNotice, busy } = useStudio();
  const maxVision = capabilities?.limits.max_vision_references ?? 6;
  const maxBible = capabilities?.limits.max_bible_chars ?? 8000;
  const maxPrompt = capabilities?.limits.max_prompt_chars ?? 5000;
  const imageRefs = (state?.references ?? []).filter((reference) => reference.media === "image");
  const spec = capabilities?.models.find((model) => model.id === scene.model);
  const supportsReferences = Boolean(spec?.supports_references);

  const shouldStartWithBibleExtraction =
    !state?.character_bible.trim() &&
    imageRefs.length > 0 &&
    Boolean(capabilities?.assistant_tasks.includes(BIBLE_EXTRACTION_TASK));

  const defaultTask = shouldStartWithBibleExtraction
    ? BIBLE_EXTRACTION_TASK
    : capabilities?.assistant_tasks.includes(IMPROVE_PROMPT_TASK)
      ? IMPROVE_PROMPT_TASK
      : capabilities?.assistant_tasks[0] ?? "";

  const [task, setTask] = useState(defaultTask);
  const [question, setQuestion] = useState("");
  const [bible, setBible] = useState(state?.character_bible ?? "");
  const [bibleOpen, setBibleOpen] = useState(false);
  const [selectedRefs, setSelectedRefs] = useState<string[]>(() => {
    if (scene.reference_ids.length > 0) {
      return scene.reference_ids.slice(0, maxVision);
    }
    return shouldStartWithBibleExtraction ? imageRefs.slice(0, maxVision).map((ref) => ref.id) : [];
  });
  const [confirmed, setConfirmed] = useState(true);
  const [consulting, setConsulting] = useState(false);
  const [result, setResult] = useState<AssistantResult | null>(null);
  const [proposed, setProposed] = useState("");
  const [proposedNegative, setProposedNegative] = useState("");
  const [includeNegative, setIncludeNegative] = useState(false);
  const [linkRefsOnApply, setLinkRefsOnApply] = useState(true);
  const [applyConfirmed, setApplyConfirmed] = useState(true);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  // Por defecto NO inyecta "Evitar: ..." dentro del prompt positivo (Reactor no tiene canal negativo).
  const finalPrompt = [
    proposed.trim(),
    includeNegative && proposedNegative.trim() ? `Avoid: ${proposedNegative.trim()}` : "",
  ]
    .filter(Boolean)
    .join("\n\n");

  const toggleRef = (id: string) => {
    setSelectedRefs((previous) =>
      previous.includes(id)
        ? previous.filter((item) => item !== id)
        : previous.length >= maxVision
          ? previous
          : [...previous, id],
    );
  };

  const changeTask = (nextTask: string) => {
    setTask(nextTask);
    if (nextTask === BIBLE_EXTRACTION_TASK && selectedRefs.length === 0) {
      setSelectedRefs(imageRefs.slice(0, maxVision).map((reference) => reference.id));
    }
  };

  const consult = async () => {
    setConsulting(true);
    try {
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
        setProposedNegative(response.proposed_negative_prompt ?? "");
        setIncludeNegative(false);
        setApplyConfirmed(true);
        if (response.proposed_bible?.trim()) {
          setBible(response.proposed_bible.slice(0, maxBible));
          setNotice("Meta generó una propuesta de Biblia y prompt listos para revisar.");
        }
        await refresh();
      }
    } finally {
      setConsulting(false);
    }
  };

  const apply = async () => {
    if (!result) return;
    const response = await run(async () => {
      const applied = await api.applyAssistantPrompt({
        scene_id: scene.id,
        expected_original_prompt: result.original_prompt,
        proposed_prompt: finalPrompt,
        confirmed: applyConfirmed,
      });
      if (supportsReferences && linkRefsOnApply && selectedRefs.length > 0) {
        await api.updateScene(scene.id, { reference_ids: selectedRefs });
      }
      return applied;
    });
    if (response) {
      setNotice(
        supportsReferences && linkRefsOnApply && selectedRefs.length > 0
          ? `Prompt aplicado y ${selectedRefs.length} referencia(s) vinculadas a «${response.scene.title}».`
          : `Prompt aplicado a «${response.scene.title}».`,
      );
      await refresh();
      onClose();
    }
  };

  const copyText = (text: string, label: string) => {
    if (!navigator.clipboard) return;
    void navigator.clipboard.writeText(text).then(() => setNotice(`${label} copiado al portapapeles.`));
  };

  return (
    <div className="backdrop" onClick={onClose}>
      <div className="assistant-modal" onClick={(event) => event.stopPropagation()} role="dialog" aria-modal="true">
        <div className="assistant-modal__head">
          <div className="row" style={{ gap: 10 }}>
            <span className="assistant-modal__spark">✦</span>
            <div>
              <div className="modal__title">Director Creativo · Meta</div>
              <div className="hint">
                Escena: <strong>{scene.title}</strong> · Motor: <strong>{spec?.label ?? scene.model}</strong> ·{" "}
                {scene.resolution}
              </div>
            </div>
          </div>
          <span className="spacer" />
          <span className="badge badge--info mono">{capabilities?.meta_model ?? "sin modelo"}</span>
          <button className="btn btn--sm btn--ghost" type="button" onClick={onClose} title="Cerrar (Esc)">
            ✕ Cerrar
          </button>
        </div>

        <div className="assistant-modal__split">
          {/* ── Columna izquierda: Configuración ── */}
          <div className="assistant-modal__left">
            <div className="assistant-modal__scroll stack" style={{ gap: 12 }}>
              {!capabilities?.meta_configured ? (
                <div className="callout callout--warn">
                  <span>
                    Falta <code>MODEL_API_KEY</code>. Defínela en tu terminal y pulsa «Recargar claves».
                  </span>
                </div>
              ) : null}

              {!supportsReferences && imageRefs.length > 0 ? (
                <div className="callout callout--warn">
                  <span>
                    La escena usa <strong>{spec?.label}</strong> (solo texto). Meta traducirá las imágenes a texto puro
                    sin <code>Picture N</code>. Para usar referencias reales en Reactor, cambia a FastH3-Omni.
                  </span>
                  {onSwitchToOmni ? (
                    <button className="btn btn--sm btn--primary" type="button" onClick={onSwitchToOmni}>
                      Cambiar a FastH3-Omni
                    </button>
                  ) : null}
                </div>
              ) : null}

              <div className="field">
                <span className="field__label">Tarea creativa</span>
                <select className="select" value={task} onChange={(event) => changeTask(event.target.value)}>
                  {capabilities?.assistant_tasks.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </select>
              </div>

              <div className="field">
                <div className="row">
                  <span className="field__label">Indicación de dirección</span>
                  <span className="spacer" />
                  <span className="counter">{question.length} / 3000</span>
                </div>
                <textarea
                  className="textarea"
                  rows={3}
                  value={question}
                  maxLength={3000}
                  placeholder="Ej.: dale movimiento dinámico de cámara, iluminación cinematográfica dramática, más tensión emocional…"
                  onChange={(event) => setQuestion(event.target.value)}
                />
              </div>

              <div className="field">
                <div className="row">
                  <span className="field__label">
                    Referencias visuales ({selectedRefs.length}/{maxVision})
                  </span>
                  <span className="spacer" />
                  {imageRefs.length > 0 ? (
                    <>
                      <button
                        className="btn btn--sm btn--ghost"
                        type="button"
                        onClick={() => setSelectedRefs(imageRefs.slice(0, maxVision).map((ref) => ref.id))}
                      >
                        Todas
                      </button>
                      <button
                        className="btn btn--sm btn--ghost"
                        type="button"
                        onClick={() => setSelectedRefs([])}
                      >
                        Ninguna
                      </button>
                    </>
                  ) : null}
                </div>
                <div className="vault vault--modal">
                  {imageRefs.map((reference) => {
                    const idx = selectedRefs.indexOf(reference.id);
                    const isSelected = idx >= 0;
                    return (
                      <div
                        key={reference.id}
                        className={`vault__item${isSelected ? " vault__item--selected" : ""}`}
                        onClick={() => toggleRef(reference.id)}
                        role="button"
                        tabIndex={0}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") toggleRef(reference.id);
                        }}
                        title={reference.label}
                      >
                        <img className="vault__thumb" src={referenceFileUrl(reference.id)} alt={reference.label} />
                        {isSelected ? <span className="vault__pill">Pic {idx + 1}</span> : null}
                        <div className="vault__label">{reference.label}</div>
                      </div>
                    );
                  })}
                  {imageRefs.length === 0 ? (
                    <div className="empty" style={{ gridColumn: "1 / -1" }}>
                      Sin imágenes en la bóveda. Sube imágenes o extrae frames de un vídeo en el panel izquierdo.
                    </div>
                  ) : null}
                </div>
              </div>

              <div className="field">
                <button
                  className="btn btn--sm btn--ghost"
                  type="button"
                  style={{ justifyContent: "space-between", width: "100%" }}
                  onClick={() => setBibleOpen((v) => !v)}
                >
                  <span>Biblia de continuidad ({bible.length} / {maxBible} chars)</span>
                  <span>{bibleOpen ? "▾ Ocultar" : "▸ Editar"}</span>
                </button>
                {bibleOpen ? (
                  <div className="stack" style={{ gap: 6, marginTop: 4 }}>
                    <textarea
                      className="textarea"
                      rows={5}
                      value={bible}
                      onChange={(event) => setBible(event.target.value.slice(0, maxBible))}
                    />
                    <button
                      className="btn btn--sm"
                      type="button"
                      onClick={() => void run(() => api.saveBible(bible), "Biblia guardada.")}
                    >
                      Guardar biblia
                    </button>
                  </div>
                ) : null}
              </div>
            </div>

            <div className="assistant-modal__foot">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(event) => setConfirmed(event.target.checked)}
                />
                Confirmo esta consulta a Meta API
              </label>
              <button
                className="btn btn--accent"
                type="button"
                style={{ width: "100%", padding: "9px 14px", fontSize: 13 }}
                disabled={busy || consulting || !capabilities?.meta_configured || !confirmed || !task}
                onClick={() => void consult()}
              >
                {consulting ? "✦ Consultando al Director Meta…" : "✦ Generar propuesta con Meta"}
              </button>
            </div>
          </div>

          {/* ── Columna derecha: Resultados amplios y legibles ── */}
          <div className="assistant-modal__right">
            <div className="assistant-modal__scroll stack" style={{ gap: 14 }}>
              {consulting ? (
                <div className="assistant-stage-empty">
                  <div className="assistant-spinner" />
                  <div className="assistant-stage-empty__title">Pensando puesta en escena…</div>
                  <div className="hint" style={{ maxWidth: 420, textAlign: "center" }}>
                    Meta ({capabilities?.meta_model}) está analizando tu escena
                    {selectedRefs.length > 0 ? ` y ${selectedRefs.length} referencia(s) visual(es)` : ""}. Puede tardar
                    unos segundos.
                  </div>
                </div>
              ) : !result ? (
                <div className="assistant-stage-empty">
                  <div className="assistant-stage-empty__icon">✦</div>
                  <div className="assistant-stage-empty__title">Resultados del Director Meta</div>
                  <div className="hint" style={{ maxWidth: 440, textAlign: "center", fontSize: 12.5 }}>
                    Aquí aparecerán el <strong>prompt cinematográfico optimizado</strong> (en inglés directo para{" "}
                    {spec?.label ?? "Reactor"}), el <strong>análisis de dirección</strong> y, si lo pides, la{" "}
                    <strong>Biblia de continuidad</strong>.
                  </div>
                </div>
              ) : (
                <>
                  {/* Hero: Prompt listo para Reactor */}
                  <section className="result-card result-card--hero">
                    <div className="result-card__head">
                      <span className="result-card__title">Prompt para Reactor (editable)</span>
                      <span className="spacer" />
                      <span className={`counter${finalPrompt.length > maxPrompt ? " counter--over" : ""}`}>
                        {finalPrompt.length} / {maxPrompt}
                      </span>
                      <button
                        className="btn btn--sm btn--ghost"
                        type="button"
                        onClick={() => copyText(finalPrompt, "Prompt")}
                      >
                        Copiar
                      </button>
                    </div>
                    <textarea
                      className="textarea result-card__textarea"
                      rows={9}
                      value={proposed}
                      maxLength={maxPrompt}
                      onChange={(event) => setProposed(event.target.value)}
                    />
                  </section>

                  {/* Análisis de dirección */}
                  <section className="result-card">
                    <div className="result-card__head">
                      <span className="result-card__title">Análisis de dirección</span>
                      <span className="spacer" />
                      <button
                        className="btn btn--sm btn--ghost"
                        type="button"
                        onClick={() => copyText(result.analysis || "", "Análisis")}
                      >
                        Copiar
                      </button>
                    </div>
                    <div className="result-card__prose">{result.analysis || "(sin análisis)"}</div>
                  </section>

                  {/* Biblia propuesta */}
                  {result.proposed_bible?.trim() ? (
                    <section className="result-card">
                      <div className="result-card__head">
                        <span className="result-card__title">Biblia de continuidad propuesta</span>
                        <span className="spacer" />
                        <button
                          className="btn btn--sm btn--primary"
                          type="button"
                          onClick={() => void run(() => api.saveBible(bible), "Biblia guardada.")}
                        >
                          Guardar biblia
                        </button>
                      </div>
                      <textarea
                        className="textarea result-card__textarea"
                        rows={6}
                        value={bible}
                        onChange={(event) => setBible(event.target.value.slice(0, maxBible))}
                      />
                    </section>
                  ) : null}

                  {/* Notas de control de calidad (no se inyectan en el prompt positivo por defecto) */}
                  {proposedNegative.trim() ? (
                    <section className="result-card result-card--muted">
                      <div className="result-card__head">
                        <span className="result-card__title">Notas de calidad (solo referencia)</span>
                        <span className="badge">No se envía a Reactor</span>
                      </div>
                      <div className="result-card__prose" style={{ fontSize: 12 }}>
                        {proposedNegative}
                      </div>
                      <label className="checkbox" style={{ marginTop: 6 }}>
                        <input
                          type="checkbox"
                          checked={includeNegative}
                          onChange={(event) => setIncludeNegative(event.target.checked)}
                        />
                        Incluir al final del prompt como «Avoid:» (no recomendado: Reactor no tiene canal negativo)
                      </label>
                    </section>
                  ) : null}
                </>
              )}
            </div>

            {result ? (
              <div className="assistant-modal__foot assistant-modal__foot--apply">
                <div className="stack" style={{ gap: 6, flex: 1 }}>
                  {supportsReferences && selectedRefs.length > 0 ? (
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={linkRefsOnApply}
                        onChange={(event) => setLinkRefsOnApply(event.target.checked)}
                      />
                      Vincular estas {selectedRefs.length} referencia(s) a «{scene.title}» (Picture 1..
                      {selectedRefs.length})
                    </label>
                  ) : null}
                  <label className="checkbox">
                    <input
                      type="checkbox"
                      checked={applyConfirmed}
                      onChange={(event) => setApplyConfirmed(event.target.checked)}
                    />
                    Reemplazar el prompt actual de «{scene.title}»
                  </label>
                </div>
                <button
                  className="btn btn--primary"
                  type="button"
                  style={{ padding: "9px 18px", fontSize: 13 }}
                  disabled={!applyConfirmed || !finalPrompt.trim() || finalPrompt.length > maxPrompt || busy}
                  onClick={() => void apply()}
                >
                  ✓ Aplicar prompt a la escena
                </button>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
