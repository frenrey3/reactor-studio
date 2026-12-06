/** Barra de acción rápida bajo el monitor: resumen de la escena, acceso al Director Meta y rodaje de la escena. */

import { useEffect, useState } from "react";
import type { Scene } from "../types";
import { api } from "../api";
import { useStudio } from "../store";

interface Props {
  scene: Scene | null;
  model: string;
  onOpenAssistant: () => void;
  onFixModel: () => void;
  onShotFinished?: (takeId: string | null) => void;
}

/** Ventana para confirmar el segundo clic antes de que se desarme sola. */
const ARM_MS = 6000;

export function ShootBar({ scene, model, onOpenAssistant, onFixModel, onShotFinished }: Props) {
  const { capabilities, run, refresh, busy, setNotice } = useStudio();
  const [estimate, setEstimate] = useState<number | null>(null);
  const [armed, setArmed] = useState(false);
  const sceneId = scene?.id ?? null;
  const mismatch = Boolean(scene && scene.model !== model);

  useEffect(() => {
    setArmed(false);
    if (!sceneId || mismatch) {
      setEstimate(null);
      return;
    }
    let cancelled = false;
    void api
      .shootPlan(model, [sceneId])
      .then((plan) => {
        if (!cancelled) setEstimate(plan.estimated_usd);
      })
      .catch(() => {
        if (!cancelled) setEstimate(null);
      });
    return () => {
      cancelled = true;
    };
  }, [sceneId, model, mismatch, scene?.duration, scene?.prompt]);

  useEffect(() => {
    if (!armed) return;
    const timer = window.setTimeout(() => setArmed(false), ARM_MS);
    return () => window.clearTimeout(timer);
  }, [armed]);

  const configured = Boolean(capabilities?.reactor_configured);
  const cost = estimate !== null ? ` · ~$${estimate.toFixed(4)}` : "";
  const hasPrompt = Boolean(scene && scene.prompt.trim());

  return (
    <section className="action-strip">
      <div className="action-strip__prompt">
        <div className="row" style={{ gap: 6 }}>
          <span className="field__label">{scene?.title ?? "Sin escena"}</span>
          {scene ? (
            <span className="badge mono">
              {scene.model.split("/")[1]} · {scene.resolution} · {scene.duration}s
            </span>
          ) : null}
          {scene && scene.reference_ids.length > 0 ? (
            <span className="badge badge--info mono">{scene.reference_ids.length} ref</span>
          ) : null}
        </div>
        <div className="action-strip__text" title={scene?.prompt || ""}>
          {hasPrompt
            ? scene?.prompt
            : "Sin prompt todavía — abre el Director Meta o escríbelo en la pestaña Dirección."}
        </div>
      </div>

      <div className="action-strip__actions">
        {mismatch ? (
          <button className="btn btn--sm btn--primary" type="button" onClick={onFixModel}>
            Sincronizar motor
          </button>
        ) : null}

        <button className="btn btn--sm btn--accent" type="button" disabled={!scene} onClick={onOpenAssistant}>
          ✦ Director Meta
        </button>

        <button
          className={`btn btn--sm ${armed ? "btn--live" : "btn--primary"}`}
          type="button"
          title="Rueda la escena activa en una sesión efímera, guarda el MP4 y cierra al instante."
          disabled={!scene || busy || !configured || !hasPrompt || mismatch}
          onClick={() => {
            const target = scene;
            if (!target) return;
            if (!armed) {
              setArmed(true);
              return;
            }
            setArmed(false);
            void run(async () => {
              const result = await api.shootBatch(model, true, [target.id]);
              await refresh();
              const firstTake = result.takes[0]?.id ?? null;
              setNotice(`«${target.title}» rodada: ${result.takes.length} toma(s) lista(s).`);
              onShotFinished?.(firstTake);
            });
          }}
        >
          {armed ? `Confirmar rodaje${cost}` : `● Rodar escena${cost}`}
        </button>
      </div>
    </section>
  );
}
