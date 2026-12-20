import { describe, expect, it } from "vitest";
import {
  DEFAULT_SKILL_TEXT, deckPaths, deckVideos, deckWebsite, deckWebsitePreviews, isAllowedDeckPath, parseSkill, skillForSync, withDeckPath,
} from "../src/lib/skills.js";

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

describe("deckWebsite", () => {
  const skill = (path: string, directive = "PPT 网页：4 akool-live-camera") =>
    `${withDeckPath(DEFAULT_SKILL_TEXT, path)}\n${directive}\n`;

  it("requires a matching exact path from the enabled skill even if another file has the same name", () => {
    const one = skill("/first/demo.pptx");
    const two = skill("/second/demo.pptx", "PPT 网页: 7 akool-live-camera");
    expect(deckWebsite("/first/demo.pptx", [one, two])).toEqual({ slide: 4, site: "akool-live-camera" });
    expect(deckWebsite("/second/demo.pptx", [one, two])).toEqual({ slide: 7, site: "akool-live-camera" });
    expect(deckWebsite("/third/demo.pptx", [one, two])).toBeNull();
    expect(deckWebsite("/first/demo.pptx", [two])).toBeNull();
  });

  it("rejects conflicting or ambiguous configuration", () => {
    const path = "/first/demo.pptx";
    expect(deckWebsite(path, [skill(path), skill(path, "PPT 网页：6 akool-live-camera")])).toBeNull();
    expect(deckWebsite(path, [withDeckPath(skill(path), "/other.pptx")])).toBeNull();
  });

  it("opts into narration only for a registered site in the exact deck skill", () => {
    const path = "/first/demo.pptx";
    const automated = skill(path, "PPT 网页：4 akool-live-camera 自动讲解");
    expect(deckWebsite(path, [automated])).toEqual({ slide: 4, site: "akool-live-camera", narrate: true });
    expect(deckWebsite("/second/demo.pptx", [automated])).toBeNull();
    expect(deckWebsite(path, [skill(path, "PPT 网页：4 https://main.akool.com/live-camera 自动讲解")])).toBeNull();
  });

  it.each([
    "PPT 网页：4 https://example.com/",
    "PPT 网页：0 akool-live-camera",
    "PPT 网页：301 akool-live-camera",
    "PPT 网页：4 akool-live-camera extra",
    "PPT 网页：4 akool-live-camera\nPPT 网页：4 akool-live-camera",
    "```md\nPPT 网页：4 akool-live-camera\n```",
    "<!--\nPPT 网页：4 akool-live-camera\n-->",
  ])("treats %s as inert", (directive) => {
    const path = "/first/demo.pptx";
    expect(deckWebsite(path, [skill(path, directive)])).toBeNull();
  });
});

describe("deckVideos", () => {
  const deck = "/first/demo.pptx";
  const directive = "PPT 视频：16 ~/Project/example clips/主持会议.mp4";
  const skill = (body: string, path = deck) => `${withDeckPath(DEFAULT_SKILL_TEXT, path)}\n${body}\n`;

  it("matches an exact authorized deck and allows separate clips on distinct pages", () => {
    const texts = [skill(`${directive}\nPPT 视频: 17 C:\\Project\\clip name.MP4`), skill("PPT 视频：7 /elsewhere.mp4", "/other/demo.pptx")];
    expect(deckVideos(deck, texts)).toEqual([
      { slide: 16, path: "~/Project/example clips/主持会议.mp4" },
      { slide: 17, path: "C:\\Project\\clip name.MP4" },
    ]);
    expect(deckVideos("/different/demo.pptx", texts)).toEqual([]);
    expect(deckVideos(deck, [])).toEqual([]);
  });

  it("opts into clip audio locally on the requested page", () => {
    const line = "PPT 视频：17 有声 ~/第 2 段.mp4";
    const text = skill(`${directive}\n${line}\n请继续讲解。`);
    expect(deckVideos(deck, [text])).toEqual([
      { slide: 16, path: "~/Project/example clips/主持会议.mp4" },
      { slide: 17, path: "~/第 2 段.mp4", audio: true },
    ]);
    const parsed = parseSkill(text);
    if (!parsed.ok) throw new Error(parsed.error);
    expect(skillForSync(parsed.skill).body).not.toContain(line);
    expect(skillForSync(parsed.skill).body).toContain("请继续讲解。");
  });

  it("fails closed when a skill names multiple decks or the same slide is declared twice", () => {
    expect(deckVideos(deck, [skill(directive), skill("PPT 视频：16 /alternate.mp4")])).toEqual([]);
    expect(deckVideos(deck, [withDeckPath(skill(directive), "/second/demo.pptx")])).toEqual([]);
  });

  it.each([
    "PPT 视频：17 https://example.com/private.mp4",
    "PPT 视频：0 /private.mp4",
    "PPT 视频：301 /private.mp4",
    "PPT 视频：17 \\\\server\\share\\video.mp4",
    "PPT 视频：17 relative.mp4",
  ])("rejects %s without authorizing the rest of that deck", (bad) => {
    expect(deckVideos(deck, [skill(`${directive}\n${bad}`)])).toEqual([]);
  });

  it("ignores fenced and commented declarations and strips them all from the sent skill", () => {
    const examples = `\`\`\`md\nPPT 视频：17 /fenced.mp4\n\`\`\`\n<!-- PPT 视频：18 /comment.mp4 -->`;
    const document = skill(`${directive}\n${examples}\n继续讲解。`);
    expect(deckVideos(deck, [document])).toEqual([{ slide: 16, path: "~/Project/example clips/主持会议.mp4" }]);
    const parsed = parseSkill(document);
    if (!parsed.ok) throw new Error(parsed.error);
    expect(skillForSync(parsed.skill).body).toContain(`PPT 文件位置：${deck}`);
    expect(skillForSync(parsed.skill).body).toContain("继续讲解。");
    expect(skillForSync(parsed.skill).body).not.toMatch(/\.mp4/);
  });

  it("cannot use a deck path mentioned only in a comment or a code fence", () => {
    for (const body of [`<!-- ${deck} -->`, `~~~md\n${deck}\n~~~`]) {
      expect(deckVideos(deck, [`${DEFAULT_SKILL_TEXT}\n${body}\n${directive}\n`])).toEqual([]);
    }
  });
});

