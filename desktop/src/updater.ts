export interface UpdateInfo {
  currentVersion: string;
  latestVersion: string;
  updateAvailable: boolean;
  releaseUrl: string;
  releaseNotes: string;
}

/**
 * Parse and compare semantic versions (e.g. "v0.2.0" vs "0.1.5").
 * Returns >0 if a > b, <0 if a < b, 0 if equal.
 */
export function compareVersions(a: string, b: string): number {
  const parse = (v: string): [number, number, number, string] => {
    const cleaned = v.trim().replace(/^v/i, "");
    const [core, pre = ""] = cleaned.split("-", 2);
    const parts = core.split(".").map((n) => Number.parseInt(n, 10) || 0);
    return [parts[0] || 0, parts[1] || 0, parts[2] || 0, pre];
  };

  const [aMaj, aMin, aPat, aPre] = parse(a);
  const [bMaj, bMin, bPat, bPre] = parse(b);

  if (aMaj !== bMaj) return aMaj - bMaj;
  if (aMin !== bMin) return aMin - bMin;
  if (aPat !== bPat) return aPat - bPat;

  // Release without prerelease suffix > prerelease of same version
  if (!aPre && bPre) return 1;
  if (aPre && !bPre) return -1;
  return aPre.localeCompare(bPre);
}

/**
 * Safe, non-breaking GitHub Releases update check.
 * Never mutates user config or forces unsigned auto-installs.
 */
export async function checkForUpdates(
  currentVersion: string,
  repo: string,
  timeoutMs = 8000,
): Promise<UpdateInfo | null> {
  const cleanRepo = repo.trim().replace(/^\/+|\/+$/g, "");
  if (!cleanRepo.includes("/")) return null;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const resp = await fetch(`https://api.github.com/repos/${cleanRepo}/releases/latest`, {
      headers: {
        Accept: "application/vnd.github+json",
        "User-Agent": `SkyFall-Desktop/${currentVersion}`,
      },
      signal: controller.signal,
    });
    if (!resp.ok) {
      return null;
    }
    const data = (await resp.json()) as {
      tag_name?: string;
      html_url?: string;
      body?: string;
      draft?: boolean;
    };
    if (data.draft || !data.tag_name) return null;
    const latestVersion = data.tag_name.replace(/^v/i, "");
    const updateAvailable = compareVersions(latestVersion, currentVersion) > 0;
    return {
      currentVersion,
      latestVersion,
      updateAvailable,
      releaseUrl: data.html_url || `https://github.com/${cleanRepo}/releases/latest`,
      releaseNotes: (data.body || "").slice(0, 600),
    };
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}
