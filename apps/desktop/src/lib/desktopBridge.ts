import type { DesktopApi } from "../../electron/api.js";

declare global {
  interface Window {
    /** Injected by the Electron preload script; absent in a plain browser (`npm run dev`). */
    readonly daDesktop?: DesktopApi;
  }
}

export type Shell = "electron" | "web";
/** Drives window-chrome padding (macOS traffic lights vs. Windows/Linux caption buttons). */
export type UiPlatform = "macos" | "windows" | "linux" | "web";

export function desktopApi(): DesktopApi | null {
  return typeof window !== "undefined" && window.daDesktop?.shell === "electron" ? window.daDesktop : null;
}

export function currentShell(api: DesktopApi | null = desktopApi()): Shell {
  return api ? "electron" : "web";
}

export function uiPlatform(api: DesktopApi | null = desktopApi()): UiPlatform {
  switch (api?.platform) {
    case "darwin":
      return "macos";
    case "win32":
      return "windows";
    case "linux":
      return "linux";
    default:
      return "web";
  }
}
