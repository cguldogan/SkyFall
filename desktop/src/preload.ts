import { contextBridge, ipcRenderer } from "electron";

export interface StartupStatusPayload {
  phase: "starting" | "error";
  message: string;
  detail?: string;
}

contextBridge.exposeInMainWorld("skyfallDesktop", {
  isDesktop: true,
  platform: process.platform,
  triggerEmergencyStop: () => ipcRenderer.invoke("skyfall:emergency-stop"),
  openConfig: () => ipcRenderer.invoke("skyfall:open-config"),
  openLogs: () => ipcRenderer.invoke("skyfall:open-logs"),
  retryStartup: () => ipcRenderer.invoke("skyfall:retry-startup"),
  getStartupStatus: () => ipcRenderer.invoke("skyfall:get-startup-status"),
  onStartupStatus: (cb: (payload: StartupStatusPayload) => void) => {
    const listener = (_event: Electron.IpcRendererEvent, payload: StartupStatusPayload) =>
      cb(payload);
    ipcRenderer.on("skyfall:startup-status", listener);
    return () => ipcRenderer.removeListener("skyfall:startup-status", listener);
  },
});
