/** Consola de telemetría: registro continuo de eventos del estudio con nivel y origen. */

import { useEffect, useMemo, useRef, useState } from "react";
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

  useEffect(() => {
    if (autoScroll && bodyRef.current) bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
  }, [visible, autoScroll]);

  return (
    <div className="console">
      <div className="panel__head">
        <span className="panel__title">Telemetría</span>
        <span className="badge mono">{visible.length} entrada(s)</span>
        {session?.attached ? (
          <span className="badge badge--error">
            <span className="dot dot--live" />
            ${(session.cost.spent_usd ?? 0).toFixed(4)} · {session.cost.ready_seconds.toFixed(1)}s
          </span>
        ) : null}
        <span className="spacer" />
        <input
          className="input"
          style={{ width: 210, height: 24, fontSize: 11 }}
          placeholder="Filtrar telemetría…"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        <label className="checkbox">
          <input type="checkbox" checked={autoScroll} onChange={(event) => setAutoScroll(event.target.checked)} />
          Auto
        </label>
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
