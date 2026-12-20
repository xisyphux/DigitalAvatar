import path from "node:path";
import { describe, expect, it } from "vitest";
import {
  APP_ORIGIN,
  contentSecurityPolicy,
  devServerOrigin,
  isPermissionAllowed,
  isTrustedUrl,
  mimeType,
  resolveAppPath,
  urlOrigin,
} from "../../electron/security.js";

const root = path.resolve("/opt/app/dist");

describe("resolveAppPath", () => {
  it("maps app://desktop URLs below the renderer root", () => {
    expect(resolveAppPath("app://desktop/", root)).toBe(path.join(root, "index.html"));
    expect(resolveAppPath("app://desktop/assets/index-abc.js?v=1", root)).toBe(path.join(root, "assets/index-abc.js"));
    expect(resolveAppPath("app://desktop/mediapipe/wasm/vision_wasm_internal.wasm", root)).toBe(
      path.join(root, "mediapipe/wasm/vision_wasm_internal.wasm"),
    );
  });

  it("rejects traversal, other hosts/schemes and malformed input", () => {
    // The URL parser already clamps literal dot segments to the root.
    expect(resolveAppPath("app://desktop/../secret.txt", root)).toBe(path.join(root, "secret.txt"));
    expect(resolveAppPath("app://desktop/%2e%2e/secret.txt", root)).toBe(path.join(root, "secret.txt"));
    for (const url of [
      "app://desktop/assets/%2e%2e%2f%2e%2e%2fsecret.txt",
      "app://desktop/..%2f..%2fetc%2fpasswd",
      "app://desktop/a%00.js",
      "app://desktop/%E0%A4%A",
      "app://evil/index.html",
      "file:///etc/passwd",
      "not a url",
    ]) {
      expect(resolveAppPath(url, root), url).toBeNull();
    }
  });
});

describe("origins and permissions", () => {
  it("computes the origin of the custom scheme by hand", () => {
    expect(urlOrigin("app://desktop/index.html")).toBe(APP_ORIGIN);
    expect(urlOrigin("http://127.0.0.1:1420/x")).toBe("http://127.0.0.1:1420");
    expect(urlOrigin("about:blank")).toBeNull();
  });

  it("trusts only the app origin", () => {
    expect(isTrustedUrl("app://desktop/index.html", [APP_ORIGIN])).toBe(true);
    expect(isTrustedUrl("app://desktop.evil/index.html", [APP_ORIGIN])).toBe(false);
    expect(isTrustedUrl("https://example.com/", [APP_ORIGIN])).toBe(false);
    expect(isTrustedUrl(undefined, [APP_ORIGIN])).toBe(false);
  });

  it("grants camera/microphone to the app only", () => {
    expect(isPermissionAllowed("media", "app://desktop/index.html", [APP_ORIGIN])).toBe(true);
    expect(isPermissionAllowed("media", "https://example.com/", [APP_ORIGIN])).toBe(false);
    for (const permission of ["geolocation", "notifications", "clipboard-read", "openExternal", "hid"]) {
      expect(isPermissionAllowed(permission, "app://desktop/index.html", [APP_ORIGIN])).toBe(false);
    }
  });

  it("grants output selection only to the main frame of a trusted app or dev origin", () => {
    const origins = [APP_ORIGIN, "http://127.0.0.1:1420"];
    expect(isPermissionAllowed("speaker-selection", APP_ORIGIN, origins, true)).toBe(true);
    expect(isPermissionAllowed("speaker-selection", "http://127.0.0.1:1420", origins, true)).toBe(true);
    expect(isPermissionAllowed("speaker-selection", APP_ORIGIN, origins, false)).toBe(false);
    expect(isPermissionAllowed("speaker-selection", "https://example.com", origins, true)).toBe(false);
  });

  it("accepts only loopback http dev servers", () => {
    expect(devServerOrigin("http://127.0.0.1:1420/")).toBe("http://127.0.0.1:1420");
    expect(devServerOrigin("http://localhost:1420")).toBe("http://localhost:1420");
    expect(devServerOrigin("https://127.0.0.1:1420")).toBeNull();
    expect(devServerOrigin("http://10.0.0.5:1420")).toBeNull();
    expect(devServerOrigin("http://127.0.0.1.evil.com:1420")).toBeNull();
    expect(devServerOrigin(undefined)).toBeNull();
  });
});

describe("contentSecurityPolicy", () => {
  it("keeps scripts local and allows WASM but not eval", () => {
    const csp = contentSecurityPolicy(false);
    expect(csp).toContain("script-src 'self' 'wasm-unsafe-eval'");
    expect(csp).not.toContain("'unsafe-eval'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");
  });

  it("allows Vite's inline preamble only in dev", () => {
    expect(contentSecurityPolicy(true)).toContain("script-src 'self' 'wasm-unsafe-eval' 'unsafe-inline'");
    expect(contentSecurityPolicy(false)).not.toMatch(/script-src[^;]*'unsafe-inline'/);
  });

  it("serves wasm with its MIME type", () => {
    expect(mimeType("a/b.wasm")).toBe("application/wasm");
    expect(mimeType("index.HTML")).toBe("text/html; charset=utf-8");
    expect(mimeType("blob.bin")).toBe("application/octet-stream");
  });
});
