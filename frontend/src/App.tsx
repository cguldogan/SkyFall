import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  ApprovalRequest,
  AuditEntry,
  FrameSnapshot,
  HealthSummary,
  MachineInfo,
  TaskRecord,
  TaskStep,
  UserQuestion,
} from "./types";

type RightTab = "drive" | "tasks" | "audit" | "settings" | "agents";

interface WindowItem {
  pid: number;
  window_id: string;
  title?: string;
  app?: string;
  off_screen?: boolean;
}

interface SessionSummary {
  session_key: string;
  turns: number;
  messages_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  context_window: number;
  usage_pct: number;
  compactions: number;
}

function formatContext(tokens: number): string {
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 === 0 ? 0 : 1)}M`;
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`;
  return String(tokens);
}

function osLabel(os: string): string {
  if (os === "macos") return "macOS";
  if (os === "windows") return "Windows";
  return "Linux";
}

function tierBadge(tier: number): { label: string; cls: string } {
  if (tier === 2) return { label: "T2 SENSITIVE", cls: "badge-tier2" };
  if (tier === 3) return { label: "T3 SANDBOX", cls: "badge-tier3" };
  return { label: "T1 FULL", cls: "badge-tier1" };
}

function buildMachineSetupPrompt(m: MachineInfo): string {
  const host = m.host || "<tailscale-ip>";
  if (m.tier === 2) {
    if (m.os === "windows") {
      return `Set up this Windows PC (${m.id}) as a Tier 2 SENSITIVE host (standalone cua-driver in host-enforced bounded mode, NO cua-spacesd, NO remote shell):
1. Install standalone cua-driver: irm https://cua.ai/driver/install.ps1 | iex
2. Create %USERPROFILE%\\.config\\cua-driver\\sensitive-manifest.yaml allowing ONLY approved apps and setting desktop.display: false.
3. Set user env vars: CUA_DRIVER_PERMISSION_MODE=bounded, CUA_DRIVER_CAPABILITY_MANIFEST_FILE, CUA_DRIVER_CAPABILITY_MANIFEST_APPROVED=1.
4. From an interactive desktop session, run: cua-driver autostart enable && cua-driver autostart kick
5. Verify over SSH with: cua-driver.exe status`;
    }
    return `Set up this ${osLabel(m.os)} machine (${m.id}) as a Tier 2 SENSITIVE host (standalone cua-driver in host-enforced bounded mode, NO cua-spacesd, NO remote shell):
1. Install standalone cua-driver: /bin/bash -c "$(curl -fsSL https://cua.ai/driver/install.sh)"
2. Create ~/.config/cua-driver/sensitive-manifest.yaml allowing ONLY approved apps/bundle_ids and setting desktop.display: false.
3. Start cua-driver in bounded mode with --permission-mode bounded --capability-manifest ~/.config/cua-driver/sensitive-manifest.yaml --approve-capability-manifest.
4. Confirm Tailscale SSH is enabled and verify: cua-driver permissions status --json`;
  }

  if (m.os === "macos") {
    return `Set up this Mac (${m.id}) as a Tailscale-only Tier 1 Cua host (no cua.ai account or cloud relay) so our cua-fleet controller can drive it and stream its desktop:
1. Check Tailscale is up: tailscale ip -4 (expected ${host}).
2. Install cua CLI non-interactively (no sign-in):
   curl -fsSL https://cua.ai/install.sh | sh -s -- --cli-only --yes --no-onboarding
3. Start cua-spacesd bound strictly to Tailscale with WhoIs auth:
   cua host setup --tailnet --share desktop --name ${m.id}
4. Check macOS permissions (Accessibility + Screen Recording must be granted in System Settings -> Privacy & Security; if headless, ensure Automatic Login is enabled).
5. Verify and report output:
   cua host status
   curl -i http://${host}:3211/health
   (Expect HTTP 204.)
Do NOT sign in to cua.ai, do NOT open port 3211 publicly, and do NOT print any tokens.`;
  }

  if (m.os === "windows") {
    return `Set up this Windows PC (${m.id}) as a Tailscale-only Tier 1 Cua host (no cua.ai account or cloud relay):
1. Verify Tailscale IPv4 via \`tailscale ip -4\` (expected ${host}) and confirm active interactive session via \`query session\`.
2. Install cua CLI non-interactively:
   & ([scriptblock]::Create((irm https://cua.ai/install.ps1))) -CliOnly -Yes -NoOnboarding
3. Start cua-spacesd on Tailscale:
   cua host setup --tailnet --share desktop --name ${m.id}
4. Allow TCP 3211 & UDP 3212 inbound ONLY from 100.64.0.0/10 in Windows Defender Firewall.
5. Verify: \`cua host status\` and \`curl.exe -i http://${host}:3211/health\` (expect HTTP 204).
Do NOT sign in to cua.ai and do NOT print tokens.`;
  }

  // Linux
  return `Set up this Linux machine (${m.id}) as a Tailscale-only Tier 1 Cua host (no cua.ai account or cloud relay) so our cua-fleet controller can drive it and stream its desktop:
1. Verify Tailscale IPv4: tailscale ip -4 (expected ${host}).
2. Install cua CLI non-interactively (no sign-in):
   curl -fsSL https://cua.ai/install.sh | sh -s -- --cli-only --yes --no-onboarding --modify-path
   export PATH="$HOME/.local/bin:$PATH"
3. Enable systemd linger so the user service survives logout:
   sudo loginctl enable-linger "$USER" || true
4. Start cua-spacesd bound strictly to Tailscale with WhoIs auth:
   cua host setup --tailnet --share desktop --name ${m.id}
5. If UFW or firewalld is active, allow TCP 3211 and UDP 3212 ONLY from 100.64.0.0/10 (Tailscale CGNAT).
6. Verify and report output:
   cua host status
   curl -i http://${host}:3211/health
   (Expect HTTP 204. Note whether a desktop/X11/Wayland session is active or if it's headless.)
Do NOT sign in to cua.ai, do NOT expose port 3211 publicly, and do NOT print any tokens.`;
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function redactPII(
  text: string,
  enabled: boolean,
  machineAliases: Map<string, string>,
  sensitiveTerms: string[]
): string {
  if (!enabled || !text) return text;
  let out = text;
  // Emails
  out = out.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[redacted-email]");
  // Tailscale domains
  out = out.replace(/\b[a-zA-Z0-9-]+\.[a-zA-Z0-9-]+\.ts\.net\b/gi, "[redacted.ts.net]");
  // IPv4 addresses
  out = out.replace(/\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b/g, "[redacted-ip]");
  // Home directory paths (macOS / Linux / Windows)
  out = out.replace(/\/Users\/[^/\s"'`]+/g, "/Users/[redacted]");
  out = out.replace(/\/home\/[^/\s"'`]+/g, "/home/[redacted]");
  out = out.replace(/[A-Za-z]:\\Users\\[^\\\s"'`]+/g, "C:\\Users\\[redacted]");
  // Bearer / long tokens
  out = out.replace(/Bearer\s+[A-Za-z0-9._~+/=-]{12,}/gi, "Bearer [redacted-token]");
  // Known machine IDs, names, and hostnames (longest first)
  for (const term of sensitiveTerms) {
    if (term.length < 3) continue;
    const alias = machineAliases.get(term.toLowerCase()) || "[redacted-host]";
    out = out.replace(new RegExp(escapeRegExp(term), "gi"), alias);
  }
  return out;
}

export function App() {
  const [health, setHealth] = useState<HealthSummary | null>(null);
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");
  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [questions, setQuestions] = useState<UserQuestion[]>([]);
  const [questionReply, setQuestionReply] = useState("");
  const [submittingAnswer, setSubmittingAnswer] = useState(false);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [wsConnected, setWsConnected] = useState(false);

  const [rightTab, setRightTab] = useState<RightTab>("drive");
  const [goal, setGoal] = useState("");
  const [targetChoice, setTargetChoice] = useState<string>("__selected__");
  const [visionOverride, setVisionOverride] = useState(false);
  const [autoApprove, setAutoApprove] = useState(false);
  const [keepContext, setKeepContext] = useState(true);
  const [sessions, setSessions] = useState<Record<string, SessionSummary>>({});
  const [compacting, setCompacting] = useState(false);
  const [showCompletedSteps, setShowCompletedSteps] = useState(false);
  const [probing, setProbing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [enhancing, setEnhancing] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [setupPromptMachineId, setSetupPromptMachineId] = useState<string>("");

  // Settings form state
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [llmCtx, setLlmCtx] = useState(1048576);
  const [llmMaxSteps, setLlmMaxSteps] = useState(100);
  const [llmTemp, setLlmTemp] = useState(0.2);
  const [llmVisionDefault, setLlmVisionDefault] = useState(false);
  const [llmSystemPrompt, setLlmSystemPrompt] = useState("");
  const [defaultSystemPrompt, setDefaultSystemPrompt] = useState("");
  const [isCustomPrompt, setIsCustomPrompt] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [settingsMsg, setSettingsMsg] = useState<string | null>(null);
  const [policyMachineId, setPolicyMachineId] = useState<string>("");
  const [iframeKey, setIframeKey] = useState(0);
  const [viewerViewOnly, setViewerViewOnly] = useState(false);
  const [blurStream, setBlurStream] = useState(false);
  const [privacyMode, setPrivacyMode] = useState<boolean>(() => {
    try {
      return localStorage.getItem("cua-fleet.privacyMode") === "1";
    } catch {
      return false;
    }
  });
  const [sidebarHidden, setSidebarHidden] = useState<boolean>(() => {
    try {
      return localStorage.getItem("cua-fleet.sidebarHidden") === "1";
    } catch {
      return false;
    }
  });
  const [consoleHidden, setConsoleHidden] = useState<boolean>(() => {
    try {
      return localStorage.getItem("cua-fleet.consoleHidden") === "1";
    } catch {
      return false;
    }
  });

  const togglePrivacy = () => {
    setPrivacyMode((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("cua-fleet.privacyMode", next ? "1" : "0");
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  const toggleSidebar = () => {
    setSidebarHidden((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("cua-fleet.sidebarHidden", next ? "1" : "0");
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  const toggleConsole = () => {
    setConsoleHidden((prev) => {
      const next = !prev;
      try {
        localStorage.setItem("cua-fleet.consoleHidden", next ? "1" : "0");
      } catch {
        // ignore storage errors
      }
      return next;
    });
  };

  // Scoped window capture for Tier 2 sensitive machines
  const [windowsList, setWindowsList] = useState<WindowItem[]>([]);
  const [selectedWindowKey, setSelectedWindowKey] = useState("");
  const [loadingWindows, setLoadingWindows] = useState(false);
  const [capturingFrame, setCapturingFrame] = useState(false);
  const [windowStatusMsg, setWindowStatusMsg] = useState<string | null>(null);

  const stepsEndRef = useRef<HTMLDivElement | null>(null);

  const refreshAll = useCallback(async () => {
    const [hRes, mRes, tRes, aRes, qRes, audRes, sRes, sessRes] = await Promise.all([
      fetch("/api/v1/health"),
      fetch("/api/v1/machines"),
      fetch("/api/v1/tasks?limit=40"),
      fetch("/api/v1/approvals?pending_only=true"),
      fetch("/api/v1/questions?pending_only=true"),
      fetch("/api/v1/audit?limit=100"),
      fetch("/api/v1/settings"),
      fetch("/api/v1/sessions"),
    ]);
    if (hRes.ok) {
      const h: HealthSummary = await hRes.json();
      setHealth(h);
      setVisionOverride(h.llm.vision);
    }
    if (mRes.ok) {
      const ms: MachineInfo[] = await mRes.json();
      setMachines(ms);
      setSelectedId((prev) => prev || ms[0]?.id || "");
      setPolicyMachineId((prev) => prev || ms[0]?.id || "");
      setSetupPromptMachineId((prev) => prev || ms.find((x) => !x.health?.online)?.id || ms[0]?.id || "");
    }
    if (tRes.ok) {
      const ts: TaskRecord[] = await tRes.json();
      setTasks(ts);
      setActiveTaskId((prev) => prev || ts[0]?.id || null);
    }
    if (aRes.ok) setApprovals(await aRes.json());
    if (qRes.ok) setQuestions(await qRes.json());
    if (audRes.ok) setAudit(await audRes.json());
    if (sRes.ok) {
      const s = await sRes.json();
      if (s.llm) {
        setLlmBaseUrl(s.llm.base_url || "");
        setLlmModel(s.llm.model || "");
        setLlmCtx(Number(s.llm.context_window || 1048576));
        setLlmMaxSteps(Number(s.llm.max_steps || 100));
        setLlmTemp(Number(s.llm.temperature ?? 0.2));
        setLlmVisionDefault(Boolean(s.llm.vision));
        if (typeof s.llm.system_prompt === "string") setLlmSystemPrompt(s.llm.system_prompt);
        if (typeof s.llm.default_system_prompt === "string")
          setDefaultSystemPrompt(s.llm.default_system_prompt);
        setIsCustomPrompt(Boolean(s.llm.is_custom_system_prompt));
      }
    }
    if (sessRes.ok) {
      const list: SessionSummary[] = await sessRes.json();
      const map: Record<string, SessionSummary> = {};
      for (const item of list) map[item.session_key] = item;
      setSessions(map);
    }
  }, []);

  useEffect(() => {
    refreshAll().catch(() => {});
  }, [refreshAll]);

  // Live WebSocket stream
  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/events`);
      ws.onopen = () => setWsConnected(true);
      ws.onclose = () => {
        setWsConnected(false);
        if (!closed) {
          retryTimer = window.setTimeout(connect, 2000);
        }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          const { type, payload } = msg;
          if (type === "snapshot") {
            if (Array.isArray(payload.pending_approvals)) setApprovals(payload.pending_approvals);
            if (Array.isArray(payload.pending_questions)) setQuestions(payload.pending_questions);
            if (Array.isArray(payload.tasks)) setTasks(payload.tasks);
          } else if (type === "machine_health") {
            setMachines((prev) =>
              prev.map((m) => (m.id === payload.machine_id ? { ...m, health: payload } : m))
            );
          } else if (type === "machine_lease") {
            setMachines((prev) =>
              prev.map((m) =>
                m.id === payload.machine_id ? { ...m, active_owner: payload.owner } : m
              )
            );
          } else if (type === "frame_update") {
            const snap: FrameSnapshot = payload;
            setMachines((prev) =>
              prev.map((m) => (m.id === snap.machine_id ? { ...m, latest_frame: snap } : m))
            );
          } else if (type === "task_created") {
            const rec: TaskRecord = payload;
            setTasks((prev) => [rec, ...prev.filter((t) => t.id !== rec.id)]);
            setActiveTaskId(rec.id);
          } else if (type === "task_updated") {
            const rec: TaskRecord = payload;
            setTasks((prev) => {
              const exists = prev.some((t) => t.id === rec.id);
              return exists ? prev.map((t) => (t.id === rec.id ? rec : t)) : [rec, ...prev];
            });
          } else if (type === "task_step") {
            const { task_id, step } = payload as { task_id: string; step: TaskStep };
            setTasks((prev) =>
              prev.map((t) => (t.id === task_id ? { ...t, steps: [...t.steps, step] } : t))
            );
          } else if (type === "approval_required") {
            const req: ApprovalRequest = payload;
            setApprovals((prev) => [req, ...prev.filter((a) => a.id !== req.id)]);
          } else if (type === "approval_resolved") {
            const req: ApprovalRequest = payload;
            setApprovals((prev) => prev.filter((a) => a.id !== req.id));
          } else if (type === "question_asked") {
            const q: UserQuestion = payload;
            setQuestions((prev) => [q, ...prev.filter((x) => x.id !== q.id)]);
            setQuestionReply("");
          } else if (type === "question_resolved") {
            const q: UserQuestion = payload;
            setQuestions((prev) => prev.filter((x) => x.id !== q.id));
          } else if (type === "tasks_cleared") {
            setTasks((prev) =>
              prev.filter(
                (t) =>
                  t.status === "running" ||
                  t.status === "queued" ||
                  t.status === "waiting_approval"
              )
            );
            setActiveTaskId(null);
          } else if (type === "audit_cleared") {
            setAudit([]);
          } else if (type === "session_updated") {
            const s: SessionSummary = payload;
            setSessions((prev) => ({ ...prev, [s.session_key]: s }));
          } else if (type === "settings_updated") {
            refreshAll().catch(() => {});
          }
        } catch {
          // ignore malformed frames
        }
      };
    };

    connect();
    return () => {
      closed = true;
      if (retryTimer) window.clearTimeout(retryTimer);
      ws?.close();
    };
  }, []);

  const selectedMachine = useMemo(
    () => machines.find((m) => m.id === selectedId) || null,
    [machines, selectedId]
  );

  const { aliasById, aliasLookup, sensitiveTerms } = useMemo(() => {
    const byId = new Map<string, string>();
    const lookup = new Map<string, string>();
    const terms: string[] = [];
    machines.forEach((m, idx) => {
      const alias = `Node ${idx + 1}`;
      byId.set(m.id, alias);
      for (const t of [m.id, m.name, m.host]) {
        if (t && t !== "localhost") {
          lookup.set(t.toLowerCase(), alias);
          terms.push(t);
        }
      }
    });
    // Sort longest first so longer hostnames match before shared prefixes
    terms.sort((a, b) => b.length - a.length);
    return { aliasById: byId, aliasLookup: lookup, sensitiveTerms: terms };
  }, [machines]);

  const maskText = useCallback(
    (value: string | null | undefined): string =>
      redactPII(value || "", privacyMode, aliasLookup, sensitiveTerms),
    [privacyMode, aliasLookup, sensitiveTerms]
  );

  const displayMachineName = useCallback(
    (m: MachineInfo): string =>
      privacyMode ? `${aliasById.get(m.id) || "Node"} (${osLabel(m.os)})` : m.name,
    [privacyMode, aliasById]
  );

  const displayMachineId = useCallback(
    (id: string | null | undefined): string => {
      if (!id) return "";
      if (!privacyMode) return id;
      return (aliasById.get(id) || "node").toLowerCase().replace(/\s+/g, "-");
    },
    [privacyMode, aliasById]
  );

  const displayHost = useCallback(
    (host: string): string => (privacyMode ? "•••.•••.•••.•••" : host),
    [privacyMode]
  );

  const displayCaller = useCallback(
    (caller: string): string => {
      if (!privacyMode) return caller;
      if (caller === "webui") return "webui";
      if (caller.startsWith("mcp:")) return "mcp:agent";
      return "caller";
    },
    [privacyMode]
  );

  const activeTask = useMemo(
    () => tasks.find((t) => t.id === activeTaskId) || tasks[0] || null,
    [tasks, activeTaskId]
  );

  useEffect(() => {
    stepsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [activeTask?.steps.length]);

  useEffect(() => {
    setWindowsList([]);
    setSelectedWindowKey("");
  }, [selectedId]);

  useEffect(() => {
    setShowCompletedSteps(false);
  }, [activeTaskId]);

  const handleProbeAll = async () => {
    setProbing(true);
    try {
      await fetch("/api/v1/machines/probe", { method: "POST" });
      await refreshAll();
    } finally {
      setProbing(false);
    }
  };

  const handleEnhancePrompt = async () => {
    const trimmed = goal.trim();
    if (!trimmed) return;
    setEnhancing(true);
    try {
      const target_machine =
        targetChoice === "__auto__"
          ? null
          : targetChoice === "__selected__"
          ? selectedId || null
          : targetChoice;
      const res = await fetch("/api/v1/prompt/enhance", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ goal: trimmed, target_machine }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data.enhanced) {
          setGoal(data.enhanced);
        }
      }
    } finally {
      setEnhancing(false);
    }
  };

  const activeSessionKey =
    targetChoice === "__auto__"
      ? "__auto__"
      : targetChoice === "__selected__"
      ? selectedId || "__auto__"
      : targetChoice;

  const activeSession: SessionSummary = sessions[activeSessionKey] || {
    session_key: activeSessionKey,
    turns: 0,
    messages_count: 0,
    prompt_tokens: 0,
    completion_tokens: 0,
    context_window: health?.llm.context_window || 1048576,
    usage_pct: 0,
    compactions: 0,
  };

  const handleRunTask = async () => {
    const trimmed = goal.trim();
    if (!trimmed) return;
    setSubmitting(true);
    try {
      const target_machine =
        targetChoice === "__auto__"
          ? null
          : targetChoice === "__selected__"
          ? selectedId || null
          : targetChoice;
      const res = await fetch("/api/v1/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          goal: trimmed,
          target_machine,
          vision: Boolean(health?.llm.vision && visionOverride),
          auto_approve: autoApprove,
          continue_session: keepContext,
          wait: false,
        }),
      });
      if (res.ok) {
        const rec: TaskRecord = await res.json();
        setActiveTaskId(rec.id);
        setGoal("");
        setRightTab("drive");
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleCompactSession = async () => {
    setCompacting(true);
    try {
      const res = await fetch(`/api/v1/sessions/${encodeURIComponent(activeSessionKey)}/compact`, {
        method: "POST",
      });
      if (res.ok) {
        const s: SessionSummary = await res.json();
        setSessions((prev) => ({ ...prev, [s.session_key]: s }));
      }
    } finally {
      setCompacting(false);
    }
  };

  const handleResetSession = async () => {
    const res = await fetch(`/api/v1/sessions/${encodeURIComponent(activeSessionKey)}`, {
      method: "DELETE",
    });
    if (res.ok) {
      const s: SessionSummary = await res.json();
      setSessions((prev) => ({ ...prev, [s.session_key]: s }));
    }
  };

  const handleCancelTask = async (taskId: string) => {
    await fetch(`/api/v1/tasks/${taskId}/cancel`, { method: "POST" });
  };

  const handleEmergencyStop = async () => {
    await fetch("/api/v1/emergency-stop", { method: "POST" });
    await refreshAll();
  };

  const handleApproval = async (
    id: string,
    decision: "approve" | "approve_session" | "deny"
  ) => {
    await fetch(`/api/v1/approvals/${id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, resolved_by: "webui-operator" }),
    });
  };

  const handleAnswerQuestion = async (
    id: string,
    answer: string | null,
    cancel = false
  ) => {
    setSubmittingAnswer(true);
    try {
      await fetch(`/api/v1/questions/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ answer, cancel }),
      });
      setQuestionReply("");
    } finally {
      setSubmittingAnswer(false);
    }
  };

  const handleLoadWindows = async () => {
    if (!selectedMachine) return;
    setLoadingWindows(true);
    setWindowStatusMsg(null);
    try {
      const res = await fetch(`/api/v1/machines/${selectedMachine.id}/windows`);
      if (!res.ok) {
        setWindowStatusMsg(`Failed to list windows (HTTP ${res.status})`);
        return;
      }
      const outcome = await res.json();
      const parsed: WindowItem[] = Array.isArray(outcome.windows) ? outcome.windows : [];
      setWindowsList(parsed);
      if (parsed[0]) {
        setSelectedWindowKey(`${parsed[0].pid}::${parsed[0].window_id}`);
        setWindowStatusMsg(`Found ${parsed.length} window(s)`);
      } else {
        setWindowStatusMsg(outcome.error || "No windows returned");
      }
    } catch (err) {
      setWindowStatusMsg(`Error: ${String(err)}`);
    } finally {
      setLoadingWindows(false);
    }
  };

  const handleCaptureWindow = async () => {
    if (!selectedMachine || !selectedWindowKey) return;
    const [pidStr, window_id] = selectedWindowKey.split("::");
    setCapturingFrame(true);
    setWindowStatusMsg(null);
    try {
      const res = await fetch(`/api/v1/machines/${selectedMachine.id}/capture-window`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pid: Number(pidStr), window_id }),
      });
      if (!res.ok) {
        setWindowStatusMsg(`Capture failed (HTTP ${res.status})`);
        return;
      }
      const outcome = await res.json();
      if (!outcome.ok) {
        setWindowStatusMsg(outcome.error || "Capture failed");
      } else if (!outcome.screenshot_b64) {
        setWindowStatusMsg("Window read succeeded, but no image was returned (window may be off-screen)");
      }
    } finally {
      setCapturingFrame(false);
    }
  };

  const loadAudit = async () => {
    const res = await fetch("/api/v1/audit?limit=150");
    if (res.ok) setAudit(await res.json());
  };

  const handleClearTasks = async () => {
    await fetch("/api/v1/tasks", { method: "DELETE" });
    await refreshAll();
  };

  const handleClearAudit = async () => {
    await fetch("/api/v1/audit", { method: "DELETE" });
    setAudit([]);
  };

  const handleSaveLLMSettings = async (resetPrompt = false) => {
    setSavingSettings(true);
    setSettingsMsg(null);
    try {
      const res = await fetch("/api/v1/settings/llm", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: llmBaseUrl.trim(),
          model: llmModel.trim(),
          context_window: Number(llmCtx),
          max_steps: Number(llmMaxSteps),
          temperature: Number(llmTemp),
          vision: llmVisionDefault,
          system_prompt: resetPrompt ? undefined : llmSystemPrompt,
          reset_system_prompt: resetPrompt,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        setSettingsMsg(
          resetPrompt
            ? "Reset System Prompt to built-in default."
            : data.persisted
            ? "LLM & System Prompt settings saved to fleet.yaml and applied live."
            : "LLM settings applied in memory."
        );
        await refreshAll();
      } else {
        setSettingsMsg(`Failed to save (HTTP ${res.status})`);
      }
    } finally {
      setSavingSettings(false);
    }
  };

  const handleToggleMachinePolicy = async (
    machine: MachineInfo,
    field: keyof MachineInfo["policy"],
    value: boolean
  ) => {
    const res = await fetch(`/api/v1/settings/machines/${machine.id}/policy`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [field]: value }),
    });
    if (res.ok) {
      setSettingsMsg(`Updated ${displayMachineName(machine)} policy.`);
      await refreshAll();
    }
  };

  const handleCopyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(key);
      window.setTimeout(() => setCopiedId((prev) => (prev === key ? null : prev)), 1800);
    } catch {
      // clipboard unavailable
    }
  };

  const publicUrl = privacyMode
    ? "https://[redacted-host]:8490"
    : health?.public_url || window.location.origin;

  return (
    <div className="shell">
      {/* Top Bar */}
      <header className="topbar">
        <div className="topbar-left">
          <button
            className={`btn btn-sm ${sidebarHidden ? "btn-toggle-off" : ""}`}
            onClick={toggleSidebar}
            title={sidebarHidden ? "Show Fleet sidebar" : "Hide Fleet sidebar"}
          >
            {sidebarHidden ? "» Fleet" : "« Fleet"}
          </button>
          <div className="brand">
            <img src="/favicon.svg" alt="" className="brand-icon" width={20} height={20} />
            <span>SkyFall</span>
          </div>
          {health && (
            <div className="llm-pill" title={privacyMode ? "[redacted-endpoint]" : health.llm.base_url}>
              <span className="dot dot-cyan" />
              <span>{health.llm.model}</span>
              <span className="muted">· {formatContext(health.llm.context_window)} ctx</span>
              <span className="muted">· {health.llm.vision ? "vision" : "a11y text-only"}</span>
            </div>
          )}
          <div className={`ws-pill ${wsConnected ? "ws-on" : "ws-off"}`}>
            <span className={`dot ${wsConnected ? "dot-green" : "dot-red"}`} />
            {wsConnected ? "Live" : "Reconnecting"}
          </div>
        </div>
        <div className="topbar-right">
          {questions.length > 0 && (
            <span className="question-pill">
              {questions.length} Question Waiting
            </span>
          )}
          {approvals.length > 0 && (
            <span className="pending-pill">{approvals.length} Approval Pending</span>
          )}
          <button
            className={`btn btn-sm ${privacyMode ? "btn-privacy-on" : ""}`}
            onClick={togglePrivacy}
            title="Hide hostnames, IPs, emails, paths, and PII across the UI"
          >
            {privacyMode ? "Privacy: ON" : "Privacy: OFF"}
          </button>
          <button
            className={`btn btn-sm ${consoleHidden ? "btn-toggle-off" : ""}`}
            onClick={toggleConsole}
            title={consoleHidden ? "Show Console panel" : "Hide Console panel"}
          >
            {consoleHidden ? "« Console" : "Console »"}
          </button>
          <button className="btn btn-danger" onClick={handleEmergencyStop}>
            Emergency Stop
          </button>
        </div>
      </header>

      {/* Main 3-Column Workspace */}
      <div
        className="workspace"
        style={{
          gridTemplateColumns: `${sidebarHidden ? "0px" : "260px"} minmax(0, 1fr) ${
            consoleHidden ? "0px" : "440px"
          }`,
        }}
      >
        {/* Left Sidebar: Fleet Machines */}
        {!sidebarHidden ? (
          <aside className="sidebar">
            <div className="panel-header">
              <span>Fleet ({machines.length})</span>
              <div className="panel-header-actions">
                <button className="btn btn-sm" onClick={handleProbeAll} disabled={probing}>
                  {probing ? "Probing…" : "Probe All"}
                </button>
                <button
                  className="btn btn-sm"
                  onClick={toggleSidebar}
                  title="Hide Fleet sidebar"
                >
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
                  onClick={() => setSelectedId(m.id)}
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
        ) : (
          <div className="collapsed-col" />
        )}

        {/* Center Pane: Live Viewer */}
        <main className="viewer-pane">
          {selectedMachine ? (
            <>
              <div className="viewer-header">
                <div>
                  <div className="viewer-title-row">
                    <h2>{displayMachineName(selectedMachine)}</h2>
                    <span className={`badge ${tierBadge(selectedMachine.tier).cls}`}>
                      {tierBadge(selectedMachine.tier).label}
                    </span>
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
                      onChange={(e) => setBlurStream(e.target.checked)}
                    />
                    Blur
                  </label>
                  {selectedMachine.transport === "spacesd" && (
                    <>
                      <label className="checkbox">
                        <input
                          type="checkbox"
                          checked={viewerViewOnly}
                          onChange={(e) => {
                            setViewerViewOnly(e.target.checked);
                            setIframeKey((k) => k + 1);
                          }}
                        />
                        View-only
                      </label>
                      <button className="btn btn-sm" onClick={() => setIframeKey((k) => k + 1)}>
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
                    <strong>Tier 2 Sensitive Machine (Host-Enforced Bounded Mode)</strong> — Remote
                    shell, arbitrary file I/O, and full-desktop streaming are disabled. Only
                    authorized window frames from allowlisted apps appear below.
                  </div>
                  <div className="scoped-controls">
                    <button
                      className="btn btn-sm"
                      onClick={handleLoadWindows}
                      disabled={loadingWindows}
                    >
                      {loadingWindows ? "Listing…" : "List Allowed Windows"}
                    </button>
                    {windowsList.length > 0 && (
                      <>
                        <select
                          className="select"
                          value={selectedWindowKey}
                          onChange={(e) => setSelectedWindowKey(e.target.value)}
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
                          onClick={handleCaptureWindow}
                          disabled={capturingFrame}
                        >
                          {capturingFrame ? "Capturing…" : "Capture Window Frame"}
                        </button>
                      </>
                    )}
                    {windowStatusMsg && <span className="muted" style={{ fontSize: 11 }}>{windowStatusMsg}</span>}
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
                    <pre className="code-block setup-prompt-pre">
                      {maskText(buildMachineSetupPrompt(selectedMachine))}
                    </pre>
                    <div className="offline-setup-actions">
                      <button
                        className="btn btn-sm btn-primary"
                        onClick={() =>
                          handleCopyText(
                            `setup-${selectedMachine.id}`,
                            buildMachineSetupPrompt(selectedMachine)
                          )
                        }
                      >
                        {copiedId === `setup-${selectedMachine.id}`
                          ? "Copied!"
                          : "Copy Agent Setup Prompt"}
                      </button>
                      <button className="btn btn-sm" onClick={handleProbeAll} disabled={probing}>
                        {probing ? "Probing…" : "Probe Now"}
                      </button>
                    </div>
                    {selectedMachine.health?.error && (
                      <pre className="err-box">{maskText(selectedMachine.health.error)}</pre>
                    )}
                  </div>
                </div>
              )}
            </>
          ) : (
            <div className="empty-stage">Select a machine from the fleet sidebar.</div>
          )}
        </main>

        {/* Right Pane: Approvals + Agent Console / Tasks / Audit / Agent Setup */}
        {!consoleHidden ? (
          <section className="console-pane">
          {approvals.length > 0 && (
            <div className="approval-drawer">
              <div className="approval-title">
                Human Approval Required ({approvals.length})
              </div>
              {approvals.map((apr) => (
                <div key={apr.id} className={`approval-card risk-${apr.risk_level}`}>
                  <div className="approval-meta">
                    <span className={`risk-tag risk-${apr.risk_level}`}>
                      {apr.risk_level.toUpperCase()}
                    </span>
                    <code>{displayMachineId(apr.machine_id)}</code>
                    <span>·</span>
                    <code>{apr.tool}</code>
                    <span className="muted">from {displayCaller(apr.caller)}</span>
                  </div>
                  <div className="approval-reason">{maskText(apr.reason)}</div>
                  <pre className="approval-args">
                    {maskText(JSON.stringify(apr.arguments, null, 2))}
                  </pre>
                  <div className="approval-btns">
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() => handleApproval(apr.id, "approve")}
                    >
                      Approve Once
                    </button>
                    {apr.risk_level !== "high" && (
                      <button
                        className="btn btn-sm"
                        onClick={() => handleApproval(apr.id, "approve_session")}
                      >
                        Approve Session
                      </button>
                    )}
                    <button
                      className="btn btn-sm btn-danger"
                      onClick={() => handleApproval(apr.id, "deny")}
                    >
                      Deny
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="tabs">
            {(
              [
                ["drive", "Drive"],
                ["tasks", `Tasks (${tasks.length})`],
                ["audit", "Audit"],
                ["settings", "Settings"],
                ["agents", "Setup"],
              ] as [RightTab, string][]
            ).map(([key, label]) => (
              <button
                key={key}
                className={`tab ${rightTab === key ? "active" : ""}`}
                onClick={() => {
                  setRightTab(key);
                  if (key === "audit") loadAudit();
                }}
              >
                {label}
              </button>
            ))}
          </div>

          {rightTab === "drive" && (
            <div className="tab-body drive-body">
              <div className="context-bar">
                <div className="context-meter-wrap">
                  <div className="context-label">
                    <span>
                      Ctx: <strong>{formatContext(activeSession.prompt_tokens)}</strong> /{" "}
                      {formatContext(activeSession.context_window)} ({activeSession.usage_pct}%)
                    </span>
                    <span className="muted">
                      · {activeSession.turns} turn{activeSession.turns === 1 ? "" : "s"}
                      {activeSession.compactions > 0
                        ? ` · ${activeSession.compactions} compacted`
                        : ""}
                    </span>
                  </div>
                  <div className="context-track">
                    <div
                      className="context-fill"
                      style={{ width: `${Math.min(100, Math.max(activeSession.prompt_tokens > 0 ? 2 : 0, activeSession.usage_pct))}%` }}
                    />
                  </div>
                </div>
                <div className="context-actions">
                  <label className="checkbox" title="Keep conversation memory across follow-up prompts on this machine">
                    <input
                      type="checkbox"
                      checked={keepContext}
                      onChange={(e) => setKeepContext(e.target.checked)}
                    />
                    Memory
                  </label>
                  <button
                    className="btn btn-sm"
                    onClick={handleCompactSession}
                    disabled={compacting || activeSession.messages_count <= 6}
                    title="Summarize older turns into a compact handoff memory"
                  >
                    {compacting ? "…" : "Compact"}
                  </button>
                  <button
                    className="btn btn-sm"
                    onClick={handleResetSession}
                    disabled={activeSession.turns === 0 && activeSession.messages_count === 0}
                    title="Clear conversation memory for this machine"
                  >
                    New Chat
                  </button>
                </div>
              </div>

              <div className="composer">
                <div className="composer-row">
                  <select
                    className="select composer-target"
                    value={targetChoice}
                    onChange={(e) => setTargetChoice(e.target.value)}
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
                        onChange={(e) => setAutoApprove(e.target.checked)}
                      />
                      Auto-approve
                    </label>
                    <label
                      className="checkbox"
                      title={
                        health?.llm.vision
                          ? "Send screenshots to the vision-language model"
                          : "Disabled: active model is configured as text-only (enable Vision in Settings for VLMs)"
                      }
                      style={{ opacity: health?.llm.vision ? 1 : 0.55 }}
                    >
                      <input
                        type="checkbox"
                        checked={Boolean(health?.llm.vision && visionOverride)}
                        disabled={!health?.llm.vision}
                        onChange={(e) => setVisionOverride(e.target.checked)}
                      />
                      {health?.llm.vision ? "Vision" : "Vision (VLM only)"}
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
                      handleRunTask();
                    }
                  }}
                />
                <div className="composer-footer">
                  <span className="muted">⌘+Enter to run</span>
                  <div className="panel-header-actions">
                    <button
                      className="btn btn-sm"
                      onClick={handleEnhancePrompt}
                      disabled={enhancing || submitting || !goal.trim()}
                      title="Ask the LLM to expand a vague or short prompt into clear step-by-step instructions"
                    >
                      {enhancing ? "Thinking…" : "Enhance"}
                    </button>
                    <button
                      className="btn btn-primary"
                      onClick={handleRunTask}
                      disabled={submitting || enhancing || !goal.trim()}
                    >
                      {submitting ? "Starting…" : "Run Task"}
                    </button>
                  </div>
                </div>
              </div>

              <div className="trace-panel">
                {activeTask ? (
                  <>
                    <div className="trace-header">
                      <div>
                        <span className={`status-pill status-${activeTask.status}`}>
                          {activeTask.status}
                        </span>
                        <span className="caller-pill">{displayCaller(activeTask.caller)}</span>
                        {activeTask.target_machine && (
                          <code className="muted">
                            @{displayMachineId(activeTask.target_machine)}
                          </code>
                        )}
                      </div>
                      <div className="panel-header-actions">
                        {activeTask.final_answer && activeTask.steps.length > 0 && (
                          <button
                            className="btn btn-sm"
                            onClick={() => setShowCompletedSteps((v) => !v)}
                          >
                            {showCompletedSteps
                              ? "Hide steps"
                              : `Show steps (${activeTask.steps.length})`}
                          </button>
                        )}
                        {activeTask.status !== "running" &&
                          activeTask.status !== "queued" &&
                          activeTask.status !== "waiting_approval" && (
                            <button className="btn btn-sm" onClick={handleClearTasks}>
                              Clear
                            </button>
                          )}
                        {(activeTask.status === "running" ||
                          activeTask.status === "queued" ||
                          activeTask.status === "waiting_approval") && (
                          <button
                            className="btn btn-sm btn-danger"
                            onClick={() => handleCancelTask(activeTask.id)}
                          >
                            Cancel
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="trace-goal">{maskText(activeTask.goal)}</div>
                    <div className="steps-list">
                      {(!activeTask.final_answer || showCompletedSteps) &&
                        activeTask.steps.map((s, idx) => (
                          <div key={idx} className={`step-card step-${s.kind}`}>
                            <div className="step-head">
                              <span className="step-num">#{s.step}</span>
                              <span className="step-kind">{s.kind}</span>
                              {s.machine_id && <code>{displayMachineId(s.machine_id)}</code>}
                              {s.tool && <strong>{s.tool}</strong>}
                              {s.effect && (
                                <span className={`effect-pill effect-${s.effect}`}>
                                  {s.effect}
                                </span>
                              )}
                            </div>
                            <pre className="step-content">{maskText(s.content)}</pre>
                          </div>
                        ))}
                      {activeTask.final_answer && (
                        <div className="final-box">
                          <strong>Final Answer</strong>
                          <p>{maskText(activeTask.final_answer)}</p>
                        </div>
                      )}
                      {activeTask.error && (
                        <div className="err-box">
                          <strong>Error:</strong> {maskText(activeTask.error)}
                        </div>
                      )}
                      <div ref={stepsEndRef} />
                    </div>
                  </>
                ) : (
                  <div className="empty-stage">
                    No active task yet. Enter a goal above or trigger one from an on-device agent.
                  </div>
                )}
              </div>
            </div>
          )}

          {rightTab === "tasks" && (
            <div className="tab-body scroll-list">
              <div className="audit-toolbar">
                <button
                  className="btn btn-sm"
                  onClick={handleClearTasks}
                  disabled={tasks.length === 0}
                >
                  Clear Finished Tasks
                </button>
              </div>
              {tasks.length === 0 ? (
                <div className="empty-stage">No tasks recorded yet.</div>
              ) : (
                tasks.map((t) => (
                  <button
                    key={t.id}
                    className={`task-row ${t.id === activeTask?.id ? "selected" : ""}`}
                    onClick={() => {
                      setActiveTaskId(t.id);
                      setRightTab("drive");
                    }}
                  >
                    <div className="task-row-top">
                      <span className={`status-pill status-${t.status}`}>{t.status}</span>
                      <span className="caller-pill">{displayCaller(t.caller)}</span>
                      <span className="muted">{t.steps.length} steps</span>
                    </div>
                    <div className="task-row-goal">{maskText(t.goal)}</div>
                  </button>
                ))
              )}
            </div>
          )}

          {rightTab === "audit" && (
            <div className="tab-body scroll-list">
              <div className="audit-toolbar">
                <button className="btn btn-sm" onClick={loadAudit}>
                  Refresh
                </button>
                <button
                  className="btn btn-sm btn-danger"
                  onClick={handleClearAudit}
                  disabled={audit.length === 0}
                >
                  Clear Audit Log
                </button>
              </div>
              {audit.length === 0 ? (
                <div className="empty-stage">Audit log is empty.</div>
              ) : (
                audit.map((a, i) => (
                  <div key={i} className="audit-row">
                    <div className="audit-top">
                      <span className="muted">
                        {new Date(a.timestamp).toLocaleTimeString()}
                      </span>
                      <span className="caller-pill">{displayCaller(a.caller)}</span>
                      {a.machine_id && <code>{displayMachineId(a.machine_id)}</code>}
                      {a.tool && <strong>{a.tool}</strong>}
                      {a.decision && <span className="policy-pill">{a.decision}</span>}
                      {a.duration_ms != null && (
                        <span className="muted">{a.duration_ms}ms</span>
                      )}
                    </div>
                    <div className="audit-summary">{maskText(a.summary)}</div>
                  </div>
                ))
              )}
            </div>
          )}

          {rightTab === "settings" && (
            <div className="tab-body scroll-list settings-body">
              <h3>LLM Inference</h3>
              <div className="preset-row">
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    setLlmBaseUrl("http://dgx-spark:8000/v1");
                    setLlmModel("glm-5.3");
                    setLlmCtx(1048576);
                    setLlmVisionDefault(false);
                  }}
                >
                  Preset: Local Server
                </button>
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    setLlmBaseUrl("http://127.0.0.1:4000/v1");
                    setLlmModel("glm-5.3");
                    setLlmCtx(1048576);
                    setLlmVisionDefault(false);
                  }}
                >
                  Preset: Local LiteLLM
                </button>
              </div>

              <label className="field-label">
                Base URL
                <input
                  className="input"
                  value={privacyMode ? "[redacted-url]" : llmBaseUrl}
                  readOnly={privacyMode}
                  onChange={(e) => setLlmBaseUrl(e.target.value)}
                />
              </label>
              <label className="field-label">
                Model ID
                <input
                  className="input"
                  value={llmModel}
                  onChange={(e) => setLlmModel(e.target.value)}
                />
              </label>
              <div className="field-grid">
                <label className="field-label">
                  Context Window
                  <input
                    className="input"
                    type="number"
                    value={llmCtx}
                    onChange={(e) => setLlmCtx(Number(e.target.value))}
                  />
                </label>
                <label className="field-label">
                  Max Steps
                  <input
                    className="input"
                    type="number"
                    value={llmMaxSteps}
                    onChange={(e) => setLlmMaxSteps(Number(e.target.value))}
                  />
                </label>
                <label className="field-label">
                  Temp
                  <input
                    className="input"
                    type="number"
                    step="0.1"
                    value={llmTemp}
                    onChange={(e) => setLlmTemp(Number(e.target.value))}
                  />
                </label>
              </div>
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={llmVisionDefault}
                  onChange={(e) => setLlmVisionDefault(e.target.checked)}
                />
                Default Vision Enabled (requires VLM endpoint)
              </label>

              <label className="field-label">
                <span>
                  Agent System Prompt{" "}
                  <span className="muted">
                    ({isCustomPrompt ? "custom" : "default"})
                  </span>
                </span>
                <textarea
                  className="textarea sys-prompt-textarea"
                  rows={8}
                  value={llmSystemPrompt}
                  onChange={(e) => setLlmSystemPrompt(e.target.value)}
                />
              </label>

              <div className="preset-row">
                <button
                  className="btn btn-sm btn-primary"
                  onClick={() => handleSaveLLMSettings(false)}
                  disabled={savingSettings || privacyMode}
                >
                  {savingSettings ? "Saving…" : "Save LLM & Prompt"}
                </button>
                <button
                  className="btn btn-sm"
                  onClick={() => {
                    if (defaultSystemPrompt) setLlmSystemPrompt(defaultSystemPrompt);
                    handleSaveLLMSettings(true);
                  }}
                  disabled={savingSettings || privacyMode}
                >
                  Reset Default Prompt
                </button>
              </div>

              <hr className="divider" />
              <h3>Per-Machine Policy</h3>
              <select
                className="select"
                value={policyMachineId}
                onChange={(e) => setPolicyMachineId(e.target.value)}
              >
                {machines.map((m) => (
                  <option key={m.id} value={m.id}>
                    {displayMachineName(m)} (Tier {m.tier})
                  </option>
                ))}
              </select>
              {(() => {
                const pm = machines.find((m) => m.id === policyMachineId);
                if (!pm) return null;
                const t2 = pm.tier === 2;
                return (
                  <div className="policy-checks">
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.allow_shell}
                        disabled={t2}
                        onChange={(e) =>
                          handleToggleMachinePolicy(pm, "allow_shell", e.target.checked)
                        }
                      />
                      Allow Shell {t2 && "(locked OFF for Tier 2)"}
                    </label>
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.allow_files}
                        disabled={t2}
                        onChange={(e) =>
                          handleToggleMachinePolicy(pm, "allow_files", e.target.checked)
                        }
                      />
                      Allow Files {t2 && "(locked OFF for Tier 2)"}
                    </label>
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.allow_foreground}
                        onChange={(e) =>
                          handleToggleMachinePolicy(pm, "allow_foreground", e.target.checked)
                        }
                      />
                      Allow Foreground Input
                    </label>
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.require_approval_for_shell}
                        disabled={t2}
                        onChange={(e) =>
                          handleToggleMachinePolicy(
                            pm,
                            "require_approval_for_shell",
                            e.target.checked
                          )
                        }
                      />
                      Require Approval for Shell
                    </label>
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.require_approval_for_foreground}
                        onChange={(e) =>
                          handleToggleMachinePolicy(
                            pm,
                            "require_approval_for_foreground",
                            e.target.checked
                          )
                        }
                      />
                      Require Approval for Foreground
                    </label>
                    <label className="checkbox">
                      <input
                        type="checkbox"
                        checked={pm.policy.require_approval_for_actions}
                        onChange={(e) =>
                          handleToggleMachinePolicy(
                            pm,
                            "require_approval_for_actions",
                            e.target.checked
                          )
                        }
                      />
                      Require Approval for GUI Actions
                    </label>
                  </div>
                );
              })()}
              {settingsMsg && <div className="settings-saved">{settingsMsg}</div>}
            </div>
          )}

          {rightTab === "agents" && (
            <div className="tab-body scroll-list agents-doc">
              <h3>Enroll Other Machines (Agent Setup Prompts)</h3>
              <p className="muted">
                Pick a machine and copy its Tailscale-only setup prompt into an AI agent running on
                that device:
              </p>
              <div className="composer-row">
                <select
                  className="select composer-target"
                  value={setupPromptMachineId}
                  onChange={(e) => setSetupPromptMachineId(e.target.value)}
                >
                  {machines.map((m) => (
                    <option key={m.id} value={m.id}>
                      {displayMachineName(m)} — {m.health?.online ? "ONLINE" : "OFFLINE"}
                    </option>
                  ))}
                </select>
                {(() => {
                  const sm = machines.find((m) => m.id === setupPromptMachineId);
                  if (!sm) return null;
                  return (
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() =>
                        handleCopyText(`tab-setup-${sm.id}`, buildMachineSetupPrompt(sm))
                      }
                    >
                      {copiedId === `tab-setup-${sm.id}` ? "Copied!" : "Copy Prompt"}
                    </button>
                  );
                })()}
              </div>
              {(() => {
                const sm = machines.find((m) => m.id === setupPromptMachineId);
                if (!sm) return null;
                return (
                  <pre className="code-block">{maskText(buildMachineSetupPrompt(sm))}</pre>
                );
              })()}

              <hr className="divider" />
              <h3>Trigger Computer Use from Any Device Agent</h3>
              <p className="muted">
                Coding agents on your Macs, Windows PC, or Linux boxes can delegate goals to
                GLM-5.3 (<code>delegate_computer_task</code>) or call policy-gated fleet tools
                directly. Every call appears live in this Web UI and respects Tier 2 approvals.
              </p>

              <h4>1. Streamable-HTTP MCP (Claude Code / OpenCode / Cursor)</h4>
              <pre className="code-block">{JSON.stringify(
                {
                  mcpServers: {
                    "cua-fleet": {
                      type: "http",
                      url: `${publicUrl}/mcp`,
                      headers: {
                        Authorization: "Bearer ${CUA_FLEET_AGENT_TOKEN}",
                        "X-Cua-Caller": "agent@my-device",
                      },
                    },
                  },
                },
                null,
                2
              )}</pre>

              <h4>2. Stdio MCP Bridge (Any Stdio-Only Harness)</h4>
              <pre className="code-block">{`cua-fleet mcp --url ${publicUrl}/mcp --caller claude@device`}</pre>

              <h4>3. REST API Trigger (Scripts / Bots / Shortcuts)</h4>
              <pre className="code-block">{`curl -X POST ${publicUrl}/api/v1/tasks \\
  -H "Content-Type: application/json" \\
  -H "Authorization: Bearer $CUA_FLEET_AGENT_TOKEN" \\
  -H "X-Cua-Caller: script@device" \\
  -d '{"goal": "Check system updates", "target_machine": "node-1", "wait": true}'`}</pre>
            </div>
          )}
          </section>
        ) : (
          <div className="collapsed-col" />
        )}
      </div>

      {/* Live Agent Question Popup Modal */}
      {questions.length > 0 && (() => {
        const q = questions[0];
        return (
          <div className="modal-backdrop">
            <div className="modal-card" role="dialog" aria-modal="true">
              <div className="modal-header">
                <span className="badge badge-tier1">AGENT QUESTION</span>
                {q.machine_id && <code>{displayMachineId(q.machine_id)}</code>}
                <span className="muted">from {displayCaller(q.caller)}</span>
              </div>
              <h3 className="modal-question">{maskText(q.question)}</h3>
              {q.context && <p className="modal-context">{maskText(q.context)}</p>}

              {q.options.length > 0 && (
                <div className="modal-options">
                  {q.options.map((opt, idx) => (
                    <button
                      key={idx}
                      className="btn modal-option-btn"
                      disabled={submittingAnswer}
                      onClick={() => handleAnswerQuestion(q.id, opt)}
                    >
                      <span className="opt-num">{idx + 1}</span>
                      <span>{maskText(opt)}</span>
                    </button>
                  ))}
                </div>
              )}

              <div className="modal-reply-row">
                <input
                  className="input"
                  autoFocus
                  placeholder="Or type a custom reply and press Enter…"
                  value={questionReply}
                  onChange={(e) => setQuestionReply(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && questionReply.trim()) {
                      handleAnswerQuestion(q.id, questionReply.trim());
                    }
                  }}
                />
                <button
                  className="btn btn-primary"
                  disabled={submittingAnswer || !questionReply.trim()}
                  onClick={() => handleAnswerQuestion(q.id, questionReply.trim())}
                >
                  Send
                </button>
                <button
                  className="btn"
                  disabled={submittingAnswer}
                  onClick={() => handleAnswerQuestion(q.id, null, true)}
                >
                  Dismiss
                </button>
              </div>
            </div>
          </div>
        );
      })()}
    </div>
  );
}
