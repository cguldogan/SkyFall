import React, { useRef, useState } from "react";
import type { MachineInfo, MachinePolicy } from "../types";

export interface LLMSettingsState {
  baseUrl: string;
  model: string;
  apiKeyEnv: string;
  apiKeySource: "inline" | "env" | "fallback";
  hasApiKey: boolean;
  contextWindow: number;
  maxSteps: number;
  temperature: number;
  visionDefault: boolean;
  systemPrompt: string;
  defaultSystemPrompt: string;
  isCustomPrompt: boolean;
  configPath: string | null;
}

interface ProviderPreset {
  label: string;
  baseUrl: string;
  model: string;
  contextWindow: number;
  vision: boolean;
  apiKeyEnv: string;
}

const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    label: "Ollama",
    baseUrl: "http://127.0.0.1:11434/v1",
    model: "qwen2.5:14b",
    contextWindow: 128_000,
    vision: false,
    apiKeyEnv: "CUA_FLEET_LLM_API_KEY",
  },
  {
    label: "LM Studio",
    baseUrl: "http://127.0.0.1:1234/v1",
    model: "local-model",
    contextWindow: 128_000,
    vision: false,
    apiKeyEnv: "CUA_FLEET_LLM_API_KEY",
  },
  {
    label: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    model: "gpt-4o",
    contextWindow: 128_000,
    vision: true,
    apiKeyEnv: "OPENAI_API_KEY",
  },
  {
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    model: "anthropic/claude-sonnet-4",
    contextWindow: 200_000,
    vision: true,
    apiKeyEnv: "OPENROUTER_API_KEY",
  },
  {
    label: "vLLM / Custom",
    baseUrl: "http://127.0.0.1:8000/v1",
    model: "default",
    contextWindow: 128_000,
    vision: false,
    apiKeyEnv: "CUA_FLEET_LLM_API_KEY",
  },
];

interface MachineFormState {
  editingId: string | null;
  id: string;
  name: string;
  os: "macos" | "windows" | "linux";
  tier: 1 | 2;
  transport: "spacesd" | "ssh_driver" | "local_driver";
  host: string;
  port: number;
  sshTarget: string;
  description: string;
}

const EMPTY_MACHINE_FORM: MachineFormState = {
  editingId: null,
  id: "",
  name: "",
  os: "macos",
  tier: 1,
  transport: "spacesd",
  host: "",
  port: 3211,
  sshTarget: "",
  description: "",
};

function slugifyMachineId(name: string): string {
  return name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 48);
}

interface TestConnectionResult {
  ok: boolean;
  latency_ms?: number | null;
  models?: string[];
  model_found?: boolean;
  error?: string | null;
}

interface SettingsPanelProps {
  privacyMode: boolean;
  machines: MachineInfo[];
  displayMachineName: (m: MachineInfo) => string;
  policyMachineId: string;
  onPolicyMachineIdChange: (id: string) => void;
  onToggleMachinePolicy: (
    machine: MachineInfo,
    field: keyof MachinePolicy,
    value: boolean,
  ) => void;
  llm: LLMSettingsState;
  onLlmChange: (patch: Partial<LLMSettingsState>) => void;
  onRefreshAll: () => Promise<void>;
}

