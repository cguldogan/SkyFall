export interface NodeHealth {
  machine_id: string;
  online: boolean;
  latency_ms: number | null;
  transport: string;
  tier: number;
  viewer_mode: "spacesd_iframe" | "scoped_frames" | "none";
  viewer_url: string | null;
  capabilities: string[];
  error: string | null;
  checked_at: string;
}

export interface FrameSnapshot {
  machine_id: string;
  image_b64: string;
  mime: string;
  source: string;
  window_title: string | null;
  captured_at: string;
}

export interface MachinePolicy {
  allow_shell: boolean;
  allow_files: boolean;
  allow_foreground: boolean;
  require_approval_for_shell: boolean;
  require_approval_for_foreground: boolean;
  require_approval_for_actions: boolean;
  allowed_apps: string[];
  denied_apps: string[];
}

export interface MachineInfo {
  id: string;
  name: string;
  os: "macos" | "windows" | "linux";
  tier: 1 | 2 | 3;
  transport: "spacesd" | "ssh_driver" | "local_driver";
  host: string;
  port?: number;
  scheme?: "http" | "https";
  ssh_target?: string | null;
  cua_driver_path?: string;
  token_env?: string | null;
  tags: string[];
  description: string;
  allowed_callers: string[];
  policy: MachinePolicy;
  health: NodeHealth | null;
  active_owner: string | null;
  latest_frame: FrameSnapshot | null;
}

export interface TaskStep {
  step: number;
  kind: "assistant" | "tool_call" | "tool_result" | "approval" | "system";
  timestamp: string;
  machine_id: string | null;
  tool: string | null;
  arguments: Record<string, unknown> | null;
  content: string;
  effect: string | null;
  verified: boolean | null;
  has_screenshot: boolean;
}

export interface TaskRecord {
  id: string;
  goal: string;
  caller: string;
  target_machine: string | null;
  vision: boolean;
  auto_approve?: boolean;
  continue_session?: boolean;
  session_key?: string | null;
  max_steps: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  compactions?: number;
  status:
    | "queued"
    | "running"
    | "waiting_approval"
    | "waiting_input"
    | "completed"
    | "failed"
    | "cancelled";
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  final_answer: string | null;
  error: string | null;
  steps: TaskStep[];
}

export interface ApprovalRequest {
  id: string;
  task_id: string | null;
  caller: string;
  machine_id: string;
  tool: string;
  arguments: Record<string, unknown>;
  reason: string;
  risk_level: "low" | "medium" | "high";
  status: string;
  created_at: string;
}

export interface UserQuestion {
  id: string;
  task_id: string | null;
  caller: string;
  machine_id: string | null;
  question: string;
  context: string;
  options: string[];
  status: string;
  answer: string | null;
  created_at: string;
}

export interface AuditEntry {
  timestamp: string;
  event: string;
  caller: string;
  task_id: string | null;
  machine_id: string | null;
  tool: string | null;
  decision: string | null;
  ok: boolean | null;
  effect: string | null;
  duration_ms: number | null;
  summary: string;
}

export interface HealthSummary {
  ok: boolean;
  llm: {
    base_url: string;
    model: string;
    context_window: number;
    vision: boolean;
  };
  stt?: {
    available: boolean;
    engine: string | null;
    model?: string | null;
  };
  public_url: string;
  machines_count: number;
  pending_approvals: number;
}
