import { Menu, Notification, Tray, app, clipboard, nativeImage, shell } from "electron";
import fs from "node:fs";
import path from "node:path";

import { BackendManager, HealthSnapshot } from "./backend";
import { RuntimePaths } from "./env";
import { UpdateInfo } from "./updater";

export interface TrayActions {
  showWindow: () => void;
  isWindowFocused: () => boolean;
  triggerEmergencyStop: () => Promise<void>;
  restartBackend: () => Promise<void>;
  openConfig: () => void;
  chooseConfigFile: () => Promise<void>;
  openLogs: () => void;
  checkForUpdates: () => Promise<void>;
  getCheckUpdatesOnStartup: () => boolean;
  setCheckUpdatesOnStartup: (enabled: boolean) => void;
  quitApp: () => void;
  estopShortcutLabel: string;
}

export class TrayController {
  private tray: Tray | null = null;
  private pollTimer: NodeJS.Timeout | null = null;
  private lastPendingApprovals = 0;
  private lastHealth: HealthSnapshot | null = null;
  private availableUpdate: UpdateInfo | null = null;

  constructor(
    private readonly assetsDir: string,
    private readonly paths: RuntimePaths,
    private readonly backend: BackendManager,
    private readonly actions: TrayActions,
  ) {}

  init(): void {
    const icon = this.loadTrayIcon();
    this.tray = new Tray(icon);
    this.tray.setToolTip("SkyFall Control Plane");

    if (process.platform !== "darwin") {
      this.tray.on("click", () => this.actions.showWindow());
    }

    this.refreshMenu();
    this.pollTimer = setInterval(() => {
      void this.pollHealth();
    }, 5000);
  }

  destroy(): void {
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    this.tray?.destroy();
    this.tray = null;
  }

  async pollHealth(): Promise<void> {
    const health = await this.backend.fetchHealth(2000);
    this.lastHealth = health;

    const pending = health?.pending_approvals ?? 0;
    if (pending > this.lastPendingApprovals && !this.actions.isWindowFocused()) {
      this.notifyApprovalPending(pending);
    }
    this.lastPendingApprovals = pending;

    if (this.tray && process.platform === "darwin") {
      this.tray.setTitle(pending > 0 ? ` ${pending}` : "");
    }
    this.refreshMenu();
  }

  setAvailableUpdate(update: UpdateInfo | null): void {
    this.availableUpdate = update && update.updateAvailable ? update : null;
    this.refreshMenu();
  }

  refreshMenu(): void {
    if (!this.tray) return;

    const state = this.backend.getState();
    const pending = this.lastHealth?.pending_approvals ?? 0;
    const machines = this.lastHealth?.machines_count;

    let statusLabel = "Status: Stopped";
    if (state === "starting") statusLabel = "Status: Starting backend…";
    else if (state === "error") statusLabel = "Status: Backend Error";
    else if (state === "running") {
      const suffix = this.backend.isAttachedExternal() ? " (external)" : "";
      const machinePart = typeof machines === "number" ? ` · ${machines} machines` : "";
      statusLabel = `Status: Running :${this.paths.port}${machinePart}${suffix}`;
    }

    this.tray.setToolTip(
      pending > 0
        ? `SkyFall — ${pending} pending approval${pending === 1 ? "" : "s"}`
        : `SkyFall — ${statusLabel.replace("Status: ", "")}`,
    );

    const loginSettings = app.getLoginItemSettings();

    const menuTemplate: Electron.MenuItemConstructorOptions[] = [
      {
        label: "Open SkyFall",
        click: () => this.actions.showWindow(),
      },
      {
        label: statusLabel,
        enabled: false,
      },
    ];

    if (pending > 0) {
      menuTemplate.push({
        label: `Pending Approvals: ${pending} (Click to review)`,
        click: () => this.actions.showWindow(),
      });
    }

    menuTemplate.push(
      { type: "separator" },
      {
        label: `Emergency Stop (${this.actions.estopShortcutLabel})`,
        enabled: state === "running",
        click: () => {
          void this.actions.triggerEmergencyStop();
        },
      },
      { type: "separator" },
      {
        label: `Copy MCP URL (${this.paths.mcpUrl})`,
        click: () => {
          clipboard.writeText(this.paths.mcpUrl);
          if (Notification.isSupported()) {
            new Notification({
              title: "SkyFall",
              body: `Copied ${this.paths.mcpUrl}`,
            }).show();
          }
        },
      },
      {
        label: "Open in Default Browser",
        enabled: state === "running",
        click: () => {
          void shell.openExternal(this.paths.uiUrl);
        },
      },
      {
        label: "Open Config (fleet.yaml)",
        click: () => this.actions.openConfig(),
      },
      {
        label: "Choose Config File…",
        click: () => {
          void this.actions.chooseConfigFile();
        },
      },
      {
        label: "Open Backend Logs",
        click: () => this.actions.openLogs(),
      },
      {
        label: "Restart Backend",
        enabled: !this.backend.isAttachedExternal(),
        click: () => {
          void this.actions.restartBackend();
        },
      },
      { type: "separator" },
      ...(this.availableUpdate
        ? [
            {
              label: `Download Update v${this.availableUpdate.latestVersion}…`,
              click: () => {
                if (this.availableUpdate) {
                  void shell.openExternal(this.availableUpdate.releaseUrl);
                }
              },
            },
          ]
        : [
            {
              label: `Check for Updates… (v${app.getVersion()})`,
              click: () => {
                void this.actions.checkForUpdates();
              },
            },
          ]),
      {
        label: "Auto-check Updates on Launch",
        type: "checkbox",
        checked: this.actions.getCheckUpdatesOnStartup(),
        click: (item) => {
          this.actions.setCheckUpdatesOnStartup(item.checked);
        },
      },
      {
        label: "Launch at Login",
        type: "checkbox",
        checked: Boolean(loginSettings.openAtLogin),
        click: (item) => {
          app.setLoginItemSettings({ openAtLogin: item.checked });
        },
      },
      {
        label: "Quit SkyFall",
        click: () => this.actions.quitApp(),
      },
    );

    this.tray.setContextMenu(Menu.buildFromTemplate(menuTemplate));
  }

  private loadTrayIcon(): Electron.NativeImage {
    if (process.platform === "darwin") {
      const tplPath = path.join(this.assetsDir, "trayTemplate.png");
      if (fs.existsSync(tplPath)) {
        const img = nativeImage.createFromPath(tplPath);
        img.setTemplateImage(true);
        return img;
      }
    }
    const colorPath = path.join(this.assetsDir, "tray-color.png");
    if (fs.existsSync(colorPath)) {
      return nativeImage.createFromPath(colorPath);
    }
    return nativeImage.createEmpty();
  }

  private notifyApprovalPending(count: number): void {
    if (!Notification.isSupported()) return;
    const n = new Notification({
      title: "SkyFall Approval Required",
      body:
        count === 1
          ? "1 agent action is waiting for your approval."
          : `${count} agent actions are waiting for your approval.`,
    });
    n.on("click", () => this.actions.showWindow());
    n.show();
  }
}
