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

/**
 * Size of the macOS window buttons: macOS 26 draws them at 14 px with a 23 px pitch, older releases at
 * 12 px / 20 px. macOS 26 may report itself as 16.x to apps built with an older SDK.
 */
export function macWindowButtons(api: DesktopApi | null = desktopApi()): "large" | "small" | null {
  if (api?.platform !== "darwin") return null;
  const major = Number.parseInt(api.systemVersion ?? "", 10);
  return Number.isFinite(major) && major >= 16 ? "large" : "small";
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
