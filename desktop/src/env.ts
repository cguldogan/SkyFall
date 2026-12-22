import os from "node:os";
import path from "node:path";

export interface RuntimePaths {
  host: string;
  port: number;
  configPath: string;
  uiUrl: string;
  apiBaseUrl: string;
  mcpUrl: string;
  healthUrl: string;
  backendMode: "sidecar" | "uv";
  sidecarExecutable: string | null;
  repoRoot: string;
  devUiUrl: string | null;
}

export interface ResolveRuntimeOptions {
  isPackaged: boolean;
  resourcesPath: string;
  userDataPath: string;
  desktopDir: string;
  customConfigPath?: string;
  env?: NodeJS.ProcessEnv;
  platform?: NodeJS.Platform;
}

/**
 * Augment PATH on macOS/Linux so GUI-launched .app bundles can find Homebrew,
 * ~/.local/bin (uv, cua-driver), ffmpeg, whisper-cli, tailscale, etc.
 */
export function augmentPath(
  currentPath: string | undefined,
  platform: NodeJS.Platform = process.platform,
  homeDir: string = os.homedir(),
): string {
  const sep = platform === "win32" ? ";" : ":";
  const existing = (currentPath ?? "").split(sep).filter(Boolean);
  if (platform === "win32") {
    const extras = [
      path.join(homeDir, ".local", "bin"),
      path.join(homeDir, ".cargo", "bin"),
    ];
    return Array.from(new Set([...existing, ...extras])).join(sep);
  }

  const extras = [
    path.join(homeDir, ".local", "bin"),
    path.join(homeDir, ".cargo", "bin"),
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "/usr/bin",
    "/bin",
    "/usr/sbin",
    "/sbin",
  ];
  return Array.from(new Set([...existing, ...extras])).join(sep);
}

export function resolveRuntimePaths(opts: ResolveRuntimeOptions): RuntimePaths {
  const env = opts.env ?? process.env;
  const platform = opts.platform ?? process.platform;
  const host = (env.CUA_FLEET_HOST || "127.0.0.1").trim();
  const parsedPort = Number.parseInt(env.CUA_FLEET_PORT || "8490", 10);
  const port = Number.isFinite(parsedPort) && parsedPort > 0 && parsedPort <= 65535 ? parsedPort : 8490;
  const repoRoot = path.resolve(opts.desktopDir, "..");

  const defaultConfigPath = opts.isPackaged
    ? path.join(opts.userDataPath, "fleet.yaml")
    : path.join(repoRoot, "config", "fleet.yaml");
  const configPath = env.CUA_FLEET_CONFIG
    ? expandHome(env.CUA_FLEET_CONFIG)
    : opts.customConfigPath
      ? expandHome(opts.customConfigPath)
      : defaultConfigPath;

  const sidecarName = platform === "win32" ? "cua-fleet-server.exe" : "cua-fleet-server";
  const sidecarExecutable = opts.isPackaged
    ? path.join(opts.resourcesPath, "backend", sidecarName)
    : null;

  const apiBaseUrl = `http://${host}:${port}`;
  const devUiUrl =
    !opts.isPackaged && env.SKYFALL_DEV_UI === "1"
      ? (env.SKYFALL_DEV_UI_URL || "http://127.0.0.1:5173").replace(/\/+$/, "")
      : null;

  return {
    host,
    port,
    configPath,
    uiUrl: devUiUrl || `${apiBaseUrl}/`,
    apiBaseUrl,
    mcpUrl: `${apiBaseUrl}/mcp`,
    healthUrl: `${apiBaseUrl}/api/v1/health`,
    backendMode: opts.isPackaged ? "sidecar" : "uv",
    sidecarExecutable,
    repoRoot,
    devUiUrl,
  };
}

export function expandHome(input: string, homeDir: string = os.homedir()): string {
  if (input === "~") return homeDir;
  if (input.startsWith("~/") || input.startsWith("~\\")) {
    return path.join(homeDir, input.slice(2));
  }
  return input;
}

/**
 * Only auto-grant sensitive browser permissions (mic, clipboard, notifications)
 * for SkyFall's own local loopback origin (and Vite dev server if active).
 */
export function isLocalSkyfallOrigin(urlStr: string, port: number): boolean {
  try {
    const parsed = new URL(urlStr);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return false;
    }
    const isLoopback = parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost";
    if (!isLoopback) return false;
    const effectivePort = parsed.port || (parsed.protocol === "https:" ? "443" : "80");
    return effectivePort === String(port) || effectivePort === "5173";
  } catch {
    return false;
  }
}
