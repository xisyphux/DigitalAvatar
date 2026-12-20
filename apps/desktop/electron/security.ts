import path from "node:path";

/** Production renderer origin. Registered as a privileged (standard + secure) scheme in main.ts. */
export const APP_SCHEME = "app";
export const APP_HOST = "desktop";
export const APP_ORIGIN = `${APP_SCHEME}://${APP_HOST}`;

const MIME: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json",
  ".map": "application/json",
  ".wasm": "application/wasm",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
  ".txt": "text/plain; charset=utf-8",
};

export function mimeType(filePath: string): string {
  return MIME[path.extname(filePath).toLowerCase()] ?? "application/octet-stream";
}

/**
 * `scheme://host` of a URL. Node's `URL#origin` is `"null"` for non-special schemes such as
 * `app:`, so it is computed by hand. Returns `null` for unparsable input.
 */
export function urlOrigin(value: string): string | null {
  try {
    const url = new URL(value);
    if (!url.host) return null;
    return `${url.protocol}//${url.host}`;
  } catch {
    return null;
  }
}

export function isTrustedUrl(value: string | undefined | null, trustedOrigins: readonly string[]): boolean {
  if (!value) return false;
  const origin = urlOrigin(value);
  return origin !== null && trustedOrigins.includes(origin);
}

/**
 * Maps an `app://desktop/...` request to a file below `root`. Returns `null` for other hosts,
 * malformed escapes, NUL bytes and anything that would resolve outside `root`.
 */
export function resolveAppPath(requestUrl: string, root: string): string | null {
  let url: URL;
  try {
    url = new URL(requestUrl);
  } catch {
    return null;
  }
  if (url.protocol !== `${APP_SCHEME}:` || url.host !== APP_HOST) return null;
  let pathname: string;
  try {
    pathname = decodeURIComponent(url.pathname);
  } catch {
    return null;
  }
  if (pathname.includes("\0")) return null;
  if (pathname === "" || pathname === "/") pathname = "/index.html";
  const base = path.resolve(root);
  const resolved = path.resolve(base, `.${pathname}`);
  return resolved.startsWith(base + path.sep) ? resolved : null;
}

/**
 * Vite dev server URL from `DA_DESKTOP_DEV_URL`. Only loopback http origins are accepted so an
 * environment variable can never point the app at remote code.
 */
export function devServerOrigin(value: string | undefined): string | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    const loopback = url.hostname === "127.0.0.1" || url.hostname === "localhost" || url.hostname === "[::1]";
    return url.protocol === "http:" && loopback ? url.origin : null;
  } catch {
    return null;
  }
}

/** Only camera/microphone access is ever granted, and only to the app's own pages. */
const GRANTABLE_PERMISSIONS: ReadonlySet<string> = new Set(["media"]);

export function isPermissionAllowed(
  permission: string,
  requestingUrl: string | undefined | null,
  trustedOrigins: readonly string[],
): boolean {
  return GRANTABLE_PERMISSIONS.has(permission) && isTrustedUrl(requestingUrl, trustedOrigins);
}

/**
 * CSP for the renderer. `connect-src` stays open to any http(s)/ws(s) host because the
 * orchestrator address is user-configurable; MediaPipe needs `wasm-unsafe-eval`. In dev mode Vite's
 * React refresh preamble is an inline script.
 */
export function contentSecurityPolicy(dev: boolean): string {
  const script = ["'self'", "'wasm-unsafe-eval'", ...(dev ? ["'unsafe-inline'"] : [])];
  return [
    "default-src 'self'",
    `script-src ${script.join(" ")}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    `media-src 'self' blob: mediastream:${dev ? ` ${APP_ORIGIN}` : ""}`,
    "font-src 'self' data:",
    "connect-src 'self' http: https: ws: wss: blob: data:",
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "frame-src 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
}
