import type { KeyValueStore } from "./settings.js";
import { DEFAULT_SKILL_TEXT } from "./skills.js";

/** One editable skill document (SKILL.md) kept on this device; it is only sent to the server when enabled. */
export interface SkillState {
  text: string;
  enabled: boolean;
}

export const DEFAULT_SKILL_STATE: SkillState = { text: DEFAULT_SKILL_TEXT, enabled: true };

const KEY = "da.desktop.skills";

export function parseSkillState(raw: string | null): SkillState {
  try {
    const data: unknown = raw ? JSON.parse(raw) : null;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      const { text, enabled } = data as Record<string, unknown>;
      return {
        text: typeof text === "string" ? text : DEFAULT_SKILL_STATE.text,
        enabled: typeof enabled === "boolean" ? enabled : DEFAULT_SKILL_STATE.enabled,
      };
    }
  } catch {
    // corrupt entry: fall back to the template
  }
  return DEFAULT_SKILL_STATE;
}

export function loadSkillState(store: KeyValueStore | null): SkillState {
  try {
    return parseSkillState(store?.getItem(KEY) ?? null);
  } catch {
    return DEFAULT_SKILL_STATE;
  }
}

export function saveSkillState(store: KeyValueStore | null, state: SkillState): void {
  try {
    store?.setItem(KEY, JSON.stringify(state));
  } catch {
    // storage unavailable: keep in memory only
  }
}
