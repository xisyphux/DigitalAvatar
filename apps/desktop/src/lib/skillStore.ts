import type { DesktopSkillsApi, SkillFile } from "../../electron/api.js";
import type { KeyValueStore } from "./settings.js";
import { DEFAULT_SKILL_TEXT, parseSkill } from "./skills.js";

/**
 * The user's skill library, saved like Codex skills: one `SKILL.md` per skill, keyed by its front-matter
 * `name`, each switched on or off on its own. Enabled skills go to the server with every call.
 */

export type SkillEntry = SkillFile;

/** `da_protocol.models.MAX_SKILLS`: the server accepts at most this many enabled skills. */
export const MAX_ENABLED_SKILLS = 8;

export const NEW_SKILL_TEXT = `---
name: new-skill
description: 说明什么时候使用这个技能
---
# 技能标题

写下数字人使用这个技能时要遵守的步骤和要求。
`;

export function sortSkills(skills: readonly SkillEntry[]): SkillEntry[] {
  return [...skills].sort((a, b) => a.name.localeCompare(b.name));
}

export type SkillSaveCheck = { ok: true; name: string } | { ok: false; error: string };

/** A draft can be saved when it parses and its name is not taken by another skill. */
export function checkSkillSave(skills: readonly SkillEntry[], text: string, originalName: string | null): SkillSaveCheck {
  const parsed = parseSkill(text);
  if (!parsed.ok) return { ok: false, error: parsed.error };
  const { name } = parsed.skill;
  if (name !== originalName && skills.some((s) => s.name === name)) return { ok: false, error: `已有名为「${name}」的技能` };
  return { ok: true, name };
}

export function enabledSkills(skills: readonly SkillEntry[]): SkillEntry[] {
  return sortSkills(skills).filter((s) => s.enabled && parseSkill(s.text).ok).slice(0, MAX_ENABLED_SKILLS);
}

/** Texts sent with `skill.sync`; the PPT presenter only reads decks written in these. */
export function enabledSkillTexts(skills: readonly SkillEntry[]): string[] {
  return enabledSkills(skills).map((s) => s.text);
}

export function canEnableSkill(skills: readonly SkillEntry[], name: string): boolean {
  return skills.filter((s) => s.enabled && s.name !== name).length < MAX_ENABLED_SKILLS;
}

/** Previous builds kept a single skill under this key. */
const LEGACY_KEY = "da.desktop.skills";
const SEEDED_KEY = "da.desktop.skills.seeded";
const LIBRARY_KEY = "da.desktop.skillLibrary";

export function parseLegacySkill(raw: string | null): { text: string; enabled: boolean } | null {
  try {
    const data: unknown = raw ? JSON.parse(raw) : null;
    if (data && typeof data === "object" && !Array.isArray(data)) {
      const { text, enabled } = data as Record<string, unknown>;
      if (typeof text === "string") return { text, enabled: enabled !== false };
    }
  } catch {
    // corrupt entry: nothing to migrate
  }
  return null;
}

export interface SkillRepository {
  /** Where skills are kept, shown to the user (a folder in the desktop app). */
  readonly location: string;
  list(): Promise<SkillEntry[]>;
  save(name: string, text: string, previousName: string | null): Promise<SkillEntry>;
  remove(name: string): Promise<void>;
  setEnabled(name: string, enabled: boolean): Promise<void>;
  reveal?: () => Promise<void>;
}

/** Desktop app: skill folders under `<userData>/skills`, read and written by the main process. */
export async function desktopSkillRepository(api: DesktopSkillsApi): Promise<{ repository: SkillRepository; skills: SkillEntry[] }> {
  const { location, skills } = await api.list();
  const repository: SkillRepository = {
    location,
    list: async () => (await api.list()).skills,
    save: (name, text, previousName) => api.save(name, text, previousName),
    remove: (name) => api.remove(name),
    setEnabled: (name, enabled) => api.setEnabled(name, enabled),
    reveal: () => api.reveal(),
  };
  return { repository, skills };
}

/** Browser builds (`npm run dev`): the same library in localStorage. */
export function localSkillRepository(store: KeyValueStore | null, now: () => number = Date.now): SkillRepository {
  let memory: SkillEntry[] = [];
  const read = (): SkillEntry[] => {
    try {
      const data: unknown = JSON.parse(store?.getItem(LIBRARY_KEY) ?? "null");
      if (!Array.isArray(data)) return memory;
      return data.filter((s): s is SkillEntry => {
        const e = s as Partial<SkillEntry> | null;
        return typeof e?.name === "string" && typeof e.text === "string" && typeof e.enabled === "boolean"
          && typeof e.updatedAtMs === "number";
      });
    } catch {
      return memory;
    }
  };
  const write = (skills: SkillEntry[]) => {
    memory = sortSkills(skills);
    try {
      store?.setItem(LIBRARY_KEY, JSON.stringify(memory));
    } catch {
      // storage full / unavailable: keep in memory only
    }
  };
  return {
    location: "浏览器 localStorage（开发模式）",
    list: async () => sortSkills(read()),
    async save(name, text, previousName) {
      const skills = read();
      if (name !== previousName && skills.some((s) => s.name === name)) throw new Error(`已有名为「${name}」的技能`);
      const previous = skills.find((s) => s.name === (previousName ?? name));
      const saved: SkillEntry = { name, text, enabled: previous?.enabled ?? true, updatedAtMs: now() };
      write([...skills.filter((s) => s.name !== name && s.name !== previousName), saved]);
      return saved;
    },
    async remove(name) {
      write(read().filter((s) => s.name !== name));
    },
    async setEnabled(name, enabled) {
      write(read().map((s) => (s.name === name ? { ...s, enabled } : s)));
    },
  };
}

/**
 * First start of the library: moves the old single skill over, or adds the PPT template. Runs once
 * (a library the user emptied stays empty); the legacy entry is left untouched.
 */
export async function seedSkillLibrary(
  repository: SkillRepository,
  skills: SkillEntry[],
  store: KeyValueStore | null,
): Promise<SkillEntry[]> {
  try {
    if (!store || store.getItem(SEEDED_KEY) === "1") return skills;
  } catch {
    return skills;
  }
  let seeded = skills;
  if (skills.length === 0) {
    const legacy = parseLegacySkill(store.getItem(LEGACY_KEY));
    const text = legacy && parseSkill(legacy.text).ok ? legacy.text : DEFAULT_SKILL_TEXT;
    const parsed = parseSkill(text);
    if (parsed.ok) {
      const saved = await repository.save(parsed.skill.name, text, null);
      const enabled = legacy?.enabled ?? true;
      if (!enabled) await repository.setEnabled(saved.name, false);
      seeded = [{ ...saved, enabled }];
    }
  }
  try {
    store.setItem(SEEDED_KEY, "1");
  } catch {
    // retried next launch
  }
  return seeded;
}
