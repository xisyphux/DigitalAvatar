import { describe, expect, it } from "vitest";
import type { KeyValueStore } from "../src/lib/settings.js";
import {
  checkSkillSave,
  enabledSkillTexts,
  localSkillRepository,
  seedSkillLibrary,
  type SkillEntry,
} from "../src/lib/skillStore.js";
import { DEFAULT_SKILL_TEXT } from "../src/lib/skills.js";

const doc = (name: string, description = "test") => `---\nname: ${name}\ndescription: ${description}\n---\nbody\n`;
const entry = (name: string, enabled = true, text = doc(name)): SkillEntry => ({ name, text, enabled, updatedAtMs: 0 });

function memoryStore(initial: Record<string, string> = {}): KeyValueStore & { data: Map<string, string> } {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: (key) => data.get(key) ?? null,
    setItem: (key, value) => void data.set(key, value),
    removeItem: (key) => void data.delete(key),
  };
}

describe("skill library", () => {
  it("only saves drafts that parse and do not take another skill's name", () => {
    const skills = [entry("alpha"), entry("beta")];
    expect(checkSkillSave(skills, "no front matter", null)).toMatchObject({ ok: false });
    expect(checkSkillSave(skills, doc("beta"), null)).toEqual({ ok: false, error: "已有名为「beta」的技能" });
    expect(checkSkillSave(skills, doc("beta"), "alpha")).toMatchObject({ ok: false });
    expect(checkSkillSave(skills, doc("alpha", "new"), "alpha")).toEqual({ ok: true, name: "alpha" });
    expect(checkSkillSave(skills, doc("gamma"), "alpha")).toEqual({ ok: true, name: "gamma" });
  });

  it("sends enabled, valid skills sorted by name, at most eight", () => {
    const many = Array.from({ length: 10 }, (_, i) => entry(`s${9 - i}`));
    const skills = [...many, entry("off", false), entry("broken", true, "oops")];
    expect(enabledSkillTexts(skills)).toEqual(["s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7"].map((n) => doc(n)));
  });

  it("renames in the browser store and keeps the switched-off state", async () => {
    const repository = localSkillRepository(memoryStore(), () => 5);
    await repository.save("old", doc("old"), null);
    await repository.setEnabled("old", false);
    await expect(repository.save("old", doc("old"), null)).rejects.toThrow("已有名为");
    expect(await repository.save("new", doc("new"), "old")).toEqual({ name: "new", text: doc("new"), enabled: false, updatedAtMs: 5 });
    expect((await repository.list()).map((s) => s.name)).toEqual(["new"]);
  });
});

describe("seedSkillLibrary", () => {
  it("moves the single skill of older builds over once, keeping it switched off", async () => {
    const store = memoryStore({ "da.desktop.skills": JSON.stringify({ text: doc("my-deck"), enabled: false }) });
    const repository = localSkillRepository(store);
    const seeded = await seedSkillLibrary(repository, [], store);
    expect(seeded).toMatchObject([{ name: "my-deck", enabled: false }]);
    expect(await repository.list()).toMatchObject([{ name: "my-deck", enabled: false }]);

    await repository.remove("my-deck");
    expect(await seedSkillLibrary(repository, [], store)).toEqual([]);
  });

  it("adds the PPT template to an empty first library and leaves existing skills alone", async () => {
    const fresh = memoryStore();
    expect(await seedSkillLibrary(localSkillRepository(fresh), [], fresh)).toMatchObject([
      { name: "present-ppt", text: DEFAULT_SKILL_TEXT, enabled: true },
    ]);

    const existing = memoryStore();
    const skills = [entry("mine")];
    expect(await seedSkillLibrary(localSkillRepository(existing), skills, existing)).toBe(skills);
    expect(existing.data.get("da.desktop.skills.seeded")).toBe("1");
  });
});
