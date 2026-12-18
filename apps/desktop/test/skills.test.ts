import { describe, expect, it } from "vitest";
import { DEFAULT_SKILL_TEXT, deckPaths, isAllowedDeckPath, parseSkill, withDeckPath } from "../src/lib/skills.js";

const MAC = "/Users/haxi/Downloads/MoodonCompany/docs/长护险内控稽核监管系统采购汇报1026_v2.5.pptx";

describe("deck paths in skill text", () => {
  // Kept in step with services/orchestrator/tests/test_presentation.py::test_deck_paths_found_in_skill_text.
  it.each([
    [`PPT 文件：/Users/测试 用户/文档/产品 介绍.pptx\n讲慢一点`, ["/Users/测试 用户/文档/产品 介绍.pptx"]],
    ["[deck](file:///Users/haxi/Downloads/%E9%95%BF%E6%8A%A4%E9%99%A9%201026.pptx)", ["/Users/haxi/Downloads/长护险 1026.pptx"]],
    ["文件在 C:\\Users\\me\\Desktop\\季度汇报.PPTX 里", ["C:\\Users\\me\\Desktop\\季度汇报.PPTX"]],
    ["路径: ~/Documents/a.pptx 和 /tmp/b.pptx", ["~/Documents/a.pptx", "/tmp/b.pptx"]],
    ["终端/平台方案，没有文件", []],
  ])("%s", (text, expected) => {
    expect(deckPaths(text)).toEqual(expected);
  });

  it("matches decomposed (macOS NFD) and composed spellings of the same path", () => {
    const skill = `PPT 文件位置：${MAC}`;
    expect(isAllowedDeckPath(MAC.normalize("NFD"), [skill])).toBe(true);
    expect(isAllowedDeckPath("/Users/haxi/.ssh/id_rsa.pptx", [skill])).toBe(false);
  });
});

describe("parseSkill", () => {
  it("reads front matter and body", () => {
    const parsed = parseSkill(withDeckPath(DEFAULT_SKILL_TEXT, MAC));
    expect(parsed.ok).toBe(true);
    if (!parsed.ok) return;
    expect(parsed.skill.name).toBe("present-ppt");
    expect(parsed.skill.description).toContain("PPT");
    expect(parsed.skill.body).toContain(`PPT 文件位置：${MAC}`);
    expect(parsed.paths).toEqual([MAC]);
  });

  it.each([
    ["# 没有 front matter", "开头需要"],
    ["---\nname: Present PPT\ndescription: x\n---\n", "name"],
    ["---\nname: present-ppt\n---\n正文", "description"],
  ])("rejects %j", (text, error) => {
    const parsed = parseSkill(text);
    expect(parsed.ok).toBe(false);
    if (!parsed.ok) expect(parsed.error).toContain(error);
  });

  it("appends a picked file when the location line is already filled", () => {
    const once = withDeckPath(DEFAULT_SKILL_TEXT, "/a.pptx");
    expect(withDeckPath(once, "/b.pptx")).toContain("PPT 文件位置：/a.pptx\n\nPPT 文件位置：/b.pptx");
  });
});