export const SettingsPanel: React.FC<SettingsPanelProps> = ({
  privacyMode,
  machines,
  displayMachineName,
  policyMachineId,
  onPolicyMachineIdChange,
  onToggleMachinePolicy,
  llm,
  onLlmChange,
  onRefreshAll,
}) => {
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [savingLlm, setSavingLlm] = useState(false);
  const [testingLlm, setTestingLlm] = useState(false);
  const [testResult, setTestResult] = useState<TestConnectionResult | null>(null);
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([]);
  const [statusMsg, setStatusMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  // Machine manager form
  const [showMachineForm, setShowMachineForm] = useState(false);
  const [machineForm, setMachineForm] = useState<MachineFormState>(EMPTY_MACHINE_FORM);
  const [savingMachine, setSavingMachine] = useState(false);

  const importInputRef = useRef<HTMLInputElement | null>(null);

  const handleSaveLLM = async (opts?: { resetPrompt?: boolean; clearApiKey?: boolean }) => {
    setSavingLlm(true);
    setStatusMsg(null);
    try {
      const body: Record<string, unknown> = {
        base_url: llm.baseUrl,
        model: llm.model,
        api_key_env: llm.apiKeyEnv,
        context_window: llm.contextWindow,
        max_steps: llm.maxSteps,
        temperature: llm.temperature,
        vision: llm.visionDefault,
        system_prompt: opts?.resetPrompt ? undefined : llm.systemPrompt,
        reset_system_prompt: Boolean(opts?.resetPrompt),
        clear_api_key: Boolean(opts?.clearApiKey),
      };
      if (apiKeyInput.trim()) {
        body.api_key_inline = apiKeyInput.trim();
      }
      const res = await fetch("/api/v1/settings/llm", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const text = await res.text();
        setStatusMsg({ kind: "err", text: `Failed to save LLM settings (${res.status}): ${text}` });
        return;
      }
      const data = await res.json();
      setApiKeyInput("");
      if (data.llm) {
        onLlmChange({
          systemPrompt:
            typeof data.llm.system_prompt === "string"
              ? data.llm.system_prompt
              : llm.systemPrompt,
          isCustomPrompt: Boolean(data.llm.is_custom_system_prompt),
          apiKeySource: data.llm.api_key_source ?? llm.apiKeySource,
          hasApiKey: Boolean(data.llm.has_api_key),
        });
      }
      setStatusMsg({
        kind: "ok",
        text: data.persisted
          ? "LLM settings saved to fleet.yaml (automatic .bak backup created)."
          : "LLM settings applied in memory.",
      });
    } finally {
      setSavingLlm(false);
    }
  };

  const handleTestConnection = async () => {
    setTestingLlm(true);
    setTestResult(null);
    try {
      const res = await fetch("/api/v1/settings/llm/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          base_url: llm.baseUrl,
          model: llm.model,
          api_key_env: llm.apiKeyEnv,
          api_key_inline: apiKeyInput.trim() || undefined,
        }),
      });
      const data: TestConnectionResult = await res.json();
      setTestResult(data);
      if (Array.isArray(data.models) && data.models.length > 0) {
        setDiscoveredModels(data.models);
      }
    } catch (err) {
      setTestResult({
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setTestingLlm(false);
    }
  };

  const openAddMachine = () => {
    setMachineForm(EMPTY_MACHINE_FORM);
    setShowMachineForm(true);
    setStatusMsg(null);
  };

  const openEditMachine = (m: MachineInfo) => {
    setMachineForm({
      editingId: m.id,
      id: m.id,
      name: m.name,
      os: m.os,
      tier: m.tier === 2 ? 2 : 1,
      transport: m.transport,
      host: m.transport === "spacesd" ? m.host || "" : "",
      port: m.port || 3211,
      sshTarget: m.ssh_target || (m.transport === "ssh_driver" ? m.host || "" : ""),
      description: m.description || "",
    });
    setShowMachineForm(true);
    setStatusMsg(null);
  };

  const handleSaveMachine = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingMachine(true);
    setStatusMsg(null);
    try {
      const id = (machineForm.editingId || machineForm.id || slugifyMachineId(machineForm.name)).trim();
      const payload = {
        id,
        name: machineForm.name.trim() || id,
        os: machineForm.os,
        tier: machineForm.tier,
        transport: machineForm.transport,
        host: machineForm.transport === "spacesd" ? machineForm.host.trim() : null,
        port: machineForm.port || 3211,
        ssh_target: machineForm.sshTarget.trim() || null,
        description: machineForm.description.trim(),
        probe: true,
      };
      const url = machineForm.editingId
        ? `/api/v1/machines/${encodeURIComponent(machineForm.editingId)}`
        : "/api/v1/machines";
      const method = machineForm.editingId ? "PUT" : "POST";
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
        setStatusMsg({ kind: "err", text: err.detail || `Failed to save machine (${res.status})` });
        return;
      }
      setShowMachineForm(false);
      setMachineForm(EMPTY_MACHINE_FORM);
      await onRefreshAll();
      setStatusMsg({
        kind: "ok",
        text: machineForm.editingId
          ? `Updated machine "${payload.name}" and saved fleet.yaml.`
          : `Added machine "${payload.name}" and saved fleet.yaml.`,
      });
    } finally {
      setSavingMachine(false);
    }
  };

  const handleDeleteMachine = async (m: MachineInfo) => {
    if (!window.confirm(`Remove machine "${displayMachineName(m)}" from your fleet?`)) {
      return;
    }
    setStatusMsg(null);
    const res = await fetch(`/api/v1/machines/${encodeURIComponent(m.id)}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
      setStatusMsg({ kind: "err", text: err.detail || `Failed to remove machine (${res.status})` });
      return;
    }
    await onRefreshAll();
    setStatusMsg({ kind: "ok", text: `Removed "${m.id}" and updated fleet.yaml.` });
  };

  const handleExportConfig = async () => {
    setStatusMsg(null);
    const res = await fetch("/api/v1/settings/config/export");
    if (!res.ok) {
      setStatusMsg({ kind: "err", text: `Export failed (HTTP ${res.status})` });
      return;
    }
    const data = await res.json();
    const blob = new Blob([data.yaml_text], { type: "text/yaml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = data.filename || "fleet.yaml";
    a.click();
    URL.revokeObjectURL(url);
    setStatusMsg({
      kind: "ok",
      text: "Exported sanitized fleet.yaml (inline API keys & tokens stripped).",
    });
  };

  const handleImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setStatusMsg(null);
    const yamlText = await file.text();
    const res = await fetch("/api/v1/settings/config/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ yaml_text: yamlText }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }));
      setStatusMsg({ kind: "err", text: err.detail || `Import failed (HTTP ${res.status})` });
      return;
    }
    const data = await res.json();
    await onRefreshAll();
    setStatusMsg({
      kind: "ok",
      text: `Imported fleet.yaml (${data.machines_count} machine(s), model: ${data.llm_model}). Previous config backed up to fleet.yaml.bak.`,
    });
  };

  return (
    <div className="tab-body scroll-list settings-body">
      <h3>LLM Provider</h3>
      <div className="preset-row">
        {PROVIDER_PRESETS.map((preset) => (
          <button
            key={preset.label}
            type="button"
            className="btn btn-sm"
            disabled={privacyMode}
            onClick={() => {
              onLlmChange({
                baseUrl: preset.baseUrl,
                model: preset.model,
                contextWindow: preset.contextWindow,
                visionDefault: preset.vision,
                apiKeyEnv: preset.apiKeyEnv,
              });
              setTestResult(null);
            }}
          >
            {preset.label}
          </button>
        ))}
      </div>

      <label className="field-label">
        Base URL (OpenAI-compatible)
        <input
          className="input"
          placeholder="http://127.0.0.1:11434/v1"
          value={privacyMode ? "[redacted-url]" : llm.baseUrl}
          readOnly={privacyMode}
          onChange={(e) => onLlmChange({ baseUrl: e.target.value })}
        />
      </label>

      <label className="field-label">
        Model ID
        <input
          className="input"
          list="skyfall-discovered-models"
          placeholder="qwen2.5:14b or gpt-4o"
          value={llm.model}
          onChange={(e) => onLlmChange({ model: e.target.value })}
        />
        {discoveredModels.length > 0 && (
          <datalist id="skyfall-discovered-models">
            {discoveredModels.map((m) => (
              <option key={m} value={m} />
            ))}
          </datalist>
        )}
      </label>

      <div className="field-grid field-grid-2">
        <label className="field-label">
          <span>
            API Key{" "}
            <span className="muted">
              (
              {llm.apiKeySource === "inline"
                ? "saved in config"
                : llm.apiKeySource === "env"
                  ? `from $${llm.apiKeyEnv}`
                  : "optional for local"}
              )
            </span>
          </span>
          <input
            className="input"
            type="password"
            autoComplete="off"
            placeholder={llm.hasApiKey ? "•••••••• (leave blank to keep)" : "sk-... (optional)"}
            value={apiKeyInput}
            disabled={privacyMode}
            onChange={(e) => setApiKeyInput(e.target.value)}
          />
        </label>
        <label className="field-label">
          API Key Env Var
          <input
            className="input"
            placeholder="OPENAI_API_KEY"
            value={llm.apiKeyEnv}
            disabled={privacyMode}
            onChange={(e) => onLlmChange({ apiKeyEnv: e.target.value })}
          />
        </label>
      </div>

      <div className="field-grid">
        <label className="field-label">
          Context Window
          <input
            className="input"
            type="number"
            value={llm.contextWindow}
            onChange={(e) => onLlmChange({ contextWindow: Number(e.target.value) })}
          />
        </label>
        <label className="field-label">
          Max Steps
          <input
            className="input"
            type="number"
            value={llm.maxSteps}
            onChange={(e) => onLlmChange({ maxSteps: Number(e.target.value) })}
          />
        </label>
        <label className="field-label">
          Temp
          <input
            className="input"
            type="number"
            step="0.1"
            value={llm.temperature}
            onChange={(e) => onLlmChange({ temperature: Number(e.target.value) })}
          />
        </label>
      </div>

      <label className="checkbox">
        <input
          type="checkbox"
          checked={llm.visionDefault}
          onChange={(e) => onLlmChange({ visionDefault: e.target.checked })}
        />
        Default Vision Enabled (requires VLM endpoint)
      </label>

      <label className="field-label">
        <span>
          Agent System Prompt{" "}
          <span className="muted">({llm.isCustomPrompt ? "custom" : "default"})</span>
        </span>
        <textarea
          className="textarea sys-prompt-textarea"
          rows={6}
          value={llm.systemPrompt}
          onChange={(e) => onLlmChange({ systemPrompt: e.target.value })}
        />
      </label>

      <div className="preset-row">
        <button
          type="button"
          className="btn btn-sm btn-primary"
          onClick={() => handleSaveLLM()}
          disabled={savingLlm || privacyMode}
        >
          {savingLlm ? "Saving…" : "Save LLM & Prompt"}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          onClick={handleTestConnection}
          disabled={testingLlm || privacyMode}
        >
          {testingLlm ? "Testing…" : "Test Connection"}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          onClick={() => {
            if (llm.defaultSystemPrompt) onLlmChange({ systemPrompt: llm.defaultSystemPrompt });
            void handleSaveLLM({ resetPrompt: true });
          }}
          disabled={savingLlm || privacyMode}
        >
          Reset Prompt
        </button>
        {llm.apiKeySource === "inline" && (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => handleSaveLLM({ clearApiKey: true })}
            disabled={savingLlm || privacyMode}
          >
            Clear Saved Key
          </button>
        )}
      </div>

      {testResult && (
        <div className={testResult.ok ? "settings-saved" : "settings-error"}>
          {testResult.ok
            ? `Connected in ${testResult.latency_ms ?? "?"}ms · ${testResult.models?.length ?? 0} model(s) listed` +
              (testResult.model_found
                ? ` · "${llm.model}" found`
                : testResult.models?.length
                  ? ` · "${llm.model}" not in list (click Model ID to pick)`
                  : "")
            : `Connection failed: ${testResult.error || "unreachable"}`}
        </div>
      )}

      <hr className="divider" />

      <div className="section-header-row">
        <h3>Fleet Machines ({machines.length})</h3>
        <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={privacyMode}
          onClick={() => (showMachineForm ? setShowMachineForm(false) : openAddMachine())}
        >
          {showMachineForm ? "Cancel" : "+ Add Machine"}
        </button>
      </div>

      {showMachineForm && (
        <form className="machine-editor-card" onSubmit={handleSaveMachine}>
          <div className="field-grid field-grid-2">
            <label className="field-label">
              Display Name
              <input
                className="input"
                required
                placeholder="Studio Mac or Office Windows PC"
                value={machineForm.name}
                onChange={(e) => {
                  const name = e.target.value;
                  setMachineForm((prev) => ({
                    ...prev,
                    name,
                    id: prev.editingId ? prev.id : slugifyMachineId(name),
                  }));
                }}
              />
            </label>
            <label className="field-label">
              Machine ID
              <input
                className="input"
                required
                disabled={Boolean(machineForm.editingId)}
                placeholder="studio-mac"
                value={machineForm.id}
                onChange={(e) =>
                  setMachineForm((prev) => ({ ...prev, id: slugifyMachineId(e.target.value) }))
                }
              />
            </label>
          </div>

          <div className="field-grid">
            <label className="field-label">
              OS
              <select
                className="select"
                value={machineForm.os}
                onChange={(e) =>
                  setMachineForm((prev) => ({
                    ...prev,
                    os: e.target.value as "macos" | "windows" | "linux",
                  }))
                }
              >
                <option value="macos">macOS</option>
                <option value="windows">Windows</option>
                <option value="linux">Linux</option>
              </select>
            </label>
            <label className="field-label">
              Security Tier
              <select
                className="select"
                value={machineForm.tier}
                onChange={(e) =>
                  setMachineForm((prev) => ({
                    ...prev,
                    tier: Number(e.target.value) === 2 ? 2 : 1,
                  }))
                }
              >
                <option value={1}>Tier 1 (Full)</option>
                <option value={2}>Tier 2 (Sensitive)</option>
              </select>
            </label>
            <label className="field-label">
              Transport
              <select
                className="select"
                value={machineForm.transport}
                onChange={(e) =>
                  setMachineForm((prev) => ({
                    ...prev,
                    transport: e.target.value as "spacesd" | "ssh_driver" | "local_driver",
                  }))
                }
              >
                <option value="spacesd">cua-spacesd (LAN/VPN)</option>
                <option value="ssh_driver">SSH cua-driver</option>
                <option value="local_driver">Local cua-driver</option>
              </select>
            </label>
          </div>

          {machineForm.transport === "spacesd" && (
            <div className="field-grid field-grid-2">
              <label className="field-label">
                Host / Tailscale IP
                <input
                  className="input"
                  required
                  placeholder="100.x.y.z or my-workstation"
                  value={machineForm.host}
                  onChange={(e) => setMachineForm((prev) => ({ ...prev, host: e.target.value }))}
                />
              </label>
              <label className="field-label">
                Port
                <input
                  className="input"
                  type="number"
                  value={machineForm.port}
                  onChange={(e) =>
                    setMachineForm((prev) => ({ ...prev, port: Number(e.target.value) || 3211 }))
                  }
                />
              </label>
            </div>
          )}

          {(machineForm.transport === "ssh_driver" || machineForm.transport === "spacesd") && (
            <label className="field-label">
              SSH Target {machineForm.transport === "spacesd" ? "(optional fallback)" : "(required)"}
              <input
                className="input"
                required={machineForm.transport === "ssh_driver"}
                placeholder="user@my-machine"
                value={machineForm.sshTarget}
                onChange={(e) =>
                  setMachineForm((prev) => ({ ...prev, sshTarget: e.target.value }))
                }
              />
            </label>
          )}

          <label className="field-label">
            Description (optional)
            <input
              className="input"
              placeholder="Dev workstation, build box, etc."
              value={machineForm.description}
              onChange={(e) =>
                setMachineForm((prev) => ({ ...prev, description: e.target.value }))
              }
            />
          </label>

          <div className="preset-row">
            <button type="submit" className="btn btn-sm btn-primary" disabled={savingMachine}>
              {savingMachine
                ? "Saving…"
                : machineForm.editingId
                  ? "Update Machine"
                  : "Add & Probe Machine"}
            </button>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setShowMachineForm(false)}
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="machine-manage-list">
        {machines.map((m) => (
          <div key={m.id} className="machine-manage-row">
            <div className="machine-manage-info">
              <strong>{displayMachineName(m)}</strong>
              <span className="muted">
                {m.id} · {m.os} · T{m.tier} · {m.transport}
              </span>
            </div>
            <div className="machine-manage-actions">
              <button
                type="button"
                className="btn btn-sm"
                disabled={privacyMode}
                onClick={() => openEditMachine(m)}
              >
                Edit
              </button>
              <button
                type="button"
                className="btn btn-sm"
                disabled={privacyMode}
                onClick={() => handleDeleteMachine(m)}
              >
                Remove
              </button>
            </div>
          </div>
        ))}
      </div>

      <hr className="divider" />
      <h3>Per-Machine Policy</h3>
      <select
        className="select"
        value={policyMachineId}
        onChange={(e) => onPolicyMachineIdChange(e.target.value)}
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
                onChange={(e) => onToggleMachinePolicy(pm, "allow_shell", e.target.checked)}
              />
              Allow Shell {t2 && "(locked OFF for Tier 2)"}
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={pm.policy.allow_files}
                disabled={t2}
                onChange={(e) => onToggleMachinePolicy(pm, "allow_files", e.target.checked)}
              />
              Allow Files {t2 && "(locked OFF for Tier 2)"}
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={pm.policy.allow_foreground}
                onChange={(e) => onToggleMachinePolicy(pm, "allow_foreground", e.target.checked)}
              />
              Allow Foreground Input
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={pm.policy.require_approval_for_shell}
                disabled={t2}
                onChange={(e) =>
                  onToggleMachinePolicy(pm, "require_approval_for_shell", e.target.checked)
                }
              />
              Require Approval for Shell
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={pm.policy.require_approval_for_foreground}
                onChange={(e) =>
                  onToggleMachinePolicy(pm, "require_approval_for_foreground", e.target.checked)
                }
              />
              Require Approval for Foreground
            </label>
            <label className="checkbox">
              <input
                type="checkbox"
                checked={pm.policy.require_approval_for_actions}
                onChange={(e) =>
                  onToggleMachinePolicy(pm, "require_approval_for_actions", e.target.checked)
                }
              />
              Require Approval for GUI Actions
            </label>
          </div>
        );
      })()}

      <hr className="divider" />
      <h3>Config Backup & Portability</h3>
      {llm.configPath && (
        <div className="muted config-path-hint">
          Active config: <code>{privacyMode ? "[redacted-path]" : llm.configPath}</code>
        </div>
      )}
      <div className="preset-row">
        <button type="button" className="btn btn-sm" onClick={handleExportConfig}>
          Export fleet.yaml
        </button>
        <button
          type="button"
          className="btn btn-sm"
          disabled={privacyMode}
          onClick={() => importInputRef.current?.click()}
        >
          Import fleet.yaml
        </button>
        <input
          ref={importInputRef}
          type="file"
          accept=".yaml,.yml,text/yaml"
          style={{ display: "none" }}
          onChange={handleImportFile}
        />
      </div>

      {statusMsg && (
        <div className={statusMsg.kind === "ok" ? "settings-saved" : "settings-error"}>
          {statusMsg.text}
        </div>
      )}
    </div>
  );
};
