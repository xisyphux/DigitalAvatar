/**
 * Contract between the Electron main process, the preload script and the renderer.
 *
 * The preload script runs sandboxed and cannot `require` project files, so it repeats the IPC
 * channel names below as string literals; keep them in sync.
 */

export const IPC_CHANNELS = {
  audioAuthorizeDevices: "da:audio:authorize-devices",
  tokenLoad: "da:token:load",
  tokenSave: "da:token:save",
  tokenClear: "da:token:clear",
  presentationRead: "da:presentation:read",
  presentationShowWebsite: "da:presentation:show-website",
  presentationWebsiteSections: "da:presentation:website-sections",
  presentationScrollWebsite: "da:presentation:scroll-website",
  presentationOpenVideo: "da:presentation:open-video",
  presentationCloseVideo: "da:presentation:close-video",
  skillsList: "da:skills:list",
  skillsSave: "da:skills:save",
  skillsRemove: "da:skills:remove",
  skillsSetEnabled: "da:skills:set-enabled",
  skillsReveal: "da:skills:reveal",
} as const;

export type TokenSaveResult = { persisted: true } | { persisted: false; reason: string };

export interface DesktopTokenApi {
  /** Decrypted client token, or `null` when nothing is stored or secure storage is unavailable. */
  load(): Promise<string | null>;
  /** Encrypts with the OS keychain (Electron `safeStorage`). Never falls back to plain text. */
  save(token: string): Promise<TokenSaveResult>;
  clear(): Promise<void>;
}

export type PresentationReadResult =
  | { ok: true; name: string; data: Uint8Array }
  | { ok: false; status: "not_found" | "too_large" | "unsupported" | "error"; message: string };

const PRESENTATION_WEBSITE_PREVIEW_SITES = [
  "qualcomm-ces", "sunfeast", "livex-ai", "coca-cola",
  "heybondio", "hand-talk", "w3c-sign-languages",
] as const;

export type PresentationWebsitePreviewSite = typeof PRESENTATION_WEBSITE_PREVIEW_SITES[number];
export type PresentationWebsiteSite = "akool-live-camera" | PresentationWebsitePreviewSite;

export function isPresentationWebsitePreviewSite(value: string): value is PresentationWebsitePreviewSite {
  return (PRESENTATION_WEBSITE_PREVIEW_SITES as readonly string[]).includes(value);
}

/** Public text from one visible section of an allowlisted presentation site. */
export interface PresentationWebsiteSection {
  title: string;
  text: string;
}

export interface DesktopPresentationApi {
  /** Reads a local `.pptx` (absolute or `~/` path). Callers must only pass paths from the user's skills. */
  read(path: string, maxBytes: number): Promise<PresentationReadResult>;
  /** Absolute path of a file picked with `<input type="file">` (Electron `webUtils`). */
  pathForFile(file: File): string;
  /** Shows an allowlisted site in a dedicated Chrome window. `null` closes it. */
  showWebsite(site: PresentationWebsiteSite | null): Promise<boolean>;
  /** Reads a bounded outline from the currently displayed page. */
  websiteSections(site: PresentationWebsiteSite): Promise<PresentationWebsiteSection[]>;
  /** Scrolls to the section at the same index in the captured outline. */
  scrollWebsite(site: PresentationWebsiteSite, index: number): Promise<boolean>;
  /** Opens a local MP4 declared in an enabled skill. Returns a temporary app URL with range support. */
  openVideo(path: string): Promise<string>;
  closeVideo(url: string): Promise<void>;
}

/** One skill folder `<skills>/<name>/SKILL.md`. */
export interface SkillFile {
  name: string;
  text: string;
  enabled: boolean;
  updatedAtMs: number;
}

export interface DesktopSkillsApi {
  /** Skills folder (`<userData>/skills`) and every readable `<name>/SKILL.md` in it. */
  list(): Promise<{ location: string; skills: SkillFile[] }>;
  /** Writes `<name>/SKILL.md`; a different `previousName` renames that folder. Refuses to overwrite another skill. */
  save(name: string, text: string, previousName: string | null): Promise<SkillFile>;
  /** Deletes the whole `<name>` folder. */
  remove(name: string): Promise<void>;
  setEnabled(name: string, enabled: boolean): Promise<void>;
  /** Opens the skills folder in Finder / Explorer. */
  reveal(): Promise<void>;
}

/** Exposed on `window.daDesktop` by the preload script. */
export interface DesktopApi {
  readonly shell: "electron";
  /** Node `process.platform`: `darwin`, `win32`, `linux`. */
  readonly platform: string;
  /** OS version (`process.getSystemVersion()`), e.g. `26.1` on macOS Tahoe. */
  readonly systemVersion: string;
  readonly versions: { readonly electron: string; readonly chrome: string };
  /** Requests macOS microphone permission to reveal device names without opening an audio stream. */
  authorizeAudioDevices(): Promise<boolean>;
  readonly token: DesktopTokenApi;
  readonly presentation: DesktopPresentationApi;
  readonly skills: DesktopSkillsApi;
}
