/** Botón de minimizar compartido por las secciones del flight deck. */

import { useState } from "react";

export function useCollapsed(initial = false): [boolean, () => void] {
  const [collapsed, setCollapsed] = useState(initial);
  return [collapsed, () => setCollapsed((value) => !value)];
}

export function CollapseButton({
  collapsed,
  onToggle,
}: {
  collapsed: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      className="btn btn--sm btn--ghost"
      type="button"
      style={{ padding: "0 7px", fontSize: 10.5, lineHeight: 1.7 }}
      title={collapsed ? "Desplegar sección" : "Minimizar sección"}
      aria-expanded={!collapsed}
      onClick={onToggle}
    >
      {collapsed ? "▸" : "▾"}
    </button>
  );
}
