export interface Settings {
  /** Orchestrator base URL, e.g. `http://127.0.0.1:8100`. */
  baseUrl: string;
  /** Client access token entered by the user. Only persisted when `rememberToken` is set. */
  clientToken: string;
  rememberToken: boolean;
}

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const KEY_BASE_URL = "da.orchestrator.baseUrl";
const KEY_TOKEN = "da.orchestrator.clientToken";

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

export function loadSettings(store: KeyValueStore | null, defaultBaseUrl = FALLBACK_BASE_URL): Settings {
  const token = store?.getItem(KEY_TOKEN) ?? "";
  return {
    baseUrl: store?.getItem(KEY_BASE_URL) ?? defaultBaseUrl,
    clientToken: token,
    rememberToken: token !== "",
  };
}

export function saveSettings(store: KeyValueStore | null, settings: Settings): Settings {
  const normalized: Settings = { ...settings, baseUrl: normalizeBaseUrl(settings.baseUrl) };
  if (!store) return normalized;
  store.setItem(KEY_BASE_URL, normalized.baseUrl);
  if (normalized.rememberToken && normalized.clientToken) store.setItem(KEY_TOKEN, normalized.clientToken);
  else store.removeItem(KEY_TOKEN);
  return normalized;
}

/** `window.localStorage` when available (may throw in some sandboxed webviews). */
export function browserStore(): KeyValueStore | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}
