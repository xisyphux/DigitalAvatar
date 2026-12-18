/**
 * Contract between the Electron main process, the preload script and the renderer.
 *
 * The preload script runs sandboxed and cannot `require` project files, so it repeats the IPC
 * channel names below as string literals; keep them in sync.
 */

export const IPC_CHANNELS = {
  tokenLoad: "da:token:load",
  tokenSave: "da:token:save",
  tokenClear: "da:token:clear",
  presentationRead: "da:presentation:read",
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

export interface DesktopPresentationApi {
  /** Reads a local `.pptx` (absolute or `~/` path). Callers must only pass paths from the user's skills. */
  read(path: string, maxBytes: number): Promise<PresentationReadResult>;
  /** Absolute path of a file picked with `<input type="file">` (Electron `webUtils`). */
  pathForFile(file: File): string;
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
  readonly token: DesktopTokenApi;
  readonly presentation: DesktopPresentationApi;
  readonly skills: DesktopSkillsApi;
}
