import type { SkillDocument } from "@da/protocol";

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

/** Appends a "PPT 文件位置" line for a picked file, or fills an empty one. */
export function withDeckPath(text: string, path: string): string {
  const empty = /^(PPT 文件位置：)[ \t]*$/m;
  if (empty.test(text)) return text.replace(empty, `$1${path}`);
  return `${text.replace(/\s*$/, "")}\n\nPPT 文件位置：${path}\n`;
}
