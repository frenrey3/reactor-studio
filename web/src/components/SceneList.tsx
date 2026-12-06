/** Lista de escenas: selección, alta, duplicado y borrado. */

import type { Scene } from "../types";
import { api } from "../api";
import { CollapseButton, useCollapsed } from "./collapse";
import { useStudio } from "../store";

interface Props {
  scenes: Scene[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  shootModel: string;
}

function formatDuration(value: number): string {
  return Number.isInteger(value) ? `${value}s` : `${value.toFixed(3)}s`;
}

export function SceneList({ scenes, selectedId, onSelect, shootModel }: Props) {
  const { run, refresh } = useStudio();
  const [collapsed, toggleCollapsed] = useCollapsed();

  const create = async () => {
    await run(async () => {
      const created = await api.createScene();
      onSelect(created.scene.id);
      await refresh();
    });
  };

  const duplicate = async (id: string) => {
    await run(async () => {
      const created = await api.createScene(undefined, id);
      onSelect(created.scene.id);
      await refresh();
    });
  };

  const remove = async (id: string) => {
    await run(async () => {
      await api.deleteScene(id);
      await refresh();
    });
  };

  return (
    <section
      className={`panel${collapsed ? " panel--collapsed" : ""}`}
      style={{ flex: collapsed ? "0 0 auto" : "0.85 1 0", minHeight: 0 }}
    >
      <div className="panel__head">
        <span className="panel__title">Guion · {scenes.length} escena(s)</span>
        <span className="spacer" />
        <button className="btn btn--sm" type="button" onClick={() => void create()}>
          + Escena
        </button>
        <CollapseButton collapsed={collapsed} onToggle={toggleCollapsed} />
      </div>
      <div className="panel__body panel__body--flush scroll-y">
        {scenes.length === 0 ? <div className="empty">Sin escenas.</div> : null}
        {scenes.map((scene, index) => {
          const active = scene.id === selectedId;
          const mismatch = scene.model !== shootModel;
          return (
            <div
              key={scene.id}
              className={`scene-item${active ? " scene-item--active" : ""}`}
              onClick={() => onSelect(scene.id)}
              role="button"
              tabIndex={0}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") onSelect(scene.id);
              }}
            >
              <span className="scene-item__index">{String(index + 1).padStart(2, "0")}</span>
              <div style={{ minWidth: 0 }}>
                <div className="scene-item__title">{scene.title}</div>
                <div className="scene-item__meta">
                  {scene.model.split("/")[1]} · {formatDuration(scene.duration)} ·{" "}
                  {scene.resolution}
                  {scene.generate_audio && scene.model === "reactor/fast-h3-omni" ? " · audio" : ""}
                  {scene.reference_ids.length > 0 ? ` · ${scene.reference_ids.length} ref` : ""}
                  {mismatch ? " · ⚠ motor distinto" : ""}
                </div>
              </div>
              <div className="row" style={{ gap: 3 }}>
                <button
                  className="btn btn--sm btn--ghost btn--icon"
                  type="button"
                  title="Duplicar escena"
                  onClick={(event) => {
                    event.stopPropagation();
                    void duplicate(scene.id);
                  }}
                >
                  ⧉
                </button>
                <button
                  className="btn btn--sm btn--ghost btn--icon btn--danger"
                  type="button"
                  title="Eliminar escena"
                  disabled={scenes.length <= 1}
                  onClick={(event) => {
                    event.stopPropagation();
                    void remove(scene.id);
                  }}
                >
                  ✕
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
