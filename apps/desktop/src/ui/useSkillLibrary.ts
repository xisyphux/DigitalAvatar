import { useCallback, useEffect, useRef, useState } from "react";
import type { DesktopApi } from "../../electron/api.js";
import type { KeyValueStore } from "../lib/settings.js";
import {
  canEnableSkill,
  checkSkillSave,
  desktopSkillRepository,
  localSkillRepository,
  MAX_ENABLED_SKILLS,
  seedSkillLibrary,
  sortSkills,
  type SkillEntry,
  type SkillRepository,
} from "../lib/skillStore.js";

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export type SkillSaveResult = { ok: true; skill: SkillEntry } | { ok: false; error: string };

export interface SkillLibrary {
  loaded: boolean;
  skills: SkillEntry[];
  location: string | null;
  error: string | null;
  clearError(): void;
  /** Validates, then writes `<name>/SKILL.md` (a changed name renames the skill). */
  save(text: string, originalName: string | null): Promise<SkillSaveResult>;
  remove(name: string): Promise<boolean>;
  setEnabled(name: string, enabled: boolean): Promise<void>;
  /** Picks up skill folders added or edited outside the app. */
  reload(): Promise<void>;
  reveal?: () => void;
}

async function openLibrary(desktop: DesktopApi | null, store: KeyValueStore | null) {
  const opened = desktop
    ? await desktopSkillRepository(desktop.skills)
    : await (async () => {
      const repository = localSkillRepository(store);
      return { repository, skills: await repository.list() };
    })();
  return { repository: opened.repository, skills: await seedSkillLibrary(opened.repository, opened.skills, store) };
}

export function useSkillLibrary(desktop: DesktopApi | null, store: KeyValueStore | null): SkillLibrary {
  const [repository, setRepository] = useState<SkillRepository | null>(null);
  const [skills, setSkills] = useState<SkillEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  // One load (and first-run seeding) even when StrictMode runs the effect twice.
  const opening = useRef<ReturnType<typeof openLibrary> | null>(null);

  useEffect(() => {
    let cancelled = false;
    opening.current ??= openLibrary(desktop, store);
    opening.current.then(
      (opened) => {
        if (cancelled) return;
        setRepository(opened.repository);
        setSkills(sortSkills(opened.skills));
      },
      (err: unknown) => {
        if (!cancelled) setError(`读取技能失败：${message(err)}`);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [desktop, store]);

  const save = useCallback(async (text: string, originalName: string | null): Promise<SkillSaveResult> => {
    if (!repository) return { ok: false, error: "技能库尚未就绪" };
    const check = checkSkillSave(skills, text, originalName);
    if (!check.ok) return check;
    try {
      const saved = await repository.save(check.name, text, originalName);
      setSkills((list) => sortSkills([...list.filter((s) => s.name !== saved.name && s.name !== originalName), saved]));
      return { ok: true, skill: saved };
    } catch (err) {
      return { ok: false, error: `保存失败：${message(err)}` };
    }
  }, [repository, skills]);

  const remove = useCallback(async (name: string) => {
    if (!repository) return false;
    try {
      await repository.remove(name);
      setSkills((list) => list.filter((s) => s.name !== name));
      return true;
    } catch (err) {
      setError(`删除技能失败：${message(err)}`);
      return false;
    }
  }, [repository]);

  const setEnabled = useCallback(async (name: string, enabled: boolean) => {
    if (!repository) return;
    if (enabled && !canEnableSkill(skills, name)) {
      setError(`最多同时启用 ${MAX_ENABLED_SKILLS} 个技能`);
      return;
    }
    try {
      await repository.setEnabled(name, enabled);
      setSkills((list) => list.map((s) => (s.name === name ? { ...s, enabled } : s)));
    } catch (err) {
      setError(`更新技能失败：${message(err)}`);
    }
  }, [repository, skills]);

  const reload = useCallback(async () => {
    if (!repository) return;
    try {
      setSkills(sortSkills(await repository.list()));
    } catch (err) {
      setError(`读取技能失败：${message(err)}`);
    }
  }, [repository]);

  const reveal = repository?.reveal;
  return {
    loaded: repository !== null,
    skills,
    location: repository?.location ?? null,
    error,
    clearError: useCallback(() => setError(null), []),
    save,
    remove,
    setEnabled,
    reload,
    reveal: reveal ? () => void reveal().catch((err: unknown) => setError(`无法打开技能文件夹：${message(err)}`)) : undefined,
  };
}
