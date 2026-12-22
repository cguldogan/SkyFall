import {
  BrowserWindow,
  Menu,
  Notification,
  app,
  dialog,
  globalShortcut,
  ipcMain,
  session,
  shell,
  systemPreferences,
} from "electron";
import fs from "node:fs";
import path from "node:path";

import { BackendManager } from "./backend";
import { DesktopPrefs, loadDesktopPrefs, saveDesktopPrefs } from "./desktopPrefs";
import { isLocalSkyfallOrigin, resolveRuntimePaths } from "./env";
import { StartupStatusPayload } from "./preload";
import { TrayController } from "./tray";
import { checkForUpdates } from "./updater";
import { loadWindowState, saveWindowState } from "./windowState";

app.setName("SkyFall");

const ESTOP_SHORTCUT = process.env.SKYFALL_ESTOP_SHORTCUT || "CommandOrControl+Shift+Escape";
const ESTOP_LABEL = process.platform === "darwin" ? "⌘⇧⎋" : "Ctrl+Shift+Esc";
const SMOKE_TEST = process.env.SKYFALL_SMOKE_TEST === "1";

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
}

const desktopDir = path.resolve(__dirname, "..");
const assetsDir = path.join(desktopDir, "assets");

let mainWindow: BrowserWindow | null = null;
let trayController: TrayController | null = null;
let backend: BackendManager | null = null;
let desktopPrefs: DesktopPrefs = {
  checkForUpdatesOnStartup: true,
  updateRepo: "cguldogan/SkyFall",
};
let isQuitting = false;
let currentStartupStatus: StartupStatusPayload = {
  phase: "starting",
  message: "Starting SkyFall control plane…",
};

function getPaths() {
  return resolveRuntimePaths({
    isPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
    userDataPath: app.getPath("userData"),
    desktopDir,
    customConfigPath: desktopPrefs.customConfigPath,
  });
}

async function chooseConfigFile(): Promise<void> {
  const result = await dialog.showOpenDialog({
    title: "Select SkyFall Configuration (fleet.yaml)",
    properties: ["openFile"],
    filters: [{ name: "YAML Configuration", extensions: ["yaml", "yml"] }],
  });
  if (result.canceled || result.filePaths.length === 0) return;

  const chosen = result.filePaths[0];
  desktopPrefs = { ...desktopPrefs, customConfigPath: chosen };
  saveDesktopPrefs(app.getPath("userData"), desktopPrefs);

  // Recreate backend manager pointing at the new config path and restart cleanly
  if (backend) {
    await backend.stop();
  }
  const paths = getPaths();
  backend = new BackendManager(paths, app.getPath("logs"), () => {
    trayController?.refreshMenu();
  });
  await startBackendAndLoadUi(true);
}

async function runUpdateCheck(interactive: boolean): Promise<void> {
  const repo = process.env.SKYFALL_UPDATE_REPO || desktopPrefs.updateRepo;
  const info = await checkForUpdates(app.getVersion(), repo);
  trayController?.setAvailableUpdate(info);

  if (info && info.updateAvailable) {
    if (interactive) {
      const choice = await dialog.showMessageBox({
        type: "info",
        title: "SkyFall Update Available",
        message: `SkyFall v${info.latestVersion} is available (you have v${info.currentVersion}).`,
        detail:
          "Your fleet.yaml configuration is stored separately in your user data folder and will be preserved automatically.\n\n" +
          (info.releaseNotes || ""),
        buttons: ["Download Release", "Later"],
        defaultId: 0,
      });
      if (choice.response === 0) {
        void shell.openExternal(info.releaseUrl);
      }
    } else if (Notification.isSupported()) {
      const n = new Notification({
        title: `SkyFall v${info.latestVersion} Available`,
        body: "Click to view release notes and download. Your config stays untouched.",
      });
      n.on("click", () => {
        void shell.openExternal(info.releaseUrl);
      });
      n.show();
    }
  } else if (interactive) {
    await dialog.showMessageBox({
      type: "info",
      title: "SkyFall Updates",
      message: info
        ? `SkyFall v${info.currentVersion} is up to date.`
        : `No published updates found for ${repo} (current: v${app.getVersion()}).`,
      buttons: ["OK"],
    });
  }
}

function sendStartupStatus(payload: StartupStatusPayload): void {
  currentStartupStatus = payload;
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("skyfall:startup-status", payload);
  }
}

function showWindow(): void {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createMainWindow();
  }
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function openConfigFile(): void {
  const paths = getPaths();
  if (fs.existsSync(paths.configPath)) {
    void shell.openPath(paths.configPath);
  } else {
    fs.mkdirSync(path.dirname(paths.configPath), { recursive: true });
    void shell.openPath(path.dirname(paths.configPath));
  }
}

function openBackendLogs(): void {
  if (!backend) return;
  const logFile = backend.getLogFilePath();
  if (fs.existsSync(logFile)) {
    void shell.openPath(logFile);
  } else {
    void shell.openPath(path.dirname(logFile));
  }
}

