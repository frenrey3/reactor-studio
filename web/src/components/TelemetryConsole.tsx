/** Consola de telemetría plegada por defecto para dar máximo protagonismo al estudio. */

import { useEffect, useMemo, useRef, useState } from "react";
import { CollapseButton, useCollapsed } from "./collapse";
import { useStudio } from "../store";

const LEVEL_CLASS: Record<string, string> = {
  OK: "badge--ok",
  INFO: "badge--info",
  WARN: "badge--warn",
  ERROR: "badge--error",
};

const LEVEL_COLOR: Record<string, string> = {
  OK: "var(--emerald)",
  INFO: "var(--text-secondary)",
  WARN: "var(--amber-bright)",
  ERROR: "var(--crimson)",
};

export function TelemetryConsole() {
  const { telemetry, session } = useStudio();
  const [filter, setFilter] = useState("");
  const [autoScroll, setAutoScroll] = useState(true);
  const [collapsed, toggleCollapsed] = useCollapsed(true);
  const bodyRef = useRef<HTMLDivElement | null>(null);

  const visible = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    if (!needle) return telemetry;
    return telemetry.filter(
      (entry) =>
        entry.message.toLowerCase().includes(needle) ||
        entry.source.toLowerCase().includes(needle) ||
        entry.level.toLowerCase().includes(needle),
    );
  }, [telemetry, filter]);

  const latest = telemetry[telemetry.length - 1];

  useEffect(() => {
    if (!collapsed && autoScroll && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [visible, autoScroll, collapsed]);

  return (
    <div className={`console${collapsed ? " console--collapsed" : ""}`}>
      <div className="panel__head" style={{ padding: "5px 14px" }}>
        <span className="panel__title">Telemetría</span>
        <span className="badge mono">{visible.length}</span>
        {session?.attached ? (
          <span className="badge badge--error">
            <span className="dot dot--live" />
            ${(session.cost.spent_usd ?? 0).toFixed(4)} · {session.cost.ready_seconds.toFixed(1)}s
          </span>
        ) : null}
        {collapsed && latest ? (
          <span className="console__preview">
            [{latest.source}] {latest.message}
          </span>
        ) : null}
        <span className="spacer" />
        {!collapsed ? (
          <>
            <input
              className="input"
              style={{ width: 200, height: 24, fontSize: 11, padding: "2px 8px" }}
              placeholder="Filtrar telemetría…"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
            <label className="checkbox">
              <input type="checkbox" checked={autoScroll} onChange={(event) => setAutoScroll(event.target.checked)} />
              Auto
            </label>
          </>
        ) : null}
        <CollapseButton collapsed={collapsed} onToggle={toggleCollapsed} />
      </div>
      <div className="console__body" ref={bodyRef}>
        {visible.length === 0 ? <div className="empty">Sin eventos todavía.</div> : null}
        {visible.map((entry) => (
          <div className="console__line" key={entry.seq}>
            <span className="console__time">{entry.timestamp.slice(11, 23)}</span>
            <span className={`badge ${LEVEL_CLASS[entry.level] ?? ""}`} style={{ justifyContent: "center" }}>
              {entry.level}
            </span>
            <span style={{ color: LEVEL_COLOR[entry.level] ?? "var(--text-muted)" }}>{entry.source}</span>
            <span className="console__msg">{entry.message}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
