import { memo, useState } from "react";
import type { MachineInfo } from "../types";

interface PromptComposerProps {
  machines: MachineInfo[];
  selectedMachine: MachineInfo | null;
  targetChoice: string;
  autoApprove: boolean;
  autoEnhance: boolean;
  visionSupported: boolean;
  visionOverride: boolean;
  submitting: boolean;
  enhancing: boolean;
  onTargetChange: (choice: string) => void;
  onAutoApproveChange: (v: boolean) => void;
  onAutoEnhanceChange: (v: boolean) => void;
  onVisionOverrideChange: (v: boolean) => void;
  onEnhance: (goal: string) => Promise<string | null>;
  onRun: (goal: string) => Promise<boolean>;
  displayMachineName: (m: MachineInfo) => string;
}

export const PromptComposer = memo(function PromptComposer({
  machines,
  selectedMachine,
  targetChoice,
  autoApprove,
  autoEnhance,
  visionSupported,
  visionOverride,
  submitting,
  enhancing,
  onTargetChange,
  onAutoApproveChange,
  onAutoEnhanceChange,
  onVisionOverrideChange,
  onEnhance,
  onRun,
  displayMachineName,
}: PromptComposerProps) {
  // Local textarea state isolates every keystroke from re-rendering App, Sidebar, LiveViewer, or Step lists!
  const [goal, setGoal] = useState("");

  const triggerRun = async () => {
    const trimmed = goal.trim();
    if (!trimmed || submitting || enhancing) return;
    let toSubmit = trimmed;
    if (autoEnhance) {
      const enhanced = await onEnhance(trimmed);
      if (enhanced) {
        toSubmit = enhanced;
        setGoal(enhanced);
      }
    }
    const ok = await onRun(toSubmit);
    if (ok) setGoal("");
  };

  const triggerEnhance = async () => {
    const trimmed = goal.trim();
    if (!trimmed || submitting || enhancing) return;
    const enhanced = await onEnhance(trimmed);
    if (enhanced) setGoal(enhanced);
  };

  return (
    <div className="composer">
      <div className="composer-row">
        <select
          className="select composer-target"
          value={targetChoice}
          onChange={(e) => onTargetChange(e.target.value)}
        >
          <option value="__selected__">
            Target: {selectedMachine ? displayMachineName(selectedMachine) : "Selected"}
          </option>
          <option value="__auto__">Target: Auto / Multi-Machine</option>
          {machines.map((m) => (
            <option key={m.id} value={m.id}>
              Target: {displayMachineName(m)} (T{m.tier})
            </option>
          ))}
        </select>
        <div className="composer-toggles">
          <label
            className={`checkbox ${autoEnhance ? "checkbox-accent" : ""}`}
            title="Automatically expand/clarify your prompt with the LLM before running each task"
          >
            <input
              type="checkbox"
              checked={autoEnhance}
              onChange={(e) => onAutoEnhanceChange(e.target.checked)}
            />
            Auto-enhance
          </label>
          <label
            className={`checkbox ${autoApprove ? "checkbox-warn" : ""}`}
            title="Skip interactive approval prompts for this task (hard deny and high-risk rules still apply)"
          >
            <input
              type="checkbox"
              checked={autoApprove}
              onChange={(e) => onAutoApproveChange(e.target.checked)}
            />
            Auto-approve
          </label>
          <label
            className="checkbox"
            title={
              visionSupported
                ? "Send screenshots to the vision-language model"
                : "Disabled: active model is configured as text-only (enable Vision in Settings for VLMs)"
            }
            style={{ opacity: visionSupported ? 1 : 0.55 }}
          >
            <input
              type="checkbox"
              checked={Boolean(visionSupported && visionOverride)}
              disabled={!visionSupported}
              onChange={(e) => onVisionOverrideChange(e.target.checked)}
            />
            {visionSupported ? "Vision" : "Vision (VLM only)"}
          </label>
        </div>
      </div>
      <textarea
        className="textarea"
        rows={3}
        placeholder={
          autoEnhance
            ? "Describe your goal (Auto-enhance ON — will expand automatically on Run)…"
            : "Describe what the agent should do across your fleet…"
        }
        value={goal}
        onChange={(e) => setGoal(e.target.value)}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
            triggerRun();
          }
        }}
      />
      <div className="composer-footer">
        <span className="muted">⌘+Enter to run</span>
        <div className="panel-header-actions">
          <button
            className="btn btn-sm"
            onClick={triggerEnhance}
            disabled={enhancing || submitting || !goal.trim()}
            title="Preview an expanded step-by-step prompt before running"
          >
            {enhancing ? "Enhancing…" : "Enhance"}
          </button>
          <button
            className="btn btn-primary"
            onClick={triggerRun}
            disabled={submitting || enhancing || !goal.trim()}
          >
            {enhancing ? "Enhancing…" : submitting ? "Starting…" : "Run Task"}
          </button>
        </div>
      </div>
    </div>
  );
});
