import { memo, useRef, useState } from "react";
import { useSpeechDictation } from "../hooks/useSpeechDictation";
import type { MachineInfo } from "../types";

interface PromptComposerProps {
  machines: MachineInfo[];
  selectedMachine: MachineInfo | null;
  targetChoice: string;
  autoApprove: boolean;
  autoEnhance: boolean;
  visionSupported: boolean;
  visionOverride: boolean;
  localSttAvailable?: boolean;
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
  localSttAvailable = false,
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
  const goalRef = useRef(goal);
  goalRef.current = goal;

  const dictation = useSpeechDictation({
    getBaseText: () => goalRef.current,
    onTextChange: setGoal,
    localSttAvailable,
  });

  const busy = submitting || enhancing || dictation.transcribing;

  const triggerRun = async () => {
    let latestGoal = goalRef.current;
    if (dictation.listening) {
      const transcribed = await dictation.stop();
      if (transcribed !== null) latestGoal = transcribed;
    }
    const trimmed = latestGoal.trim();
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
    let latestGoal = goalRef.current;
    if (dictation.listening) {
      const transcribed = await dictation.stop();
      if (transcribed !== null) latestGoal = transcribed;
    }
    const trimmed = latestGoal.trim();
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
        className={`textarea ${dictation.listening ? "textarea-listening" : ""}`}
        rows={3}
        placeholder={
          dictation.listening
            ? "Listening… speak your command (click Stop or ⌘+Enter to run)"
            : autoEnhance
            ? "Describe your goal (Auto-enhance ON — will expand automatically on Run)…"
            : "Describe what the agent should do across your fleet…"
        }
        value={goal}
        onChange={(e) => setGoal(e.target.value)}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
            void triggerRun();
          }
        }}
      />
      {dictation.statusText && !dictation.error && (
        <div className="composer-status-row" role="status" aria-live="polite">
          <span className="composer-status">{dictation.statusText}</span>
          {dictation.listening && dictation.engine === "local_whisper" && (
            <div className="mic-meter" aria-label="Live microphone input level">
              <div
                className="mic-meter-fill"
                style={{ width: `${Math.max(4, dictation.audioLevel)}%` }}
              />
            </div>
          )}
        </div>
      )}
      {dictation.error && (
        <div className="composer-hint" role="alert">
          {dictation.error}
        </div>
      )}
      <div className="composer-footer">
        <span className="muted">⌘+Enter to run</span>
        <div className="panel-header-actions">
          <button
            type="button"
            className={`btn btn-sm btn-mic ${dictation.listening ? "btn-mic-live" : ""}`}
            onClick={dictation.toggle}
            disabled={!dictation.supported || submitting || enhancing || dictation.transcribing}
            title={
              !dictation.supported
                ? "Voice dictation unavailable in this browser"
                : dictation.transcribing
                ? "Transcribing locally with Whisper…"
                : dictation.listening
                ? "Stop recording & transcribe"
                : dictation.engine === "local_whisper"
                ? `Dictate offline with local Whisper (mic permission: ${dictation.permission})`
                : `Dictate prompt using browser Web Speech API (mic permission: ${dictation.permission})`
            }
            aria-pressed={dictation.listening}
          >
            {dictation.transcribing ? (
              <span>Transcribing…</span>
            ) : dictation.listening ? (
              <>
                <span className="mic-pulse" />
                <span>Stop</span>
              </>
            ) : (
              <>
                <svg
                  width="13"
                  height="13"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                  <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                  <line x1="12" x2="12" y1="19" y2="22" />
                </svg>
                <span>Dictate</span>
              </>
            )}
          </button>
          <button
            className="btn btn-sm"
            onClick={() => void triggerEnhance()}
            disabled={busy || (!goal.trim() && !dictation.listening)}
            title="Preview an expanded step-by-step prompt before running"
          >
            {enhancing ? "Enhancing…" : "Enhance"}
          </button>
          <button
            className="btn btn-primary"
            onClick={() => void triggerRun()}
            disabled={busy || (!goal.trim() && !dictation.listening)}
          >
            {dictation.transcribing
              ? "Transcribing…"
              : enhancing
              ? "Enhancing…"
              : submitting
              ? "Starting…"
              : "Run Task"}
          </button>
        </div>
      </div>
    </div>
  );
});
