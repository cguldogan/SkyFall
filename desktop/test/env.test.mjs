import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { loadDesktopPrefs, saveDesktopPrefs } from "../dist/desktopPrefs.js";
import { augmentPath, expandHome, isLocalSkyfallOrigin, resolveRuntimePaths } from "../dist/env.js";
import { compareVersions } from "../dist/updater.js";

test("augmentPath adds standard macOS tool directories without duplicates", () => {
  const result = augmentPath("/usr/bin:/opt/homebrew/bin", "darwin", "/Users/alice");
  const parts = result.split(":");
  assert.equal(parts[0], "/usr/bin");
  assert.equal(parts[1], "/opt/homebrew/bin");
  assert.ok(parts.includes("/Users/alice/.local/bin"));
  assert.ok(parts.includes("/usr/local/bin"));
  assert.equal(new Set(parts).size, parts.length);
});

test("resolveRuntimePaths uses uv mode and repo config when unpackaged", () => {
  const desktopDir = "/repo/cua-fleet/desktop";
  const paths = resolveRuntimePaths({
    isPackaged: false,
    resourcesPath: "/unused",
    userDataPath: "/Users/alice/Library/Application Support/SkyFall",
    desktopDir,
    env: {},
    platform: "darwin",
  });

  assert.equal(paths.backendMode, "uv");
  assert.equal(paths.sidecarExecutable, null);
  assert.equal(paths.configPath, path.resolve(desktopDir, "..", "config", "fleet.yaml"));
  assert.equal(paths.uiUrl, "http://127.0.0.1:8490/");
  assert.equal(paths.mcpUrl, "http://127.0.0.1:8490/mcp");
  assert.equal(paths.healthUrl, "http://127.0.0.1:8490/api/v1/health");
});

test("resolveRuntimePaths uses bundled sidecar and userData config when packaged", () => {
  const paths = resolveRuntimePaths({
    isPackaged: true,
    resourcesPath: "/Applications/SkyFall.app/Contents/Resources",
    userDataPath: "/Users/alice/Library/Application Support/SkyFall",
    desktopDir: "/Applications/SkyFall.app/Contents/Resources/app.asar",
    env: { CUA_FLEET_PORT: "9100" },
    platform: "darwin",
  });

  assert.equal(paths.backendMode, "sidecar");
  assert.equal(
    paths.sidecarExecutable,
    "/Applications/SkyFall.app/Contents/Resources/backend/cua-fleet-server",
  );
  assert.equal(paths.configPath, "/Users/alice/Library/Application Support/SkyFall/fleet.yaml");
  assert.equal(paths.port, 9100);
  assert.equal(paths.uiUrl, "http://127.0.0.1:9100/");
});

test("resolveRuntimePaths uses .exe sidecar name on Windows", () => {
  const paths = resolveRuntimePaths({
    isPackaged: true,
    resourcesPath: "C:\\Program Files\\SkyFall\\resources",
    userDataPath: "C:\\Users\\alice\\AppData\\Roaming\\SkyFall",
    desktopDir: "C:\\Program Files\\SkyFall\\resources\\app.asar",
    env: {},
    platform: "win32",
  });

  assert.ok(paths.sidecarExecutable?.endsWith("cua-fleet-server.exe"));
});

test("isLocalSkyfallOrigin restricts permissions to local SkyFall and Vite ports", () => {
  assert.equal(isLocalSkyfallOrigin("http://127.0.0.1:8490/index.html", 8490), true);
  assert.equal(isLocalSkyfallOrigin("http://localhost:8490/", 8490), true);
  assert.equal(isLocalSkyfallOrigin("http://127.0.0.1:5173/", 8490), true);
  assert.equal(isLocalSkyfallOrigin("https://evil.example.com/", 8490), false);
  assert.equal(isLocalSkyfallOrigin("http://127.0.0.1:9999/", 8490), false);
  assert.equal(isLocalSkyfallOrigin("not-a-url", 8490), false);
});

test("expandHome expands tilde prefix", () => {
  assert.equal(expandHome("~/fleet.yaml", "/Users/alice"), "/Users/alice/fleet.yaml");
  assert.equal(expandHome("/etc/fleet.yaml", "/Users/alice"), "/etc/fleet.yaml");
});

test("resolveRuntimePaths honors customConfigPath when env override is unset", () => {
  const paths = resolveRuntimePaths({
    isPackaged: true,
    resourcesPath: "/Applications/SkyFall.app/Contents/Resources",
    userDataPath: "/Users/alice/Library/Application Support/SkyFall",
    desktopDir: "/Applications/SkyFall.app/Contents/Resources/app.asar",
    customConfigPath: "~/Dropbox/skyfall/fleet.yaml",
    env: {},
    platform: "darwin",
  });

  assert.equal(paths.configPath, path.join(os.homedir(), "Dropbox", "skyfall", "fleet.yaml"));
});

test("compareVersions handles semver ordering and prereleases", () => {
  assert.ok(compareVersions("0.2.0", "0.1.9") > 0);
  assert.ok(compareVersions("v1.0.0", "0.9.9") > 0);
  assert.equal(compareVersions("v0.1.0", "0.1.0"), 0);
  assert.ok(compareVersions("0.2.0", "0.2.0-beta.1") > 0);
  assert.ok(compareVersions("0.1.0", "0.1.1") < 0);
});

test("desktopPrefs persists and reloads safely", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "skyfall-prefs-"));
  try {
    const initial = loadDesktopPrefs(tmpDir);
    assert.equal(initial.checkForUpdatesOnStartup, true);
    assert.equal(initial.updateRepo, "cguldogan/SkyFall");

    saveDesktopPrefs(tmpDir, {
      checkForUpdatesOnStartup: false,
      updateRepo: "acme/my-skyfall-fork",
      customConfigPath: "/tmp/custom-fleet.yaml",
    });

    const reloaded = loadDesktopPrefs(tmpDir);
    assert.equal(reloaded.checkForUpdatesOnStartup, false);
    assert.equal(reloaded.updateRepo, "acme/my-skyfall-fork");
    assert.equal(reloaded.customConfigPath, "/tmp/custom-fleet.yaml");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