describe("deckWebsitePreviews", () => {
  const deck = "/first/demo.pptx";
  const caseSites = "PPT 预览：6 qualcomm-ces sunfeast livex-ai coca-cola";
  const marketSites = "PPT 预览：7 heybondio hand-talk w3c-sign-languages";
  const skill = (body: string, path = deck) => `${withDeckPath(DEFAULT_SKILL_TEXT, path)}\n${body}\n`;

  it("preserves configured site order and keeps the distinct AKOOL narration and video bindings", () => {
    const doc = skill(`PPT 网页：4 akool-live-camera 自动讲解\n${caseSites}\n${marketSites}\nPPT 视频：6 ~/cases.mp4`);
    expect(deckWebsitePreviews(deck, [doc])).toEqual([
      { slide: 6, sites: ["qualcomm-ces", "sunfeast", "livex-ai", "coca-cola"] },
      { slide: 7, sites: ["heybondio", "hand-talk", "w3c-sign-languages"] },
    ]);
    expect(deckWebsite(deck, [doc])).toEqual({ slide: 4, site: "akool-live-camera", narrate: true });
    expect(deckVideos(deck, [doc])).toEqual([{ slide: 6, path: "~/cases.mp4" }]);
    expect(deckWebsitePreviews("/other/demo.pptx", [doc])).toEqual([]);
  });

  it.each([
    "PPT 预览：6 https://example.com",
    "PPT 预览：6 akool-live-camera",
    "PPT 预览：6 sunfeast sunfeast",
    "PPT 预览：0 heybondio",
    "PPT 预览：301 heybondio",
  ])("fails closed for %s", (directive) => {
    expect(deckWebsitePreviews(deck, [skill(`${marketSites}\n${directive}`)])).toEqual([]);
  });

  it("does not authorize overlapping slides or fences, commented deck paths, and settings synced to the model", () => {
    expect(deckWebsitePreviews(deck, [skill(caseSites), skill("PPT 预览：6 sunfeast")])).toEqual([]);
    expect(deckWebsitePreviews(deck, [withDeckPath(skill(caseSites), "/second/demo.pptx")])).toEqual([]);
    expect(deckWebsitePreviews(deck, [`${DEFAULT_SKILL_TEXT}\n<!-- ${deck} -->\n${caseSites}`])).toEqual([]);
    const text = skill(`${caseSites}\n\`\`\`md\n${marketSites}\n\`\`\`\n<!-- ${marketSites} -->\n继续讲解。`);
    expect(deckWebsitePreviews(deck, [text])).toHaveLength(1);
    const parsed = parseSkill(text);
    if (!parsed.ok) throw new Error(parsed.error);
    expect(skillForSync(parsed.skill).body).not.toContain("PPT 预览");
    expect(skillForSync(parsed.skill).body).toContain("继续讲解。");
  });
});
