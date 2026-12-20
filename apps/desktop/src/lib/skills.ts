import type { SkillDocument } from "@da/protocol";
import { isPresentationWebsitePreviewSite, type PresentationWebsitePreviewSite, type PresentationWebsiteSite } from "../../electron/api.js";
import { presentationVideoDirectives, type PresentationVideoDirective } from "../../electron/presentationVideoPolicy.js";

/** Agent Skills naming rule (agentskills.io): lowercase letters, digits and hyphens. */
export const SKILL_NAME_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
export const MAX_SKILL_BODY_CHARS = 16_000;

export const DEFAULT_SKILL_TEXT = `---
name: present-ppt
description: 当用户要求讲解、介绍或汇报 PPT 时使用
---
# PPT 讲解

PPT 文件位置：
`;

export type ParsedSkill =
  | { ok: true; skill: SkillDocument; paths: string[] }
  | { ok: false; error: string; paths: string[] };

const FRONT_MATTER_RE = /^\s*---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n([\s\S]*))?$/;

// Same rules as the orchestrator's deck_paths(): file:// URLs, POSIX / ~ paths and Windows paths to .pptx.
const DECK_PATH_RE =
  /file:\/\/[^\s)\]>"'`]+?\.pptx|(?:^|(?<=[\s:：(（\["'`<]))(?:~|\/)[^\n"'`<>|*?]*?\.pptx|[A-Za-z]:\\[^\n"'`<>|*?]*?\.pptx/gim;

export function fileUrlToPath(url: string): string {
  let path: string;
  try {
    path = decodeURIComponent(new URL(url).pathname);
  } catch {
    return url;
  }
  return /^\/[A-Za-z]:\//.test(path) ? path.slice(1).replaceAll("/", "\\") : path;
}

/** `.pptx` paths written in a skill (NFC-normalised, first occurrence order). */
export function deckPaths(text: string): string[] {
  const paths: string[] = [];
  for (const match of text.matchAll(DECK_PATH_RE)) {
    let raw = match[0].trim();
    if (raw.toLowerCase().startsWith("file://")) raw = fileUrlToPath(raw);
    const path = raw.normalize("NFC");
    if (!paths.includes(path)) paths.push(path);
  }
  return paths;
}

