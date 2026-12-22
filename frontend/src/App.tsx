import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { FleetSidebar } from "./components/FleetSidebar";
import { LiveViewerPane } from "./components/LiveViewerPane";
import { PromptComposer } from "./components/PromptComposer";
import { TaskStepCard } from "./components/TaskStepCard";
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
import {
  buildMachineSetupPrompt,
  buildSensitiveTermsRegex,
  formatContext,
  osLabel,
  readStoredBool,
  readStoredString,
  redactPII,
  writeStoredBool,
  writeStoredString,
  type SessionSummary,
  type WindowItem,
} from "./utils";

type RightTab = "drive" | "tasks" | "audit" | "settings" | "agents";

const MAX_CLIENT_TASKS = 50;

export function App() {
  const [health, setHealth] = useState<HealthSummary | null>(null);
  const [machines, setMachines] = useState<MachineInfo[]>([]);
  const [selectedId, setSelectedId] = useState<string>(() =>
    readStoredString("skyfall.selectedId", "")
  );
  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [questions, setQuestions] = useState<UserQuestion[]>([]);
  const [questionReply, setQuestionReply] = useState("");
  const [submittingAnswer, setSubmittingAnswer] = useState(false);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [wsConnected, setWsConnected] = useState(false);

  const [rightTab, setRightTab] = useState<RightTab>("drive");
  const [targetChoice, setTargetChoice] = useState<string>(() =>
    readStoredString("skyfall.targetChoice", "__selected__")
  );
  const [visionOverride, setVisionOverride] = useState<boolean>(() =>
    readStoredBool("skyfall.visionOverride", false)
  );
  const [autoApprove, setAutoApprove] = useState<boolean>(() =>
    readStoredBool("skyfall.autoApprove", false)
  );
  const [autoEnhance, setAutoEnhance] = useState<boolean>(() =>
    readStoredBool("skyfall.autoEnhance", false)
  );
  const [keepContext, setKeepContext] = useState<boolean>(() =>
    readStoredBool("skyfall.keepContext", true)
  );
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
  const [viewerViewOnly, setViewerViewOnly] = useState<boolean>(() =>
    readStoredBool("skyfall.viewerViewOnly", false)
  );
  const [blurStream, setBlurStream] = useState<boolean>(() =>
    readStoredBool("skyfall.blurStream", false)
  );

  const [privacyMode, setPrivacyMode] = useState<boolean>(() =>
    readStoredBool("cua-fleet.privacyMode", false)
  );
  const [sidebarHidden, setSidebarHidden] = useState<boolean>(() =>
    readStoredBool("cua-fleet.sidebarHidden", false)
  );
  const [consoleHidden, setConsoleHidden] = useState<boolean>(() =>
    readStoredBool("cua-fleet.consoleHidden", false)
  );

  const handleSelectMachine = useCallback((id: string) => {
    setSelectedId(id);
    writeStoredString("skyfall.selectedId", id);
  }, []);

  const handleTargetChoiceChange = useCallback((choice: string) => {
    setTargetChoice(choice);
    writeStoredString("skyfall.targetChoice", choice);
  }, []);

  const handleAutoApproveChange = useCallback((v: boolean) => {
    setAutoApprove(v);
    writeStoredBool("skyfall.autoApprove", v);
  }, []);

  const handleAutoEnhanceChange = useCallback((v: boolean) => {
    setAutoEnhance(v);
    writeStoredBool("skyfall.autoEnhance", v);
  }, []);

  const handleKeepContextChange = useCallback((v: boolean) => {
    setKeepContext(v);
    writeStoredBool("skyfall.keepContext", v);
  }, []);

  const handleVisionOverrideChange = useCallback((v: boolean) => {
    setVisionOverride(v);
    writeStoredBool("skyfall.visionOverride", v);
  }, []);

  const handleBlurChange = useCallback((v: boolean) => {
    setBlurStream(v);
    writeStoredBool("skyfall.blurStream", v);
  }, []);

  const togglePrivacy = useCallback(() => {
    setPrivacyMode((prev) => {
      const next = !prev;
      writeStoredBool("cua-fleet.privacyMode", next);
      return next;
    });
  }, []);

  const toggleSidebar = useCallback(() => {
    setSidebarHidden((prev) => {
      const next = !prev;
      writeStoredBool("cua-fleet.sidebarHidden", next);
      return next;
    });
  }, []);

  const toggleConsole = useCallback(() => {
    setConsoleHidden((prev) => {
      const next = !prev;
      writeStoredBool("cua-fleet.consoleHidden", next);
      return next;
    });
  }, []);

  // Scoped window capture for Tier 2 sensitive machines
  const [windowsList, setWindowsList] = useState<WindowItem[]>([]);
  const [selectedWindowKey, setSelectedWindowKey] = useState("");
  const [loadingWindows, setLoadingWindows] = useState(false);
  const [capturingFrame, setCapturingFrame] = useState(false);
  const [windowStatusMsg, setWindowStatusMsg] = useState<string | null>(null);

  const stepsEndRef = useRef<HTMLDivElement | null>(null);
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;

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
      if (!h.llm.vision) {
        setVisionOverride(false);
      }
    }
    if (mRes.ok) {
      const ms: MachineInfo[] = await mRes.json();
      setMachines(ms);
      setSelectedId((prev) => (prev && ms.some((m) => m.id === prev) ? prev : ms[0]?.id || ""));
      setPolicyMachineId((prev) => prev || ms[0]?.id || "");
      setSetupPromptMachineId((prev) => prev || ms.find((x) => !x.health?.online)?.id || ms[0]?.id || "");
    }
    if (tRes.ok) {
      const ts: TaskRecord[] = await tRes.json();
      setTasks(ts.slice(0, MAX_CLIENT_TASKS));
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
        if (typeof s.llm.default_system_prompt === "string") {
          setDefaultSystemPrompt(s.llm.default_system_prompt);
        }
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

  // Live WebSocket stream with exponential backoff and zero-cost keepalive pings
  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let retryTimer: number | null = null;
    let backoffMs = 1500;

    const connect = () => {
      if (closed) return;
      const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
      ws = new WebSocket(`${proto}//${window.location.host}/ws/events`);
      ws.onopen = () => {
        setWsConnected(true);
        backoffMs = 1500;
      };
      ws.onclose = () => {
        setWsConnected(false);
        if (!closed) {
          const delay = backoffMs;
          backoffMs = Math.min(10000, Math.round(backoffMs * 1.8));
          retryTimer = window.setTimeout(connect, delay);
        }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          const { type, payload } = msg;
          if (type === "ping") return;
          if (type === "snapshot") {
            if (Array.isArray(payload.pending_approvals)) setApprovals(payload.pending_approvals);
            if (Array.isArray(payload.pending_questions)) setQuestions(payload.pending_questions);
            if (Array.isArray(payload.tasks)) setTasks(payload.tasks.slice(0, MAX_CLIENT_TASKS));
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
            setTasks((prev) => [rec, ...prev.filter((t) => t.id !== rec.id)].slice(0, MAX_CLIENT_TASKS));
            setActiveTaskId(rec.id);
          } else if (type === "task_updated") {
            const rec: TaskRecord = payload;
            setTasks((prev) => {
              const exists = prev.some((t) => t.id === rec.id);
              return (exists ? prev.map((t) => (t.id === rec.id ? rec : t)) : [rec, ...prev]).slice(
                0,
                MAX_CLIENT_TASKS
              );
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
            // Apply settings deltas in-place instead of refetching all 8 REST endpoints
            if (payload?.llm) {
              setHealth((prev) =>
                prev
                  ? {
                      ...prev,
                      llm: {
                        base_url: payload.llm.base_url ?? prev.llm.base_url,
                        model: payload.llm.model ?? prev.llm.model,
                        context_window: payload.llm.context_window ?? prev.llm.context_window,
                        vision: payload.llm.vision ?? prev.llm.vision,
                      },
                    }
                  : prev
              );
              if (typeof payload.llm.vision === "boolean") {
                setVisionOverride(payload.llm.vision);
              }
              if (typeof payload.llm.is_custom_system_prompt === "boolean") {
                setIsCustomPrompt(payload.llm.is_custom_system_prompt);
              }
            }
            if (payload?.machine_id && payload?.policy) {
              setMachines((prev) =>
                prev.map((m) => (m.id === payload.machine_id ? { ...m, policy: payload.policy } : m))
              );
            }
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

  // Pre-compile ONE combined alternation RegExp when machines list changes
  const { aliasById, aliasLookup, sensitiveRegex } = useMemo(() => {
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
    return {
      aliasById: byId,
      aliasLookup: lookup,
      sensitiveRegex: buildSensitiveTermsRegex(terms),
    };
  }, [machines]);

  const maskText = useCallback(
    (value: string | null | undefined): string =>
      redactPII(value || "", privacyMode, aliasLookup, sensitiveRegex),
    [privacyMode, aliasLookup, sensitiveRegex]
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

  // Batch scroll-to-bottom on rAF without queuing smooth animations during step bursts
  useEffect(() => {
    const raf = window.requestAnimationFrame(() => {
      stepsEndRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [activeTask?.steps.length]);

  useEffect(() => {
    setWindowsList([]);
    setSelectedWindowKey("");
  }, [selectedId]);

  useEffect(() => {
    setShowCompletedSteps(false);
  }, [activeTaskId]);

  const handleProbeAll = useCallback(async () => {
    setProbing(true);
    try {
      await fetch("/api/v1/machines/probe", { method: "POST" });
    } finally {
      setProbing(false);
    }
  }, []);

  const handleEnhancePrompt = useCallback(
    async (rawGoal: string): Promise<string | null> => {
      setEnhancing(true);
      try {
        const target_machine =
          targetChoice === "__auto__"
            ? null
            : targetChoice === "__selected__"
            ? selectedIdRef.current || null
            : targetChoice;
        const res = await fetch("/api/v1/prompt/enhance", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ goal: rawGoal, target_machine }),
        });
        if (res.ok) {
          const data = await res.json();
          if (data.enhanced) return data.enhanced;
        }
        return null;
      } finally {
        setEnhancing(false);
      }
    },
    [targetChoice]
  );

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

  const handleRunTask = useCallback(
    async (rawGoal: string): Promise<boolean> => {
      setSubmitting(true);
      try {
        const target_machine =
          targetChoice === "__auto__"
            ? null
            : targetChoice === "__selected__"
            ? selectedIdRef.current || null
            : targetChoice;
        const res = await fetch("/api/v1/tasks", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            goal: rawGoal,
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
          setRightTab("drive");
          return true;
        }
        return false;
      } finally {
        setSubmitting(false);
      }
    },
    [targetChoice, health?.llm.vision, visionOverride, autoApprove, keepContext]
  );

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

  const handleLoadWindows = useCallback(async () => {
    const mid = selectedIdRef.current;
    if (!mid) return;
    setLoadingWindows(true);
    setWindowStatusMsg(null);
    try {
      const res = await fetch(`/api/v1/machines/${mid}/windows`);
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
  }, []);

  const handleCaptureWindow = useCallback(async () => {
    const mid = selectedIdRef.current;
    if (!mid || !selectedWindowKey) return;
    const [pidStr, window_id] = selectedWindowKey.split("::");
    setCapturingFrame(true);
    setWindowStatusMsg(null);
    try {
      const res = await fetch(`/api/v1/machines/${mid}/capture-window`, {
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
  }, [selectedWindowKey]);

  const loadAudit = async () => {
    const res = await fetch("/api/v1/audit?limit=150");
    if (res.ok) setAudit(await res.json());
  };

  const handleClearTasks = async () => {
    await fetch("/api/v1/tasks", { method: "DELETE" });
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
    }
  };

  const handleCopyText = useCallback(async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(key);
      window.setTimeout(() => setCopiedId((prev) => (prev === key ? null : prev)), 1800);
    } catch {
      // clipboard unavailable
    }
  }, []);

  const handleViewOnlyChange = useCallback((v: boolean) => {
    setViewerViewOnly(v);
    writeStoredBool("skyfall.viewerViewOnly", v);
    setIframeKey((k) => k + 1);
  }, []);

  const handleReloadStream = useCallback(() => {
    setIframeKey((k) => k + 1);
  }, []);

  const setupPromptMachine = useMemo(
    () => machines.find((m) => m.id === setupPromptMachineId) || null,
    [machines, setupPromptMachineId]
  );
  const setupPromptText = useMemo(
    () => (setupPromptMachine ? buildMachineSetupPrompt(setupPromptMachine) : ""),
    [setupPromptMachine]
  );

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
            <span className="question-pill">{questions.length} Question Waiting</span>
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
        {/* Left Sidebar: Fleet Machines (Memoized) */}
        {!sidebarHidden ? (
          <FleetSidebar
            machines={machines}
            selectedId={selectedId}
            probing={probing}
            onSelect={handleSelectMachine}
            onProbeAll={handleProbeAll}
            onToggleSidebar={toggleSidebar}
            displayMachineName={displayMachineName}
            maskText={maskText}
          />
        ) : (
          <div className="collapsed-col" />
        )}

        {/* Center Pane: Live Viewer (Memoized — isolated from keystrokes & step streams) */}
        <LiveViewerPane
          selectedMachine={selectedMachine}
          privacyMode={privacyMode}
          blurStream={blurStream}
          viewerViewOnly={viewerViewOnly}
          iframeKey={iframeKey}
          probing={probing}
          copiedId={copiedId}
          windowsList={windowsList}
          selectedWindowKey={selectedWindowKey}
          loadingWindows={loadingWindows}
          capturingFrame={capturingFrame}
          windowStatusMsg={windowStatusMsg}
          onBlurChange={handleBlurChange}
          onViewOnlyChange={handleViewOnlyChange}
          onReloadStream={handleReloadStream}
          onLoadWindows={handleLoadWindows}
          onSelectWindowKey={setSelectedWindowKey}
          onCaptureWindow={handleCaptureWindow}
          onCopyText={handleCopyText}
          onProbeAll={handleProbeAll}
          displayMachineName={displayMachineName}
          displayMachineId={displayMachineId}
          displayHost={displayHost}
          maskText={maskText}
        />

        {/* Right Pane: Approvals + Agent Console / Tasks / Audit / Settings / Setup */}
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
                        style={{
                          width: `${Math.min(
                            100,
                            Math.max(activeSession.prompt_tokens > 0 ? 2 : 0, activeSession.usage_pct)
                          )}%`,
                        }}
                      />
                    </div>
                  </div>
                  <div className="context-actions">
                    <label
                      className="checkbox"
                      title="Keep conversation memory across follow-up prompts on this machine"
                    >
                      <input
                        type="checkbox"
                        checked={keepContext}
                        onChange={(e) => handleKeepContextChange(e.target.checked)}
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

                <PromptComposer
                  machines={machines}
                  selectedMachine={selectedMachine}
                  targetChoice={targetChoice}
                  autoApprove={autoApprove}
                  autoEnhance={autoEnhance}
                  visionSupported={Boolean(health?.llm.vision)}
                  visionOverride={visionOverride}
                  localSttAvailable={Boolean(health?.stt?.available)}
                  submitting={submitting}
                  enhancing={enhancing}
                  onTargetChange={handleTargetChoiceChange}
                  onAutoApproveChange={handleAutoApproveChange}
                  onAutoEnhanceChange={handleAutoEnhanceChange}
                  onVisionOverrideChange={handleVisionOverrideChange}
                  onEnhance={handleEnhancePrompt}
                  onRun={handleRunTask}
                  displayMachineName={displayMachineName}
                />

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
                            <TaskStepCard
                              key={`${activeTask.id}-${idx}`}
                              step={s}
                              displayMachineId={displayMachineId}
                              maskText={maskText}
                            />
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
                    <div key={`${a.timestamp}-${i}`} className="audit-row">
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
                    <span className="muted">({isCustomPrompt ? "custom" : "default"})</span>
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
                  Pick a machine and copy its Tailscale-only setup prompt into an AI agent running
                  on that device:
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
                  {setupPromptMachine && (
                    <button
                      className="btn btn-sm btn-primary"
                      onClick={() =>
                        handleCopyText(`tab-setup-${setupPromptMachine.id}`, setupPromptText)
                      }
                    >
                      {copiedId === `tab-setup-${setupPromptMachine.id}`
                        ? "Copied!"
                        : "Copy Prompt"}
                    </button>
                  )}
                </div>
                {setupPromptMachine && (
                  <pre className="code-block">{maskText(setupPromptText)}</pre>
                )}

                <hr className="divider" />
                <h3>Trigger Computer Use from Any Device Agent</h3>
                <p className="muted">
                  Coding agents on your Macs, Windows PCs, or Linux hosts can delegate goals to your
                  configured LLM (<code>delegate_computer_task</code>) or call policy-gated fleet
                  tools directly. Every call appears live in this Web UI and respects Tier 2
                  approvals.
                </p>

                <h4>1. Streamable-HTTP MCP (Claude Code / OpenCode / Cursor)</h4>
                <pre className="code-block">
                  {JSON.stringify(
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
                  )}
                </pre>

                <h4>2. Stdio MCP Bridge (Any Stdio-Only Harness)</h4>
                <pre className="code-block">{`cua-fleet mcp --url ${publicUrl}/mcp --caller agent@device`}</pre>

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
      {questions.length > 0 &&
        (() => {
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
