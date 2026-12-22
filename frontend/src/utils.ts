import type { MachineInfo } from "./types";

export interface WindowItem {
  pid: number;
  window_id: string;
  title?: string;
  app?: string;
  off_screen?: boolean;
}

export interface SessionSummary {
  session_key: string;
  turns: number;
  messages_count: number;
  prompt_tokens: number;
  completion_tokens: number;
  context_window: number;
  usage_pct: number;
  compactions: number;
}

export function readStoredBool(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    if (raw === "1" || raw === "true") return true;
    if (raw === "0" || raw === "false") return false;
  } catch {
    // ignore storage errors
  }
  return fallback;
}

export function writeStoredBool(key: string, value: boolean): void {
  try {
    localStorage.setItem(key, value ? "1" : "0");
  } catch {
    // ignore storage errors
  }
}

export function readStoredString(key: string, fallback: string): string {
  try {
    const raw = localStorage.getItem(key);
    if (raw !== null) return raw;
  } catch {
    // ignore storage errors
  }
  return fallback;
}

export function writeStoredString(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // ignore storage errors
  }
}

export function formatContext(tokens: number): string {
  if (tokens >= 1_000_000) {
    return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 === 0 ? 0 : 1)}M`;
  }
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K`;
  return String(tokens);
}

export function osLabel(os: string): string {
  if (os === "macos") return "macOS";
  if (os === "windows") return "Windows";
  return "Linux";
}

export function tierBadge(tier: number): { label: string; cls: string } {
  if (tier === 2) return { label: "T2 SENSITIVE", cls: "badge-tier2" };
  if (tier === 3) return { label: "T3 SANDBOX", cls: "badge-tier3" };
  return { label: "T1 FULL", cls: "badge-tier1" };
}

export function buildMachineSetupPrompt(m: MachineInfo): string {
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
    return `Set up this Mac (${m.id}) as a Tailscale-only Tier 1 Cua host (no cua.ai account or cloud relay) so our SkyFall controller can drive it and stream its desktop:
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
  return `Set up this Linux machine (${m.id}) as a Tailscale-only Tier 1 Cua host (no cua.ai account or cloud relay) so our SkyFall controller can drive it and stream its desktop:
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

// Pre-compiled static PII patterns (allocated once at module load)
const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g;
const TS_NET_RE = /\b[a-zA-Z0-9-]+\.[a-zA-Z0-9-]+\.ts\.net\b/gi;
const IPV4_RE = /\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b/g;
const MAC_USER_RE = /\/Users\/[^/\s"'`]+/g;
const LINUX_USER_RE = /\/home\/[^/\s"'`]+/g;
const WIN_USER_RE = /[A-Za-z]:\\Users\\[^\\\s"'`]+/g;
const BEARER_RE = /Bearer\s+[A-Za-z0-9._~+/=-]{12,}/gi;

export function buildSensitiveTermsRegex(terms: string[]): RegExp | null {
  const unique = Array.from(new Set(terms.filter((t) => t.length >= 3)));
  if (unique.length === 0) return null;
  // Sort longest first so longer hostnames match before shared prefixes
  unique.sort((a, b) => b.length - a.length);
  return new RegExp(unique.map(escapeRegExp).join("|"), "gi");
}

export function redactPII(
  text: string,
  enabled: boolean,
  machineAliases: Map<string, string>,
  sensitiveRegex: RegExp | null
): string {
  if (!enabled || !text) return text;
  let out = text
    .replace(EMAIL_RE, "[redacted-email]")
    .replace(TS_NET_RE, "[redacted.ts.net]")
    .replace(IPV4_RE, "[redacted-ip]")
    .replace(MAC_USER_RE, "/Users/[redacted]")
    .replace(LINUX_USER_RE, "/home/[redacted]")
    .replace(WIN_USER_RE, "C:\\Users\\[redacted]")
    .replace(BEARER_RE, "Bearer [redacted-token]");
  if (sensitiveRegex) {
    out = out.replace(
      sensitiveRegex,
      (match) => machineAliases.get(match.toLowerCase()) || "[redacted-host]"
    );
  }
  return out;
}
