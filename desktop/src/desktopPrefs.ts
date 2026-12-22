import fs from "node:fs";
import path from "node:path";

export interface DesktopPrefs {
  checkForUpdatesOnStartup: boolean;
  updateRepo: string;
  customConfigPath?: string;
}

const DEFAULT_PREFS: DesktopPrefs = {
  checkForUpdatesOnStartup: true,
  updateRepo: "cguldogan/SkyFall",
};

export function loadDesktopPrefs(userDataDir: string): DesktopPrefs {
  const filePath = path.join(userDataDir, "desktop-prefs.json");
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf-8")) as Partial<DesktopPrefs>;
    return {
      checkForUpdatesOnStartup:
        typeof parsed.checkForUpdatesOnStartup === "boolean"
          ? parsed.checkForUpdatesOnStartup
          : DEFAULT_PREFS.checkForUpdatesOnStartup,
      updateRepo:
        typeof parsed.updateRepo === "string" && parsed.updateRepo.includes("/")
          ? parsed.updateRepo.trim()
          : DEFAULT_PREFS.updateRepo,
      customConfigPath:
        typeof parsed.customConfigPath === "string" && parsed.customConfigPath.trim()
          ? parsed.customConfigPath.trim()
          : undefined,
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function saveDesktopPrefs(userDataDir: string, prefs: DesktopPrefs): void {
  fs.mkdirSync(userDataDir, { recursive: true });
  const filePath = path.join(userDataDir, "desktop-prefs.json");
  const tmpPath = path.join(userDataDir, ".desktop-prefs.json.tmp");
  fs.writeFileSync(tmpPath, JSON.stringify(prefs, null, 2), "utf-8");
  fs.renameSync(tmpPath, filePath);
}
