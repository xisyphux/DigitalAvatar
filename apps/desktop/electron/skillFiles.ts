import fs from "node:fs/promises";
import path from "node:path";
import type { SkillFile } from "./api.js";

export type { SkillFile };

/**
 * Codex-style skill folders: every skill is `<root>/<name>/SKILL.md` (the folder may hold other files the
 * skill refers to). Which skills are switched off lives next to the folder, like Codex's
 * `[[skills.config]] enabled = false`, so a dropped-in folder is enabled by default.
 */

export const SKILL_FILE = "SKILL.md";
export const MAX_SKILL_FILE_BYTES = 64 * 1024;
// Agent Skills naming rule; also keeps every path inside `root`.
const SKILL_NAME_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;

export interface SkillFiles {
  readonly root: string;
  list(): Promise<SkillFile[]>;
  /** Writes `<name>/SKILL.md`; with a different `previousName` the old folder is moved first (a rename). */
  save(name: string, text: string, previousName: string | null): Promise<SkillFile>;
  remove(name: string): Promise<void>;
  setEnabled(name: string, enabled: boolean): Promise<void>;
}

function checkName(name: unknown): string {
  if (typeof name !== "string" || !SKILL_NAME_RE.test(name)) throw new Error("技能名称无效");
  return name;
}

function isMissing(err: unknown): boolean {
  const code = (err as NodeJS.ErrnoException).code;
  return code === "ENOENT" || code === "ENOTDIR";
}

async function exists(file: string): Promise<boolean> {
  try {
    await fs.lstat(file);
    return true;
  } catch (err) {
    if (isMissing(err)) return false;
    throw err;
  }
}

async function writeAtomic(file: string, data: string): Promise<void> {
  const tmp = `${file}.${process.pid}.tmp`;
  await fs.writeFile(tmp, data, { encoding: "utf8", mode: 0o600 });
  await fs.rename(tmp, file);
}

export function createSkillFiles(root: string, configFile: string): SkillFiles {
  // Writes read-modify-write the config file: run them one at a time.
  let queue: Promise<unknown> = Promise.resolve();
  const serial = <T>(task: () => Promise<T>): Promise<T> => {
    const run = queue.then(task);
    queue = run.catch(() => undefined);
    return run;
  };

  async function disabledSet(): Promise<Set<string>> {
    try {
      const data: unknown = JSON.parse(await fs.readFile(configFile, "utf8"));
      const list = (data as { disabled?: unknown } | null)?.disabled;
      return new Set(Array.isArray(list) ? list.filter((n): n is string => typeof n === "string" && SKILL_NAME_RE.test(n)) : []);
    } catch {
      return new Set();
    }
  }

  async function writeDisabled(disabled: Set<string>): Promise<void> {
    await fs.mkdir(path.dirname(configFile), { recursive: true });
    await writeAtomic(configFile, `${JSON.stringify({ disabled: [...disabled].sort() }, null, 2)}\n`);
  }

  async function read(name: string, disabled: Set<string>): Promise<SkillFile | null> {
    const file = path.join(root, name, SKILL_FILE);
    try {
      const info = await fs.stat(file);
      if (!info.isFile() || info.size > MAX_SKILL_FILE_BYTES) return null;
      return { name, text: await fs.readFile(file, "utf8"), enabled: !disabled.has(name), updatedAtMs: Math.round(info.mtimeMs) };
    } catch (err) {
      if (isMissing(err)) return null;
      throw err;
    }
  }

  return {
    root,

    async list() {
      let entries: import("node:fs").Dirent[];
      try {
        entries = await fs.readdir(root, { withFileTypes: true });
      } catch (err) {
        if (isMissing(err)) return [];
        throw err;
      }
      const disabled = await disabledSet();
      const skills: SkillFile[] = [];
      for (const entry of entries) {
        if (!entry.isDirectory() || !SKILL_NAME_RE.test(entry.name)) continue;
        const skill = await read(entry.name, disabled).catch(() => null);
        if (skill) skills.push(skill);
      }
      return skills.sort((a, b) => a.name.localeCompare(b.name));
    },

    async save(nameArg, text, previousArg) {
      const name = checkName(nameArg);
      const previous = previousArg === null ? null : checkName(previousArg);
      if (typeof text !== "string" || Buffer.byteLength(text, "utf8") > MAX_SKILL_FILE_BYTES) {
        throw new Error("技能文档过大");
      }
      return serial(async () => {
        const dir = path.join(root, name);
        const file = path.join(dir, SKILL_FILE);
        if (previous !== name && (await exists(file))) throw new Error(`已有名为「${name}」的技能`);
        await fs.mkdir(root, { recursive: true });
        const disabled = await disabledSet();
        if (previous !== null && previous !== name && (await exists(path.join(root, previous)))) {
          await fs.rename(path.join(root, previous), dir);
        }
        await fs.mkdir(dir, { recursive: true });
        await writeAtomic(file, text);
        if (previous !== null && previous !== name && disabled.delete(previous)) {
          disabled.add(name);
          await writeDisabled(disabled);
        }
        const saved = await read(name, disabled);
        if (!saved) throw new Error("技能保存后无法读取");
        return saved;
      });
    },

    async remove(nameArg) {
      const name = checkName(nameArg);
      return serial(async () => {
        await fs.rm(path.join(root, name), { recursive: true, force: true });
        const disabled = await disabledSet();
        if (disabled.delete(name)) await writeDisabled(disabled);
      });
    },

    async setEnabled(nameArg, enabled) {
      const name = checkName(nameArg);
      return serial(async () => {
        const disabled = await disabledSet();
        if (enabled === !disabled.has(name)) return;
        if (enabled) disabled.delete(name);
        else disabled.add(name);
        await writeDisabled(disabled);
      });
    },
  };
}
