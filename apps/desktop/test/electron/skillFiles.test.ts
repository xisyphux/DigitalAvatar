import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createSkillFiles, type SkillFiles } from "../../electron/skillFiles.js";

const doc = (name: string) => `---\nname: ${name}\ndescription: test\n---\nbody\n`;

describe("createSkillFiles", () => {
  let dir: string;
  let skills: SkillFiles;
  beforeEach(async () => {
    dir = await mkdtemp(path.join(os.tmpdir(), "da-skills-"));
    skills = createSkillFiles(path.join(dir, "skills"), path.join(dir, "skills-config.json"));
  });
  afterEach(() => rm(dir, { recursive: true, force: true }));

  it("lists <name>/SKILL.md folders, enabled unless switched off, and ignores anything else", async () => {
    expect(await skills.list()).toEqual([]);
    await skills.save("b-skill", doc("b-skill"), null);
    await mkdir(path.join(dir, "skills", "a-skill"));
    await writeFile(path.join(dir, "skills", "a-skill", "SKILL.md"), doc("a-skill"));
    await mkdir(path.join(dir, "skills", "Not_Valid"));
    await writeFile(path.join(dir, "skills", "Not_Valid", "SKILL.md"), doc("x"));
    await mkdir(path.join(dir, "skills", "empty"));
    await skills.setEnabled("b-skill", false);

    const listed = await skills.list();
    expect(listed.map(({ name, enabled }) => ({ name, enabled }))).toEqual([
      { name: "a-skill", enabled: true },
      { name: "b-skill", enabled: false },
    ]);
    expect(listed[0]!.text).toBe(doc("a-skill"));
  });

  it("renames by moving the folder, keeps extra files and the switched-off state", async () => {
    await skills.save("old", doc("old"), null);
    await writeFile(path.join(dir, "skills", "old", "notes.md"), "keep");
    await skills.setEnabled("old", false);

    const saved = await skills.save("new", doc("new"), "old");
    expect(saved).toMatchObject({ name: "new", text: doc("new"), enabled: false });
    expect(await readFile(path.join(dir, "skills", "new", "notes.md"), "utf8")).toBe("keep");
    expect((await skills.list()).map((s) => s.name)).toEqual(["new"]);
  });

  it("refuses names outside the skills folder and overwriting another skill", async () => {
    await skills.save("taken", doc("taken"), null);
    await expect(skills.save("taken", doc("taken"), null)).rejects.toThrow("已有名为");
    await expect(skills.save("other", doc("other"), "taken")).resolves.toMatchObject({ name: "other" });
    for (const bad of ["../escape", "a/b", "", "UPPER"]) {
      await expect(skills.save(bad, "x", null)).rejects.toThrow("技能名称无效");
      await expect(skills.remove(bad)).rejects.toThrow("技能名称无效");
    }
  });

  it("keeps every toggle when several arrive at once", async () => {
    for (const name of ["a", "b", "c"]) await skills.save(name, doc(name), null);
    await Promise.all(["a", "b", "c"].map((name) => skills.setEnabled(name, false)));
    expect((await skills.list()).filter((s) => !s.enabled).map((s) => s.name)).toEqual(["a", "b", "c"]);
  });

  it("deletes the folder and forgets its state", async () => {
    await skills.save("gone", doc("gone"), null);
    await skills.setEnabled("gone", false);
    await skills.remove("gone");
    expect(await skills.list()).toEqual([]);
    expect(JSON.parse(await readFile(path.join(dir, "skills-config.json"), "utf8"))).toEqual({ disabled: [] });
  });
});
