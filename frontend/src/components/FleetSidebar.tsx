import { memo } from "react";
import type { MachineInfo } from "../types";
import { osLabel, tierBadge } from "../utils";

interface FleetSidebarProps {
  machines: MachineInfo[];
  selectedId: string;
  probing: boolean;
  onSelect: (id: string) => void;
  onProbeAll: () => void;
  onToggleSidebar: () => void;
  displayMachineName: (m: MachineInfo) => string;
  maskText: (val: string | null | undefined) => string;
}

export const FleetSidebar = memo(function FleetSidebar({
  machines,
  selectedId,
  probing,
  onSelect,
  onProbeAll,
  onToggleSidebar,
  displayMachineName,
  maskText,
}: FleetSidebarProps) {
  return (
    <aside className="sidebar">
      <div className="panel-header">
        <span>Fleet ({machines.length})</span>
        <div className="panel-header-actions">
          <button className="btn btn-sm" onClick={onProbeAll} disabled={probing}>
            {probing ? "Probing…" : "Probe All"}
          </button>
          <button className="btn btn-sm" onClick={onToggleSidebar} title="Hide Fleet sidebar">
            «
          </button>
        </div>
      </div>
      <div className="machine-list">
        {machines.map((m) => {
          const online = Boolean(m.health?.online);
          const tb = tierBadge(m.tier);
          const isSelected = m.id === selectedId;
          return (
            <button
              key={m.id}
              className={`machine-card ${isSelected ? "selected" : ""}`}
              onClick={() => onSelect(m.id)}
            >
              <div className="machine-card-top">
                <span className={`dot ${online ? "dot-green" : "dot-red"}`} />
                <span className="machine-name">{displayMachineName(m)}</span>
                <span className={`badge ${tb.cls}`}>{tb.label}</span>
              </div>
              <div className="machine-meta">
                <span>{osLabel(m.os)}</span>
                <span>·</span>
                <span>{m.transport}</span>
                {m.health?.latency_ms != null && (
                  <>
                    <span>·</span>
                    <span>{m.health.latency_ms}ms</span>
                  </>
                )}
              </div>
              {m.active_owner && (
                <div className="lease-tag">Active: {maskText(m.active_owner)}</div>
              )}
              {!online && m.health?.error && (
                <div className="offline-err">{maskText(m.health.error).slice(0, 70)}</div>
              )}
            </button>
          );
        })}
      </div>
    </aside>
  );
});
