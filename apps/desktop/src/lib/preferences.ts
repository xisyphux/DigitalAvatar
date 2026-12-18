import type { KeyValueStore } from "./settings.js";
import { isModeId, type ModeId } from "./modes.js";

export interface Preferences {
  mode: ModeId;
  captions: boolean;
  /** Latency / RTT overlay. */
  hud: boolean;
  /** Mirror the local camera thumbnail (selfie view). */
  mirror: boolean;
  /** Sidebar folded to an icon rail. */
  sidebarCollapsed: boolean;
}

export const DEFAULT_PREFERENCES: Preferences = {
  mode: "gesture", captions: true, hud: false, mirror: true, sidebarCollapsed: false,
};

const KEY = "da.desktop.preferences";

/**
 * Tolerates missing or malformed JSON field by field. A saved "vision" mode is restored as
 * "gesture": frame-upload consent is asked again on every launch.
 */
export function parsePreferences(raw: string | null): Preferences {
  let data: Record<string, unknown> = {};
  try {
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) data = parsed as Record<string, unknown>;
  } catch {
    // ignore corrupt preferences
  }
  const bool = (key: keyof Preferences) =>
    typeof data[key] === "boolean" ? (data[key] as boolean) : (DEFAULT_PREFERENCES[key] as boolean);
  const mode = isModeId(data.mode) ? data.mode : DEFAULT_PREFERENCES.mode;
  return {
    mode: mode === "vision" ? "gesture" : mode,
    captions: bool("captions"),
    hud: bool("hud"),
    mirror: bool("mirror"),
    sidebarCollapsed: bool("sidebarCollapsed"),
  };
}

export function loadPreferences(store: KeyValueStore | null): Preferences {
  try {
    return parsePreferences(store?.getItem(KEY) ?? null);
  } catch {
    return DEFAULT_PREFERENCES;
  }
}

export function savePreferences(store: KeyValueStore | null, preferences: Preferences): void {
  try {
    store?.setItem(KEY, JSON.stringify(preferences));
  } catch {
    // storage full / unavailable: keep in memory only
  }
}
