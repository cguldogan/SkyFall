import { memo, useMemo } from "react";
import type { MachineInfo } from "../types";
import { buildMachineSetupPrompt, tierBadge, type WindowItem } from "../utils";

interface LiveViewerPaneProps {
  selectedMachine: MachineInfo | null;
  privacyMode: boolean;
  blurStream: boolean;
  viewerViewOnly: boolean;
  iframeKey: number;
  probing: boolean;
  copiedId: string | null;
  windowsList: WindowItem[];
  selectedWindowKey: string;
  loadingWindows: boolean;
  capturingFrame: boolean;
  windowStatusMsg: string | null;
  onBlurChange: (v: boolean) => void;
  onViewOnlyChange: (v: boolean) => void;
  onReloadStream: () => void;
  onLoadWindows: () => void;
  onSelectWindowKey: (k: string) => void;
  onCaptureWindow: () => void;
  onCopyText: (key: string, text: string) => void;
  onProbeAll: () => void;
  displayMachineName: (m: MachineInfo) => string;
  displayMachineId: (id: string | null | undefined) => string;
  displayHost: (host: string) => string;
  maskText: (val: string | null | undefined) => string;
}

export const LiveViewerPane = memo(function LiveViewerPane({
  selectedMachine,
  privacyMode,
  blurStream,
  viewerViewOnly,
  iframeKey,
  probing,
  copiedId,
  windowsList,
  selectedWindowKey,
  loadingWindows,
  capturingFrame,
  windowStatusMsg,
  onBlurChange,
  onViewOnlyChange,
  onReloadStream,
  onLoadWindows,
  onSelectWindowKey,
  onCaptureWindow,
  onCopyText,
  onProbeAll,
  displayMachineName,
  displayMachineId,
  displayHost,
  maskText,
}: LiveViewerPaneProps) {
  const offlinePrompt = useMemo(
    () => (selectedMachine && !selectedMachine.health?.online ? buildMachineSetupPrompt(selectedMachine) : ""),
    [selectedMachine]
  );

  if (!selectedMachine) {
    return (
      <main className="viewer-pane">
        <div className="empty-stage">Select a machine from the fleet sidebar.</div>
      </main>
    );
  }

  const badge = tierBadge(selectedMachine.tier);

  return (
    <main className="viewer-pane">
      <div className="viewer-header">
        <div>
          <div className="viewer-title-row">
            <h2>{displayMachineName(selectedMachine)}</h2>
            <span className={`badge ${badge.cls}`}>{badge.label}</span>
            <span className="policy-pill">
              Shell: {selectedMachine.policy.allow_shell ? "ON" : "OFF"}
            </span>
            <span className="policy-pill">
              Files: {selectedMachine.policy.allow_files ? "ON" : "OFF"}
            </span>
            <span className="policy-pill">
              FG: {selectedMachine.policy.allow_foreground ? "ON" : "OFF"}
            </span>
          </div>
          <div className="viewer-sub">
            ID: <code>{displayMachineId(selectedMachine.id)}</code> · Host:{" "}
            <code>{displayHost(selectedMachine.host)}</code>
            {selectedMachine.allowed_callers.length > 0 && (
              <>
                {" "}· Callers:{" "}
                <code>
                  {privacyMode
                    ? `${selectedMachine.allowed_callers.length} allowed`
                    : selectedMachine.allowed_callers.join(", ")}
                </code>
              </>
            )}
          </div>
        </div>
        <div className="viewer-actions">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={blurStream}
              onChange={(e) => onBlurChange(e.target.checked)}
            />
            Blur
          </label>
          {selectedMachine.transport === "spacesd" && (
            <>
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={viewerViewOnly}
                  onChange={(e) => onViewOnlyChange(e.target.checked)}
                />
                View-only
              </label>
              <button className="btn btn-sm" onClick={onReloadStream}>
                Reload Stream
              </button>
              <a
                className="btn btn-sm"
                href={`/proxy/${selectedMachine.id}/open${viewerViewOnly ? "?view_only=true" : ""}`}
                target="_blank"
                rel="noreferrer"
              >
                Pop Out
              </a>
            </>
          )}
        </div>
      </div>

      {selectedMachine.tier === 2 || selectedMachine.transport !== "spacesd" ? (
        <div className="scoped-viewer">
          <div className="sensitive-banner">
            <strong>Tier 2 Sensitive Machine (Host-Enforced Bounded Mode)</strong> — Remote shell,
            arbitrary file I/O, and full-desktop streaming are disabled. Only authorized window
            frames from allowlisted apps appear below.
          </div>
          <div className="scoped-controls">
            <button className="btn btn-sm" onClick={onLoadWindows} disabled={loadingWindows}>
              {loadingWindows ? "Listing…" : "List Allowed Windows"}
            </button>
            {windowsList.length > 0 && (
              <>
                <select
                  className="select"
                  value={selectedWindowKey}
                  onChange={(e) => onSelectWindowKey(e.target.value)}
                >
                  {windowsList.map((w) => {
                    const key = `${w.pid}::${w.window_id}`;
                    return (
                      <option key={key} value={key}>
                        {w.off_screen ? "[off-screen] " : ""}
                        {w.app ? `[${maskText(w.app)}] ` : ""}
                        {privacyMode
                          ? `Window ${w.window_id}`
                          : w.title || `Window ${w.window_id}`}{" "}
                        (pid {w.pid})
                      </option>
                    );
                  })}
                </select>
                <button
                  className="btn btn-sm btn-primary"
                  onClick={onCaptureWindow}
                  disabled={capturingFrame}
                >
                  {capturingFrame ? "Capturing…" : "Capture Window Frame"}
                </button>
              </>
            )}
            {windowStatusMsg && (
              <span className="muted" style={{ fontSize: 11 }}>
                {windowStatusMsg}
              </span>
            )}
          </div>
          <div className="frame-stage">
            {selectedMachine.latest_frame ? (
              <div className="frame-wrap">
                <img
                  className={blurStream ? "stream-blurred" : ""}
                  src={`data:${selectedMachine.latest_frame.mime};base64,${selectedMachine.latest_frame.image_b64}`}
                  alt={`Latest window capture from ${displayMachineName(selectedMachine)}`}
                />
                <div className="frame-caption">
                  Captured via {selectedMachine.latest_frame.source} at{" "}
                  {new Date(selectedMachine.latest_frame.captured_at).toLocaleTimeString()}
                </div>
              </div>
            ) : (
              <div className="empty-stage">
                No scoped window capture yet. Run a task or click{" "}
                <strong>List Allowed Windows</strong> to inspect an allowlisted app.
              </div>
            )}
          </div>
        </div>
      ) : selectedMachine.health?.online ? (
        <div className="iframe-stage">
          <iframe
            className={blurStream ? "stream-blurred" : ""}
            key={`${selectedMachine.id}-${iframeKey}-${viewerViewOnly ? "ro" : "rw"}`}
            src={`/proxy/${selectedMachine.id}/open${viewerViewOnly ? "?view_only=true" : ""}`}
            title={`Live stream for ${displayMachineName(selectedMachine)}`}
            allow="clipboard-read; clipboard-write; fullscreen"
          />
        </div>
      ) : (
        <div className="empty-stage">
          <div className="offline-setup-box">
            <h3>{displayMachineName(selectedMachine)} is offline</h3>
            <p>
              Paste this prompt into an AI agent on{" "}
              <code>{displayMachineName(selectedMachine)}</code> (
              <code>{displayHost(selectedMachine.host)}</code>), then click{" "}
              <strong>Probe All</strong>:
            </p>
            <pre className="code-block setup-prompt-pre">{maskText(offlinePrompt)}</pre>
            <div className="offline-setup-actions">
              <button
                className="btn btn-sm btn-primary"
                onClick={() => onCopyText(`setup-${selectedMachine.id}`, offlinePrompt)}
              >
                {copiedId === `setup-${selectedMachine.id}`
                  ? "Copied!"
                  : "Copy Agent Setup Prompt"}
              </button>
              <button className="btn btn-sm" onClick={onProbeAll} disabled={probing}>
                {probing ? "Probing…" : "Probe Now"}
              </button>
            </div>
            {selectedMachine.health?.error && (
              <pre className="err-box">{maskText(selectedMachine.health.error)}</pre>
            )}
          </div>
        </div>
      )}
    </main>
  );
});
