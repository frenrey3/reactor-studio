/** Reactor Studio // Flight Deck — layout principal. */

import { useEffect, useMemo, useState } from "react";
import { StudioProvider, useStudio } from "./store";
import { LiveSession } from "./session";
import { SceneList } from "./components/SceneList";
import { ReferenceVault } from "./components/ReferenceVault";
import { Monitor } from "./components/Monitor";
import { Timeline } from "./components/Timeline";
import { ShootPanel } from "./components/ShootPanel";
import { DirectorDeck } from "./components/DirectorDeck";
import { TakeList } from "./components/TakeList";
import { TelemetryConsole } from "./components/TelemetryConsole";
import { AssistantDrawer } from "./components/AssistantDrawer";
import { ScriptImporter } from "./components/ScriptImporter";
import { api } from "./api";

function Header({
  shootModel,
  onOpenImporter,
  onOpenAssistant,
}: {
  shootModel: string;
  onOpenImporter: () => void;
  onOpenAssistant: () => void;
}) {
  const { version, capabilities, session, reloadCredentials, busy } = useStudio();
  const cost = session?.cost;
  const spent = cost?.spent_usd ?? 0;
  const ceiling = cost?.ceiling_usd ?? 0;
  const ratio = ceiling > 0 ? Math.min(1, spent / ceiling) : 0;
  const hot = ratio >= 0.8;

  return (
    <header className="header">
      <div className="header__brand">
        <span className="header__title">Reactor Studio</span>
        <span className="header__subtitle">Flight Deck · v{version}</span>
      </div>

      <div className="header__group">
        <span className={`badge ${capabilities?.reactor_configured ? "badge--ok" : "badge--warn"}`}>
          <span className={`dot ${capabilities?.reactor_configured ? "dot--ok" : "dot--warn"}`} />
          Reactor
        </span>
        <span className={`badge ${capabilities?.meta_configured ? "badge--ok" : "badge--warn"}`}>
          <span className={`dot ${capabilities?.meta_configured ? "dot--ok" : "dot--warn"}`} />
          Meta {capabilities?.meta_model ? `· ${capabilities.meta_model}` : ""}
        </span>
      </div>

      <div className="header__group">
        <span className={`badge ${session?.attached ? "badge--error" : ""}`}>
          <span className={`dot ${session?.attached ? "dot--live" : ""}`} />
          {session?.attached ? `EN VIVO · ${shootModel.split("/")[1]}` : "SIN SESIÓN"}
        </span>
        {session?.attached ? (
          <span className="badge mono">
            RTT {session.connection?.rtt_ms != null ? `${Math.round(session.connection.rtt_ms)}ms` : "—"} ·{" "}
            {session.recorder?.frames ?? 0} frames
          </span>
        ) : null}
      </div>

      <div className="header__group cost">
        <div className="row">
          <span className="badge mono">
            ${spent.toFixed(4)} / ${ceiling.toFixed(2)}
          </span>
          <span className="counter mono">{(cost?.ready_seconds ?? 0).toFixed(1)}s READY</span>
        </div>
        <div className="cost__bar">
          <div className={`cost__fill${hot ? " cost__fill--hot" : ""}`} style={{ width: `${ratio * 100}%` }} />
        </div>
      </div>

      <div className="spacer" />

      <div className="row">
        <button className="btn" onClick={onOpenImporter} type="button">
          Importar guion
        </button>
        <button className="btn" onClick={onOpenAssistant} type="button">
          Asistente Meta
        </button>
        <button className="btn btn--ghost" onClick={() => void reloadCredentials()} disabled={busy} type="button">
          Recargar claves
        </button>
        <button
          className="btn btn--ghost"
          type="button"
          onClick={() => void api.bootstrap().catch(() => undefined)}
          title="El backend solo escucha en 127.0.0.1 y las claves viven en memoria"
        >
          127.0.0.1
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
  const { ready, state, capabilities } = useStudio();
  const [selectedSceneId, setSelectedSceneId] = useState<string | null>(null);
  const [shootModel, setShootModel] = useState<string>("reactor/longlive-v2");
  const [importerOpen, setImporterOpen] = useState(false);
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [activeTakeId, setActiveTakeId] = useState<string | null>(null);

  useEffect(() => {
    if (capabilities?.default_model) setShootModel(capabilities.default_model);
  }, [capabilities?.default_model]);

  const scenes = state?.scenes ?? [];

  useEffect(() => {
    if (!selectedSceneId && scenes.length > 0) setSelectedSceneId(scenes[0].id);
  }, [scenes, selectedSceneId]);

  const selectedScene = useMemo(
    () => scenes.find((scene) => scene.id === selectedSceneId) ?? scenes[0] ?? null,
    [scenes, selectedSceneId],
  );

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
        onOpenImporter={() => setImporterOpen(true)}
        onOpenAssistant={() => setAssistantOpen(true)}
      />

      <LiveSession model={shootModel}>
        <div className="app__body">
          <div className="app__col">
            <SceneList
              scenes={scenes}
              selectedId={selectedScene?.id ?? null}
              onSelect={setSelectedSceneId}
              shootModel={shootModel}
            />
            <ReferenceVault scene={selectedScene} />
          </div>

          <div className="app__col app__col--center">
            <Monitor
              scenes={scenes}
              takes={state.takes}
              activeTakeId={activeTakeId}
              onActiveTakeChange={setActiveTakeId}
              shootModel={shootModel}
            />
            <Timeline scenes={scenes} takes={state.takes} selectedId={selectedScene?.id ?? null} onSelect={setSelectedSceneId} />
          </div>

          <div className="app__col">
            <ShootPanel shootModel={shootModel} onModelChange={setShootModel} scene={selectedScene} />
            <DirectorDeck scene={selectedScene} model={shootModel} />
            <TakeList
              takes={state.takes}
              scenes={scenes}
              activeTakeId={activeTakeId}
              onSelect={setActiveTakeId}
            />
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
            if (firstSceneId) setSelectedSceneId(firstSceneId);
            setImporterOpen(false);
          }}
        />
      ) : null}

      {assistantOpen && selectedScene ? (
        <AssistantDrawer scene={selectedScene} onClose={() => setAssistantOpen(false)} />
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
