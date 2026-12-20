import type { DesktopTokenApi, TokenSaveResult } from "../../electron/api.js";
import type { WebexAudioDevices } from "./audioRouting.js";

export interface Settings {
  /** Orchestrator base URL, e.g. `http://127.0.0.1:8100`. */
  baseUrl: string;
  /** Client access token entered by the user. Only persisted when `rememberToken` is set. */
  clientToken: string;
  rememberToken: boolean;
  /** Set only when the user enables separate local devices for Webex meeting audio. */
  webexAudio?: WebexAudioDevices;
}

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

/** Where a remembered token lives: the OS keychain (Electron) or localStorage (browser dev only). */
export interface TokenStore {
  readonly kind: "keychain" | "local";
  load(): Promise<string | null>;
  save(token: string): Promise<TokenSaveResult>;
  clear(): Promise<void>;
}

const KEY_BASE_URL = "da.orchestrator.baseUrl";
const KEY_TOKEN = "da.orchestrator.clientToken";
const KEY_REMEMBER = "da.orchestrator.rememberToken";
const KEY_WEBEX_AUDIO = "da.desktop.webexAudio";

export const FALLBACK_BASE_URL = "http://127.0.0.1:8100";

/** Trims, validates http(s) and strips trailing slashes. Throws on invalid input. */
export function normalizeBaseUrl(input: string): string {
  const trimmed = input.trim();
  let url: URL;
  try {
    url = new URL(trimmed);
  } catch {
    throw new Error(`无效的地址：${trimmed || "(空)"}`);
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("orchestrator 地址必须以 http:// 或 https:// 开头");
  }
  if (url.search || url.hash) throw new Error("orchestrator 地址不能包含查询参数或锚点");
  return `${url.origin}${url.pathname}`.replace(/\/+$/, "");
}

/** Synchronous part of the settings; the token itself is restored asynchronously from a `TokenStore`. */
export function loadSettings(store: KeyValueStore | null, defaultBaseUrl = FALLBACK_BASE_URL): Settings {
  const webexAudio = loadWebexAudio(store?.getItem(KEY_WEBEX_AUDIO));
  return {
    baseUrl: store?.getItem(KEY_BASE_URL) ?? defaultBaseUrl,
    clientToken: "",
    // Older builds stored the token without a flag.
    rememberToken: store?.getItem(KEY_REMEMBER) === "1" || store?.getItem(KEY_TOKEN) != null,
    ...(webexAudio ? { webexAudio } : {}),
  };
}

function loadWebexAudio(saved: string | null | undefined): WebexAudioDevices | undefined {
  if (saved == null) return undefined;
  // An invalid stored route needs explicit repair; do not switch on the default microphone.
  try {
    const parsed: unknown = JSON.parse(saved);
    if (parsed && typeof parsed === "object") {
      const { inputDeviceId, outputDeviceId } = parsed as Partial<WebexAudioDevices>;
      return {
        inputDeviceId: typeof inputDeviceId === "string" ? inputDeviceId : "",
        outputDeviceId: typeof outputDeviceId === "string" ? outputDeviceId : "",
      };
    }
  } catch { /* use incomplete route */ }
  return { inputDeviceId: "", outputDeviceId: "" };
}

export function saveWebexAudio(store: KeyValueStore | null, route?: WebexAudioDevices): void {
  if (route) store?.setItem(KEY_WEBEX_AUDIO, JSON.stringify(route));
  else store?.removeItem(KEY_WEBEX_AUDIO);
}

export interface SaveResult {
  settings: Settings;
  /** `null` when the token was not meant to be remembered (and has been cleared). */
  token: TokenSaveResult | null;
}

export async function saveSettings(
  store: KeyValueStore | null,
  tokens: TokenStore,
  settings: Settings,
): Promise<SaveResult> {
  const normalized: Settings = { ...settings, baseUrl: normalizeBaseUrl(settings.baseUrl) };
  store?.setItem(KEY_BASE_URL, normalized.baseUrl);
  store?.setItem(KEY_REMEMBER, normalized.rememberToken ? "1" : "0");
  saveWebexAudio(store, normalized.webexAudio);
  if (normalized.rememberToken && normalized.clientToken) {
    return { settings: normalized, token: await tokens.save(normalized.clientToken) };
  }
  await tokens.clear();
  return { settings: normalized, token: null };
}

/** Browser fallback used by `npm run dev`. The token is stored in plain text: development only. */
export function localTokenStore(store: KeyValueStore | null): TokenStore {
  return {
    kind: "local",
    load: async () => store?.getItem(KEY_TOKEN) ?? null,
    save: async (token) => {
      if (!store) return { persisted: false, reason: "本地存储不可用，令牌只保存在内存中" };
      store.setItem(KEY_TOKEN, token);
      return { persisted: true };
    },
    clear: async () => store?.removeItem(KEY_TOKEN),
  };
}

/** Electron: encrypted with the OS keychain by the main process (`safeStorage`). */
export function vaultTokenStore(api: DesktopTokenApi): TokenStore {
  return {
    kind: "keychain",
    load: () => api.load(),
    save: (token) => api.save(token),
    clear: () => api.clear(),
  };
}

/** `window.localStorage` when available (may throw in some sandboxed webviews). */
export function browserStore(): KeyValueStore | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}
