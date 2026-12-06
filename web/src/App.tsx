/** Reactor Studio // Cinema Flight Deck — layout principal. */

import { useCallback, useEffect, useMemo, useState } from "react";
import { StudioProvider, useStudio } from "./store";
import { LiveSession } from "./session";
import { SceneList } from "./components/SceneList";
import { ReferenceVault } from "./components/ReferenceVault";
import { Monitor } from "./components/Monitor";
import { ShootBar } from "./components/ShootBar";
import { Timeline } from "./components/Timeline";
import { ShootPanel } from "./components/ShootPanel";
import { DirectorDeck } from "./components/DirectorDeck";
import { TakeList } from "./components/TakeList";
import { TelemetryConsole } from "./components/TelemetryConsole";
import { AssistantDrawer } from "./components/AssistantDrawer";
import { ScriptImporter } from "./components/ScriptImporter";
import { api } from "./api";

type InspectorTab = "director" | "shoot" | "takes";

function Header({
  shootModel,
  onSelectModel,
  onOpenImporter,
  onOpenAssistant,
}: {
  shootModel: string;
  onSelectModel: (modelId: string) => void;
  onOpenImporter: () => void;
  onOpenAssistant: () => void;
}) {
  const { version, capabilities, session, reloadCredentials, busy } = useStudio();
  const cost = session?.cost;
  const spent = cost?.spent_usd ?? 0;
  const ceiling = cost?.ceiling_usd ?? 0;
  const ratio = ceiling > 0 ? Math.min(1, spent / ceiling) : 0;
  const hot = ratio >= 0.8;
  const models = capabilities?.models ?? [];

  return (
    <header className="header">
      <div className="header__brand">
        <span className="header__logo" aria-hidden="true">
          ◆
        </span>
        <div>
          <div className="header__title">Reactor Studio</div>
          <div className="header__subtitle">Cinema Deck · v{version}</div>
        </div>
      </div>

      {models.length > 0 ? (
        <div className="header__group">
          <div className="header__engine-switch" role="group" aria-label="Motor activo">
            {models.map((item) => {
              const active = item.id === shootModel;
              const shortLabel = item.id.includes("omni") ? "FastH3-Omni · Final" : "LongLive 2 · Preview";
              return (
                <button
                  key={item.id}
                  type="button"
                  disabled={Boolean(session?.attached)}
                  className={`header__engine-btn${active ? " header__engine-btn--active" : ""}`}
                  title={
                    session?.attached
                      ? "Desconecta la sesión en vivo antes de cambiar de motor"
                      : `${item.label} ($${item.usd_per_sec.toFixed(4)}/s)`
                  }
                  onClick={() => onSelectModel(item.id)}
                >
                  {shortLabel}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}

      <div className="header__group">
        <span className={`badge ${capabilities?.reactor_configured ? "badge--ok" : "badge--warn"}`}>
          <span className={`dot ${capabilities?.reactor_configured ? "dot--ok" : "dot--warn"}`} />
          Reactor
        </span>
        <span className={`badge ${capabilities?.meta_configured ? "badge--ok" : "badge--warn"}`}>
          <span className={`dot ${capabilities?.meta_configured ? "dot--ok" : "dot--warn"}`} />
          Meta{capabilities?.meta_model ? ` · ${capabilities.meta_model}` : ""}
        </span>
        {session?.attached ? (
          <span className="badge badge--error">
            <span className="dot dot--live" />
            EN VIVO
          </span>
        ) : null}
      </div>

      {session?.attached || spent > 0 ? (
        <div className="header__group cost">
          <div className="row" style={{ gap: 6 }}>
            <span className="badge mono">
              ${spent.toFixed(4)} / ${ceiling.toFixed(2)}
            </span>
            <span className="counter mono">{(cost?.ready_seconds ?? 0).toFixed(1)}s</span>
          </div>
          <div className="cost__bar">
            <div className={`cost__fill${hot ? " cost__fill--hot" : ""}`} style={{ width: `${ratio * 100}%` }} />
          </div>
        </div>
      ) : null}

      <div className="spacer" />

      <div className="row">
        <button className="btn" onClick={onOpenImporter} type="button">
          Importar guion
        </button>
        <button className="btn btn--accent" onClick={onOpenAssistant} type="button">
          ✦ Director Meta
        </button>
        <button
          className="btn btn--ghost"
          onClick={() => void reloadCredentials()}
          disabled={busy}
          type="button"
          title="Recargar claves desde variables de entorno"
        >
          ↻ Claves
        </button>
      </div>
    </header>
  );
}

function Toasts() {
  const { error, notice, setError, setNotice } = useStudio();

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 4200);
    return () => window.clearTimeout(timer);
  }, [notice, setNotice]);

  if (error) {
    return (
      <div className="toast toast--error" role="alert">
        <div className="row">
          <span>{error}</span>
          <span className="spacer" />
          <button className="btn btn--sm" type="button" onClick={() => setError(null)}>
            Cerrar
          </button>
        </div>
      </div>
    );
  }
  if (notice) {
    return (
      <div className="toast toast--notice" role="status">
        {notice}
      </div>
    );
  }
  return null;
}

function Studio() {
  const { ready, state, capabilities, session, run, refresh, setNotice } = useStudio();
  const [selectedSceneId, setSelectedSceneId] = useState<string | null>(null);
  const [shootModel, setShootModel] = useState<string>("reactor/fast-h3-omni");
  const [rightTab, setRightTab] = useState<InspectorTab>("director");
  const [importerOpen, setImporterOpen] = useState(false);
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [activeTakeId, setActiveTakeId] = useState<string | null>(null);
  const [sequenceIndex, setSequenceIndex] = useState<number | null>(null);

  const scenes = state?.scenes ?? [];
  const takes = state?.takes ?? [];

  useEffect(() => {
    if (!selectedSceneId && scenes.length > 0) {
      setSelectedSceneId(scenes[0].id);
      setShootModel(scenes[0].model || capabilities?.default_model || "reactor/fast-h3-omni");
    }
  }, [scenes, selectedSceneId, capabilities?.default_model]);

  const selectedScene = useMemo(
    () => scenes.find((scene) => scene.id === selectedSceneId) ?? scenes[0] ?? null,
    [scenes, selectedSceneId],
  );

  // Secuencia ordenada de la línea de tiempo: última toma MP4 reproducible por escena.
  const sequenceQueue = useMemo(() => {
    const queue: Array<{ sceneId: string; takeId: string }> = [];
    for (const scene of scenes) {
      const playable = takes.filter(
        (take) => take.scene_id === scene.id && take.has_video && take.status === "completed",
      );
      const latest = playable[playable.length - 1];
      if (latest) queue.push({ sceneId: scene.id, takeId: latest.id });
    }
    return queue;
  }, [scenes, takes]);

  const sequencePlaying = sequenceIndex !== null;

  const handleSelectScene = useCallback(
    (sceneId: string) => {
      setSelectedSceneId(sceneId);
      if (!session?.attached) {
        const target = scenes.find((item) => item.id === sceneId);
        if (target?.model) setShootModel(target.model);
      }
    },
    [scenes, session?.attached],
  );

  const handleSelectModel = useCallback(
    (modelId: string) => {
      setShootModel(modelId);
      if (selectedScene && selectedScene.model !== modelId) {
        void run(async () => {
          const result = await api.updateScene(selectedScene.id, { model: modelId });
          if (result.notice) setNotice(result.notice);
          await refresh();
        });
      }
    },
    [selectedScene, run, refresh, setNotice],
  );

  const handleTakeCaptured = useCallback((takeId: string) => {
    setSequenceIndex(null);
    setActiveTakeId(takeId);
    setRightTab("takes");
  }, []);

  const handleToggleSequence = useCallback(() => {
    if (sequenceIndex !== null) {
      setSequenceIndex(null);
      return;
    }
    if (sequenceQueue.length === 0) return;
    setSequenceIndex(0);
    setSelectedSceneId(sequenceQueue[0].sceneId);
    setActiveTakeId(sequenceQueue[0].takeId);
  }, [sequenceIndex, sequenceQueue]);

  const handleVideoEnded = useCallback(() => {
    if (sequenceIndex === null) return;
    const next = sequenceIndex + 1;
    if (next < sequenceQueue.length) {
      setSequenceIndex(next);
      setSelectedSceneId(sequenceQueue[next].sceneId);
      setActiveTakeId(sequenceQueue[next].takeId);
    } else {
      setSequenceIndex(null);
      setNotice("Secuencia de la línea de tiempo reproducida por completo.");
    }
  }, [sequenceIndex, sequenceQueue, setNotice]);

  useEffect(() => {
    if (activeTakeId) {
      const stillExists = takes.some((item) => item.id === activeTakeId && item.has_video);
      if (!stillExists) {
        setActiveTakeId(null);
        setSequenceIndex(null);
      }
      return;
    }
    const latestPlayable = [...takes].reverse().find((item) => item.has_video && item.status === "completed");
    if (latestPlayable) setActiveTakeId(latestPlayable.id);
  }, [takes, activeTakeId]);

  if (!ready || !state || !capabilities) {
    return (
      <div className="app">
        <div className="empty">Cargando Reactor Studio…</div>
      </div>
    );
  }

  return (
    <div className="app">
      <Header
        shootModel={shootModel}
        onSelectModel={handleSelectModel}
        onOpenImporter={() => setImporterOpen(true)}
        onOpenAssistant={() => setAssistantOpen(true)}
      />

      <LiveSession model={shootModel}>
        <div className="app__body">
          {/* ── Columna izquierda: Guion + Bóveda ── */}
          <div className="app__col">
            <SceneList
              scenes={scenes}
              selectedId={selectedScene?.id ?? null}
              onSelect={handleSelectScene}
              shootModel={shootModel}
            />
            <ReferenceVault
              scene={selectedScene}
              onSwitchToOmni={() => handleSelectModel("reactor/fast-h3-omni")}
            />
          </div>

          {/* ── Columna central: Monitor + Barra de disparo + Timeline ── */}
          <div className="app__col app__col--center">
            <Monitor
              scene={selectedScene}
              takes={takes}
              activeTakeId={activeTakeId}
              onActiveTakeChange={(id) => {
                setSequenceIndex(null);
                setActiveTakeId(id);
              }}
              shootModel={shootModel}
              sequencePlaying={sequencePlaying}
              onVideoEnded={handleVideoEnded}
            />
            <ShootBar
              scene={selectedScene}
              model={shootModel}
              onOpenAssistant={() => setAssistantOpen(true)}
              onFixModel={() => selectedScene && setShootModel(selectedScene.model)}
              onShotFinished={(takeId) => {
                if (takeId) handleTakeCaptured(takeId);
                else setRightTab("takes");
              }}
            />
            <Timeline
              scenes={scenes}
              takes={takes}
              selectedId={selectedScene?.id ?? null}
              onSelect={handleSelectScene}
              onPlayTake={(takeId) => {
                setSequenceIndex(null);
                setActiveTakeId(takeId);
              }}
              sequencePlaying={sequencePlaying}
              playableSequenceCount={sequenceQueue.length}
              onToggleSequence={handleToggleSequence}
            />
          </div>

          {/* ── Columna derecha: Inspector con pestañas ── */}
          <div className="app__col">
            <section className="panel inspector-dock">
              <div className="inspector-tabs" role="tablist" aria-label="Inspector del estudio">
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "director"}
                  className={`inspector-tab${rightTab === "director" ? " inspector-tab--active" : ""}`}
                  onClick={() => setRightTab("director")}
                >
                  Dirección
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "shoot"}
                  className={`inspector-tab${rightTab === "shoot" ? " inspector-tab--active" : ""}`}
                  onClick={() => setRightTab("shoot")}
                >
                  Rodaje
                  {session?.attached ? <span className="dot dot--live" /> : null}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "takes"}
                  className={`inspector-tab${rightTab === "takes" ? " inspector-tab--active" : ""}`}
                  onClick={() => setRightTab("takes")}
                >
                  Tomas
                  <span className="inspector-tab__count">{takes.length}</span>
                </button>
              </div>

              <div className="inspector-content">
                {rightTab === "director" ? (
                  <DirectorDeck
                    scene={selectedScene}
                    model={shootModel}
                    onModelChange={(next) => setShootModel(next)}
                    onOpenAssistant={() => setAssistantOpen(true)}
                  />
                ) : null}

                {rightTab === "shoot" ? (
                  <ShootPanel
                    shootModel={shootModel}
                    onModelChange={handleSelectModel}
                    scene={selectedScene}
                    onTakeCaptured={handleTakeCaptured}
                  />
                ) : null}

                {rightTab === "takes" ? (
                  <TakeList
                    takes={takes}
                    scenes={scenes}
                    activeTakeId={activeTakeId}
                    onSelect={(id) => {
                      setSequenceIndex(null);
                      setActiveTakeId(id);
                    }}
                    onSelectScene={handleSelectScene}
                  />
                ) : null}
              </div>
            </section>
          </div>
        </div>
      </LiveSession>

      <TelemetryConsole />
      <Toasts />

      {importerOpen ? (
        <ScriptImporter
          model={shootModel}
          onClose={() => setImporterOpen(false)}
          onImported={(firstSceneId) => {
            if (firstSceneId) handleSelectScene(firstSceneId);
            setImporterOpen(false);
          }}
        />
      ) : null}

      {assistantOpen && selectedScene ? (
        <AssistantDrawer
          scene={selectedScene}
          onClose={() => setAssistantOpen(false)}
          onSwitchToOmni={() => handleSelectModel("reactor/fast-h3-omni")}
        />
      ) : null}
    </div>
  );
}

export default function App() {
  return (
    <StudioProvider>
      <Studio />
    </StudioProvider>
  );
}
