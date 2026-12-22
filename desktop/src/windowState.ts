import { BrowserWindow, screen } from "electron";
import fs from "node:fs";
import path from "node:path";

export interface SavedWindowState {
  width: number;
  height: number;
  x?: number;
  y?: number;
  isMaximized?: boolean;
}

const DEFAULT_STATE: SavedWindowState = {
  width: 1440,
  height: 920,
};

export function loadWindowState(userDataDir: string): SavedWindowState {
  const filePath = path.join(userDataDir, "window-state.json");
  try {
    const raw = fs.readFileSync(filePath, "utf-8");
    const parsed = JSON.parse(raw) as Partial<SavedWindowState>;
    const state: SavedWindowState = {
      width: clamp(Number(parsed.width) || DEFAULT_STATE.width, 900, 3840),
      height: clamp(Number(parsed.height) || DEFAULT_STATE.height, 640, 2160),
      isMaximized: Boolean(parsed.isMaximized),
    };
    if (typeof parsed.x === "number" && typeof parsed.y === "number") {
      const visible = screen.getAllDisplays().some((d) => {
        const b = d.workArea;
        return (
          parsed.x! >= b.x - 100 &&
          parsed.x! < b.x + b.width - 100 &&
          parsed.y! >= b.y - 40 &&
          parsed.y! < b.y + b.height - 100
        );
      });
      if (visible) {
        state.x = parsed.x;
        state.y = parsed.y;
      }
    }
    return state;
  } catch {
    return { ...DEFAULT_STATE };
  }
}

export function saveWindowState(userDataDir: string, win: BrowserWindow): void {
  if (win.isDestroyed()) return;
  const bounds = win.getNormalBounds();
  const payload: SavedWindowState = {
    width: bounds.width,
    height: bounds.height,
    x: bounds.x,
    y: bounds.y,
    isMaximized: win.isMaximized(),
  };
  try {
    fs.mkdirSync(userDataDir, { recursive: true });
    fs.writeFileSync(
      path.join(userDataDir, "window-state.json"),
      JSON.stringify(payload, null, 2),
      "utf-8",
    );
  } catch {
    // Non-fatal
  }
}

function clamp(val: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}