function unquote(value: string): string {
  const trimmed = value.trim();
  const quoted = /^(["'])([\s\S]*)\1$/.exec(trimmed);
  return quoted ? quoted[2]! : trimmed;
}

/** Parses a `SKILL.md`: YAML-style front matter with `name` and `description`, then a Markdown body. */
export function parseSkill(text: string): ParsedSkill {
  const paths = deckPaths(text);
  const match = FRONT_MATTER_RE.exec(text);
  if (!match) return { ok: false, error: "开头需要 --- 包住的 name 和 description", paths };
  const fields: Record<string, string> = {};
  for (const line of match[1]!.split(/\r?\n/)) {
    const field = /^([A-Za-z_-]+)\s*:\s*(.*)$/.exec(line);
    if (field) fields[field[1]!.toLowerCase()] = unquote(field[2]!);
  }
  const name = fields.name ?? "";
  const description = fields.description ?? "";
  const body = (match[2] ?? "").trim();
  if (!SKILL_NAME_RE.test(name)) return { ok: false, error: "name 只能用小写字母、数字和连字符", paths };
  if (!description) return { ok: false, error: "缺少 description（何时使用这个技能）", paths };
  if (description.length > 1024) return { ok: false, error: "description 不能超过 1024 字", paths };
  if (body.length > MAX_SKILL_BODY_CHARS) return { ok: false, error: `正文不能超过 ${MAX_SKILL_BODY_CHARS} 字`, paths };
  return { ok: true, skill: { name, description, body }, paths };
}

/** The client only ever reads a deck whose path the user wrote in an enabled skill. */
export function isAllowedDeckPath(requested: string, skillTexts: readonly string[]): boolean {
  const target = requested.normalize("NFC");
  return skillTexts.some((text) => deckPaths(text).includes(target));
}

export interface DeckWebsite {
  slide: number;
  site: PresentationWebsiteSite;
  narrate?: true;
}

/** Lines eligible to opt in to presentation media. Markup and examples stay inert. */
function* activeSkillLines(body: string): Iterable<string> {
  let fence: string | undefined;
  let comment = false;
  for (const line of body.split(/\r?\n/)) {
    if (!fence && (comment || line.includes("<!--"))) {
      comment = line.includes("-->") ? line.lastIndexOf("<!--") > line.lastIndexOf("-->") : true;
      continue;
    }
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (marker?.[1]) {
      if (!fence) fence = marker[1];
      else if (marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2]?.trim()) fence = undefined;
      continue;
    }
    if (!fence) yield line;
  }
}

/** Authorizes a website only from an explicit line in the enabled skill for this exact deck path. */
export function deckWebsite(path: string, skillTexts: readonly string[]): DeckWebsite | null {
  const target = path.normalize("NFC");
  let website: DeckWebsite | null = null;
  for (const text of skillTexts) {
    const parsed = parseSkill(text);
    if (!parsed.ok || !parsed.paths.includes(target)) continue;
    const body = parsed.skill.body ?? "";
    for (const line of activeSkillLines(body)) {
      if (!line.startsWith("PPT 网页")) continue;
      const directive = /^PPT 网页[：:][ \t]*([1-9][0-9]{0,2})[ \t]+(akool-live-camera)(?:[ \t]+(自动讲解))?[ \t]*$/.exec(line);
      if (website || parsed.paths.length !== 1 || !deckPaths(body).includes(target) || !directive) {
        return null;
      }
      const slide = Number(directive[1]);
      if (slide > 300) return null;
      website = { slide, site: "akool-live-camera", ...(directive[3] ? { narrate: true as const } : {}) };
    }
  }
  return website;
}

export interface DeckWebsitePreview {
  slide: number;
  sites: readonly PresentationWebsitePreviewSite[];
}

/** Local Chrome previews require a single explicitly authorized deck and registered site IDs. */
export function deckWebsitePreviews(path: string, skillTexts: readonly string[]): DeckWebsitePreview[] {
  const target = path.normalize("NFC");
  const previews = new Map<number, DeckWebsitePreview>();
  for (const text of skillTexts) {
    const parsed = parseSkill(text);
    if (!parsed.ok || !parsed.paths.includes(target)) continue;
    const lines = [...activeSkillLines(parsed.skill.body ?? "")];
    const declarations = lines.filter((line) => line.startsWith("PPT 预览"));
    if (!declarations.length) continue;
    if (parsed.paths.length !== 1 || !deckPaths(lines.join("\n")).includes(target)) return [];
    for (const line of declarations) {
      const directive = /^PPT 预览[：:][ \t]*([1-9][0-9]{0,2})[ \t]+(\S+(?:[ \t]+\S+)*)[ \t]*$/.exec(line);
      if (!directive) return [];
      const slide = Number(directive[1]);
      const sites = directive[2]!.split(/[ \t]+/);
      if (slide > 300 || previews.has(slide) || new Set(sites).size !== sites.length ||
          !sites.every(isPresentationWebsitePreviewSite)) return [];
      previews.set(slide, { slide, sites });
    }
  }
  return [...previews.values()];
}

/** Returns local videos from unambiguous, explicit directives for this exact authorized deck. */
export function deckVideos(path: string, skillTexts: readonly string[]): PresentationVideoDirective[] {
  const target = path.normalize("NFC");
  const clips = new Map<number, PresentationVideoDirective>();
  for (const text of skillTexts) {
    const parsed = parseSkill(text);
    if (!parsed.ok || !parsed.paths.includes(target)) continue;
    const body = parsed.skill.body ?? "";
    const lines = [...activeSkillLines(body)];
    const declarationCount = lines.filter((line) => line.startsWith("PPT 视频")).length;
    if (declarationCount === 0) continue;
    const videos = presentationVideoDirectives(body);
    if (videos.length !== declarationCount || parsed.paths.length !== 1 || !deckPaths(lines.join("\n")).includes(target)) return [];
    for (const video of videos) {
      if (clips.has(video.slide)) return [];
      clips.set(video.slide, video);
    }
  }
  return [...clips.values()].sort((a, b) => a.slide - b.slide);
}

/** Keep local clips and preview directives on the desktop, including examples in fenced or commented text. */
export function skillForSync(skill: SkillDocument): SkillDocument {
  const body = skill.body?.split(/\r?\n/).filter((line) => !/PPT (?:视频|预览)[ \t]*[：:]/.test(line)).join("\n");
  return { ...skill, body };
}

/** Appends a "PPT 文件位置" line for a picked file, or fills an empty one. */
export function withDeckPath(text: string, path: string): string {
  const empty = /^(PPT 文件位置：)[ \t]*$/m;
  if (empty.test(text)) return text.replace(empty, `$1${path}`);
  return `${text.replace(/\s*$/, "")}\n\nPPT 文件位置：${path}\n`;
}
