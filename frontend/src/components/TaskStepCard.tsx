import { memo } from "react";
import type { TaskStep } from "../types";
import { MarkdownContent } from "./MarkdownContent";

interface TaskStepCardProps {
  step: TaskStep;
  displayMachineId: (id: string | null | undefined) => string;
  maskText: (val: string | null | undefined) => string;
}

export const TaskStepCard = memo(function TaskStepCard({
  step,
  displayMachineId,
  maskText,
}: TaskStepCardProps) {
  const rendered = maskText(step.content);
  return (
    <div className={`step-card step-${step.kind}`}>
      <div className="step-head">
        <span className="step-num">#{step.step}</span>
        <span className="step-kind">{step.kind}</span>
        {step.machine_id && <code>{displayMachineId(step.machine_id)}</code>}
        {step.tool && <strong>{step.tool}</strong>}
        {step.effect && <span className={`effect-pill effect-${step.effect}`}>{step.effect}</span>}
      </div>
      {step.kind === "assistant" ? (
        <div className="step-md">
          <MarkdownContent text={rendered} compact />
        </div>
      ) : (
        <pre className="step-content">{rendered}</pre>
      )}
    </div>
  );
});
