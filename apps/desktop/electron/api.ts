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
} as const;

export type TokenSaveResult = { persisted: true } | { persisted: false; reason: string };

export interface DesktopTokenApi {
  /** Decrypted client token, or `null` when nothing is stored or secure storage is unavailable. */
  load(): Promise<string | null>;
  /** Encrypts with the OS keychain (Electron `safeStorage`). Never falls back to plain text. */
  save(token: string): Promise<TokenSaveResult>;
  clear(): Promise<void>;
}

/** Exposed on `window.daDesktop` by the preload script. */
export interface DesktopApi {
  readonly shell: "electron";
  /** Node `process.platform`: `darwin`, `win32`, `linux`. */
  readonly platform: string;
  readonly versions: { readonly electron: string; readonly chrome: string };
  readonly token: DesktopTokenApi;
}
