import { memo, useState } from "react";
import type { MachineInfo } from "../types";

interface PromptComposerProps {
  machines: MachineInfo[];
  selectedMachine: MachineInfo | null;
  targetChoice: string;
  autoApprove: boolean;
  visionSupported: boolean;
  visionOverride: boolean;
  submitting: boolean;
  enhancing: boolean;
  onTargetChange: (choice: string) => void;
  onAutoApproveChange: (v: boolean) => void;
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
  visionSupported,
  visionOverride,
  submitting,
  enhancing,
  onTargetChange,
  onAutoApproveChange,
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
    const ok = await onRun(trimmed);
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
            className={`checkbox ${autoApprove ? "checkbox-warn" : ""}`}
            title="Skip interactive approval prompts for this task (hard deny policies still apply)"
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
        placeholder="Describe what the agent should do across your fleet…"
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
            title="Ask the LLM to expand a vague or short prompt into clear step-by-step instructions"
          >
            {enhancing ? "Thinking…" : "Enhance"}
          </button>
          <button
            className="btn btn-primary"
            onClick={triggerRun}
            disabled={submitting || enhancing || !goal.trim()}
          >
            {submitting ? "Starting…" : "Run Task"}
          </button>
        </div>
      </div>
    </div>
  );
});