async function triggerEmergencyStop(): Promise<void> {
  if (!backend) return;
  try {
    const res = await backend.triggerEmergencyStop();
    const body = `Cancelled ${res.cancelled_tasks} task(s), ${res.cancelled_approvals} approval(s), ${res.cancelled_questions} question(s).`;
    if (Notification.isSupported()) {
      new Notification({ title: "SkyFall Emergency Stop", body }).show();
    }
    trayController?.refreshMenu();
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (Notification.isSupported()) {
      new Notification({
        title: "SkyFall Emergency Stop Failed",
        body: msg,
      }).show();
    }
  }
}

function setupPermissions(port: number): void {
  const allowed = new Set([
    "media",
    "microphone",
    "clipboard-read",
    "clipboard-sanitized-write",
    "notifications",
  ]);

  session.defaultSession.setPermissionCheckHandler((_wc, permission, requestingOrigin) => {
    if (!allowed.has(permission)) return false;
    return isLocalSkyfallOrigin(requestingOrigin, port);
  });

  session.defaultSession.setPermissionRequestHandler(
    async (_wc, permission, callback, details) => {
      const origin = details.requestingUrl || "";
      if (!allowed.has(permission) || !isLocalSkyfallOrigin(origin, port)) {
        callback(false);
        return;
      }
      if (permission === "media" && process.platform === "darwin") {
        try {
          const granted = await systemPreferences.askForMediaAccess("microphone");
          callback(granted);
          return;
        } catch {
          callback(false);
          return;
        }
      }
      callback(true);
    },
  );
}

