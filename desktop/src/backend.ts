import { ChildProcess, spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { RuntimePaths, augmentPath } from "./env";

export interface HealthSnapshot {
  ok: boolean;
  machines_count?: number;
  pending_approvals?: number;
  public_url?: string;
  llm?: {
    base_url?: string;
    model?: string;
    vision?: boolean;
  };
}

export interface EmergencyStopResult {
  ok: boolean;
  cancelled_tasks: number;
  cancelled_approvals: number;
  cancelled_questions: number;
}

export type BackendState = "stopped" | "starting" | "running" | "error";

export class BackendManager {
  private proc: ChildProcess | null = null;
  private logStream: fs.WriteStream | null = null;
  private recentLogs: string[] = [];
  private state: BackendState = "stopped";
  private attachedExternal = false;
  private lastError: string | null = null;
  private readonly logFilePath: string;
  private readonly maxLogLines = 80;

  constructor(
    private readonly paths: RuntimePaths,
    logsDir: string,
    private readonly onStateChange?: (state: BackendState, detail?: string) => void,
  ) {
    fs.mkdirSync(logsDir, { recursive: true });
    this.logFilePath = path.join(logsDir, "skyfall-backend.log");
  }

  getState(): BackendState {
    return this.state;
  }

  getLastError(): string | null {
    return this.lastError;
  }

  isAttachedExternal(): boolean {
    return this.attachedExternal;
  }

  getLogFilePath(): string {
    return this.logFilePath;
  }

  getRecentLogs(): string {
    return this.recentLogs.join("\n");
  }

  private setState(next: BackendState, detail?: string): void {
    this.state = next;
    if (next === "error" && detail) {
      this.lastError = detail;
    } else if (next === "running") {
      this.lastError = null;
    }
    this.onStateChange?.(next, detail);
  }

  private appendLog(prefix: string, chunk: Buffer | string): void {
    const text = typeof chunk === "string" ? chunk : chunk.toString("utf-8");
    const ts = new Date().toISOString();
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue;
      const formatted = `[${ts}] [${prefix}] ${line}`;
      this.recentLogs.push(formatted);
      if (this.recentLogs.length > this.maxLogLines) {
        this.recentLogs.shift();
      }
      this.logStream?.write(formatted + "\n");
    }
  }

  async fetchHealth(timeoutMs = 2500): Promise<HealthSnapshot | null> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const resp = await fetch(this.paths.healthUrl, { signal: controller.signal });
      if (!resp.ok) return null;
      const data = (await resp.json()) as HealthSnapshot;
      return data && data.ok ? data : null;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  async triggerEmergencyStop(): Promise<EmergencyStopResult> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    try {
      const resp = await fetch(`${this.paths.apiBaseUrl}/api/v1/emergency-stop`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
      });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status}: ${await resp.text()}`);
      }
      return (await resp.json()) as EmergencyStopResult;
    } finally {
      clearTimeout(timer);
    }
  }

  async start(timeoutMs = 30_000): Promise<HealthSnapshot> {
    if (this.state === "running") {
      const health = await this.fetchHealth();
      if (health) return health;
    }

    this.setState("starting");
    this.attachedExternal = false;

    // If a healthy SkyFall backend is already running on the target port (and spawn isn't forced),
    // attach cleanly instead of failing with EADDRINUSE.
    if (process.env.SKYFALL_FORCE_SPAWN !== "1") {
      const existing = await this.fetchHealth(1000);
      if (existing) {
        this.attachedExternal = true;
        this.appendLog("desktop", `Attached to existing SkyFall server at ${this.paths.apiBaseUrl}`);
        this.setState("running", "Attached to existing local server");
        return existing;
      }
    }

    await this.stop();
    this.setState("starting");

    this.logStream = fs.createWriteStream(this.logFilePath, { flags: "a" });
    this.recentLogs = [];

    const env: NodeJS.ProcessEnv = {
      ...process.env,
      PATH: augmentPath(process.env.PATH),
      PYTHONUNBUFFERED: "1",
    };

    const { command, args, cwd } = this.buildSpawnCommand();
    this.appendLog("desktop", `Starting backend: ${command} ${args.join(" ")}`);

    type EarlyExit = { code: number | null; signal: NodeJS.Signals | null; err?: Error };
    const earlyExit: { value: EarlyExit | null } = { value: null };

    const child = spawn(command, args, {
      cwd,
      env,
      stdio: ["ignore", "pipe", "pipe"],
      windowsHide: true,
    });
    this.proc = child;

    child.stdout?.on("data", (buf) => this.appendLog("stdout", buf));
    child.stderr?.on("data", (buf) => this.appendLog("stderr", buf));

    child.on("error", (err) => {
      earlyExit.value = { code: null, signal: null, err };
      this.appendLog("desktop", `Spawn error: ${err.message}`);
    });

    child.on("exit", (code, signal) => {
      this.appendLog("desktop", `Backend exited (code=${code}, signal=${signal})`);
      if (this.proc === child) {
        this.proc = null;
      }
      earlyExit.value = { code, signal };
      if (this.state === "running") {
        this.setState("error", `Backend exited unexpectedly (code ${code ?? signal ?? "unknown"})`);
      }
    });

    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      const exitInfo = earlyExit.value;
      if (exitInfo) {
        const reason = exitInfo.err
          ? `Failed to launch backend (${command}): ${exitInfo.err.message}`
          : `Backend exited during startup (code ${exitInfo.code ?? exitInfo.signal}).`;
        const tail = this.recentLogs.slice(-12).join("\n");
        const detail = tail ? `${reason}\n\n${tail}` : reason;
        this.setState("error", detail);
        throw new Error(detail);
      }
      const health = await this.fetchHealth(800);
      if (health) {
        this.setState("running");
        return health;
      }
      await sleep(250);
    }

    await this.stop();
    const msg = `Timed out after ${Math.round(timeoutMs / 1000)}s waiting for SkyFall backend at ${this.paths.healthUrl}.`;
    const tail = this.recentLogs.slice(-12).join("\n");
    const detail = tail ? `${msg}\n\n${tail}` : msg;
    this.setState("error", detail);
    throw new Error(detail);
  }

  async restart(): Promise<HealthSnapshot> {
    await this.stop();
    return this.start();
  }

  async stop(): Promise<void> {
    if (this.attachedExternal) {
      this.attachedExternal = false;
      this.setState("stopped");
      return;
    }

    const child = this.proc;
    this.proc = null;

    if (child && child.pid && child.exitCode === null && !child.killed) {
      this.appendLog("desktop", `Stopping backend (pid ${child.pid})...`);
      await terminateProcessTree(child);
    }

    if (this.logStream) {
      this.logStream.end();
      this.logStream = null;
    }
    this.setState("stopped");
  }

  private buildSpawnCommand(): { command: string; args: string[]; cwd: string } {
    const serveArgs = [
      "serve",
      "--config",
      this.paths.configPath,
      "--host",
      this.paths.host,
      "--port",
      String(this.paths.port),
      "--auto-init",
    ];

    if (this.paths.backendMode === "sidecar" && this.paths.sidecarExecutable) {
      if (!fs.existsSync(this.paths.sidecarExecutable)) {
        throw new Error(
          `Bundled SkyFall backend binary not found at ${this.paths.sidecarExecutable}`,
        );
      }
      return {
        command: this.paths.sidecarExecutable,
        args: serveArgs,
        cwd: path.dirname(this.paths.sidecarExecutable),
      };
    }

    // Dev mode: prefer repo .venv/bin/cua-fleet if present for fastest startup, else `uv run`.
    const venvBin =
      process.platform === "win32"
        ? path.join(this.paths.repoRoot, ".venv", "Scripts", "cua-fleet.exe")
        : path.join(this.paths.repoRoot, ".venv", "bin", "cua-fleet");
    if (fs.existsSync(venvBin)) {
      return {
        command: venvBin,
        args: serveArgs,
        cwd: this.paths.repoRoot,
      };
    }

    return {
      command: "uv",
      args: ["run", "--directory", this.paths.repoRoot, "cua-fleet", ...serveArgs],
      cwd: this.paths.repoRoot,
    };
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function terminateProcessTree(child: ChildProcess): Promise<void> {
  if (process.platform === "win32" && child.pid) {
    await new Promise<void>((resolve) => {
      const killer = spawn("taskkill", ["/pid", String(child.pid), "/T", "/F"], {
        windowsHide: true,
      });
      killer.on("exit", () => resolve());
      killer.on("error", () => {
        try {
          child.kill();
        } catch {
          // ignore
        }
        resolve();
      });
    });
    return;
  }

  await new Promise<void>((resolve) => {
    let settled = false;
    const done = () => {
      if (!settled) {
        settled = true;
        resolve();
      }
    };

    child.once("exit", done);
    try {
      child.kill("SIGTERM");
    } catch {
      done();
      return;
    }

    setTimeout(() => {
      if (!settled) {
        try {
          child.kill("SIGKILL");
        } catch {
          // ignore
        }
        done();
      }
    }, 4000);
  });
}