function createAppMenu(paths: ReturnType<typeof getPaths>): void {
  const isMac = process.platform === "darwin";
  const template: Electron.MenuItemConstructorOptions[] = [
    ...(isMac
      ? [
          {
            label: app.name,
            submenu: [
              { role: "about" as const },
              {
                label: "Check for Updates…",
                click: () => {
                  void runUpdateCheck(true);
                },
              },
              { type: "separator" as const },
              { label: "Open Config (fleet.yaml)", click: () => openConfigFile() },
              {
                label: "Choose Config File…",
                click: () => {
                  void chooseConfigFile();
                },
              },
              { label: "Open Backend Logs", click: () => openBackendLogs() },
              { type: "separator" as const },
              { role: "hide" as const },
              { role: "hideOthers" as const },
              { role: "unhide" as const },
              { type: "separator" as const },
              {
                label: "Quit SkyFall",
                accelerator: "Command+Q",
                click: () => quitApp(),
              },
            ],
          },
        ]
      : []),
    {
      label: "Fleet",
      submenu: [
        {
          label: "Emergency Stop",
          accelerator: ESTOP_SHORTCUT,
          click: () => {
            void triggerEmergencyStop();
          },
        },
        { type: "separator" },
        {
          label: "Restart Backend",
          click: () => {
            void startBackendAndLoadUi(true);
          },
        },
        {
          label: "Open in Default Browser",
          click: () => {
            void shell.openExternal(paths.uiUrl);
          },
        },
        { label: "Open Config (fleet.yaml)", click: () => openConfigFile() },
        {
          label: "Choose Config File…",
          click: () => {
            void chooseConfigFile();
          },
        },
        { label: "Open Backend Logs", click: () => openBackendLogs() },
        {
          label: "Check for Updates…",
          click: () => {
            void runUpdateCheck(true);
          },
        },
        ...(isMac
          ? []
          : [
              { type: "separator" as const },
              { label: "Quit SkyFall", accelerator: "Ctrl+Q", click: () => quitApp() },
            ]),
      ],
    },
    { role: "editMenu" },
    { role: "viewMenu" },
    { role: "windowMenu" },
  ];

  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function createMainWindow(): BrowserWindow {
  const paths = getPaths();
  const saved = loadWindowState(app.getPath("userData"));
  const iconPath = path.join(assetsDir, "icon.png");

  const win = new BrowserWindow({
    width: saved.width,
    height: saved.height,
    x: saved.x,
    y: saved.y,
    minWidth: 960,
    minHeight: 640,
    title: "SkyFall",
    backgroundColor: "#090d14",
    icon: fs.existsSync(iconPath) ? iconPath : undefined,
    show: !SMOKE_TEST,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  if (saved.isMaximized && !SMOKE_TEST) {
    win.maximize();
  }

  // Open external links in the user's default browser
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (!isLocalSkyfallOrigin(url, paths.port)) {
      void shell.openExternal(url);
      return { action: "deny" };
    }
    return { action: "allow" };
  });

  win.webContents.on("will-navigate", (event, url) => {
    if (!url.startsWith("file://") && !isLocalSkyfallOrigin(url, paths.port)) {
      event.preventDefault();
      void shell.openExternal(url);
    }
  });

  // Hide to tray on close so MCP & running tasks keep working in the background
  win.on("close", (event) => {
    saveWindowState(app.getPath("userData"), win);
    if (!isQuitting && !SMOKE_TEST) {
      event.preventDefault();
      win.hide();
    }
  });

  win.on("closed", () => {
    if (mainWindow === win) {
      mainWindow = null;
    }
  });

  mainWindow = win;
  return win;
}

async function startBackendAndLoadUi(isRestart = false): Promise<void> {
  if (!backend) return;
  const paths = getPaths();
  const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : createMainWindow();

  const splashPath = path.join(assetsDir, "splash.html");
  sendStartupStatus({
    phase: "starting",
    message: isRestart ? "Restarting SkyFall control plane…" : "Starting SkyFall control plane…",
  });
  await win.loadFile(splashPath);

  try {
    const health = isRestart ? await backend.restart() : await backend.start();
    trayController?.refreshMenu();
    await win.loadURL(paths.uiUrl);
    void trayController?.pollHealth();

    if (SMOKE_TEST) {
      const title = await win.webContents.getTitle();
      process.stdout.write(
        JSON.stringify({
          smoke_ok: true,
          title,
          url: win.webContents.getURL(),
          mode: paths.backendMode,
          configPath: paths.configPath,
          attachedExternal: backend.isAttachedExternal(),
          health,
        }) + "\n",
      );
      quitApp();
    }
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    sendStartupStatus({
      phase: "error",
      message: "SkyFall backend failed to start",
      detail,
    });
    trayController?.refreshMenu();
    if (SMOKE_TEST) {
      process.stderr.write(`SMOKE_TEST_FAILED: ${detail}\n`);
      isQuitting = true;
      await backend.stop();
      app.exit(1);
    }
  }
}

function quitApp(): void {
  isQuitting = true;
  app.quit();
}

function registerIpcHandlers(): void {
  ipcMain.handle("skyfall:emergency-stop", async () => {
    if (!backend) throw new Error("Backend not initialized");
    return backend.triggerEmergencyStop();
  });
  ipcMain.handle("skyfall:open-config", () => openConfigFile());
  ipcMain.handle("skyfall:open-logs", () => openBackendLogs());
  ipcMain.handle("skyfall:get-startup-status", () => currentStartupStatus);
  ipcMain.handle("skyfall:retry-startup", async () => {
    await startBackendAndLoadUi(true);
  });
}

if (gotSingleInstanceLock) {
  app.on("second-instance", () => {
    showWindow();
  });

  app.whenReady().then(async () => {
    desktopPrefs = loadDesktopPrefs(app.getPath("userData"));
    const paths = getPaths();
    setupPermissions(paths.port);
    createAppMenu(paths);
    registerIpcHandlers();

    backend = new BackendManager(paths, app.getPath("logs"), () => {
      trayController?.refreshMenu();
    });

    trayController = new TrayController(assetsDir, paths, backend, {
      showWindow,
      isWindowFocused: () => Boolean(mainWindow && !mainWindow.isDestroyed() && mainWindow.isFocused()),
      triggerEmergencyStop,
      restartBackend: () => startBackendAndLoadUi(true),
      openConfig: openConfigFile,
      chooseConfigFile,
      openLogs: openBackendLogs,
      checkForUpdates: () => runUpdateCheck(true),
      getCheckUpdatesOnStartup: () => desktopPrefs.checkForUpdatesOnStartup,
      setCheckUpdatesOnStartup: (enabled: boolean) => {
        desktopPrefs = { ...desktopPrefs, checkForUpdatesOnStartup: enabled };
        saveDesktopPrefs(app.getPath("userData"), desktopPrefs);
        trayController?.refreshMenu();
      },
      quitApp,
      estopShortcutLabel: ESTOP_LABEL,
    });
    trayController.init();

    const registered = globalShortcut.register(ESTOP_SHORTCUT, () => {
      void triggerEmergencyStop();
    });
    if (!registered) {
      console.warn(`Could not register global Emergency Stop shortcut: ${ESTOP_SHORTCUT}`);
    }

    createMainWindow();
    await startBackendAndLoadUi(false);

    if (!SMOKE_TEST && desktopPrefs.checkForUpdatesOnStartup) {
      setTimeout(() => {
        void runUpdateCheck(false);
      }, 6000);
    }
  });

  app.on("activate", () => {
    showWindow();
  });

  // Keep running in the tray when all windows are closed
  app.on("window-all-closed", () => {
    if (isQuitting) {
      app.quit();
    }
  });

  app.on("before-quit", (event) => {
    if (!isQuitting) {
      isQuitting = true;
    }
    if (backend && backend.getState() !== "stopped") {
      event.preventDefault();
      globalShortcut.unregisterAll();
      trayController?.destroy();
      void backend.stop().finally(() => {
        app.exit(0);
      });
    }
  });

  app.on("will-quit", () => {
    globalShortcut.unregisterAll();
    trayController?.destroy();
  });
}
