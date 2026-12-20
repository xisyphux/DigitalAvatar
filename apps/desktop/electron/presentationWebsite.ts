import { once } from "node:events";
import { session, WebContentsView, type BrowserWindow, type Rectangle, type Session, type WebContents } from "electron";
import type { PresentationWebsiteBounds, PresentationWebsiteSection, PresentationWebsiteSite } from "./api.js";

const SITE: PresentationWebsiteSite = "akool-live-camera";
const PAGE_URL = "https://main.akool.com/live-camera";
const PAGE_ORIGIN = "https://main.akool.com";
const LOAD_TIMEOUT_MS = 12_000;
const DOM_TIMEOUT_MS = 2_000;
const STATIC_TYPES = new Set(["stylesheet", "image", "font", "media"]);
const PRODUCT_HEADINGS = new Set(["streaming avatar", "real-time translation", "live face swap"]);
const NON_EDITORIAL_TAGS = new Set(["A", "ASIDE", "BUTTON", "FOOTER", "FORM", "HEADER", "NAV", "NOSCRIPT", "SCRIPT", "STYLE"]);

function parseHttpsUrl(value: string): URL | null {
  const url = URL.parse(value);
  return url?.protocol === "https:" && !url.port && !url.username && !url.password ? url : null;
}

export function isPresentationPage(value: string): boolean {
  const url = parseHttpsUrl(value);
  return url?.origin === PAGE_ORIGIN && !url.search &&
    (url.pathname === "/live-camera" || url.pathname === "/live-camera/");
}

export function isPresentationRequest(value: string, method: string, resourceType: string): boolean {
  if (method !== "GET" && method !== "HEAD") return false;
  if (resourceType === "mainFrame") return isPresentationPage(value);
  if (!STATIC_TYPES.has(resourceType)) return false;
  const url = parseHttpsUrl(value);
  if (!url) return false;
  return (url.origin === PAGE_ORIGIN && resourceType === "image" && url.pathname === "/favicon.ico") ||
    (url.origin === "https://static.website-files.org" && url.pathname.startsWith("/assets/")) ||
    (url.origin === "https://ddenxr7gdwm90.cloudfront.net" && url.pathname.startsWith("/b/prod/_next/static/"));
}

function finiteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function fitWebsiteBounds(value: unknown, viewport: Pick<Rectangle, "width" | "height">): Rectangle | null {
  if (!value || typeof value !== "object") return null;
  const { x, y, width, height } = value as Record<keyof PresentationWebsiteBounds, unknown>;
  if (!finiteNumber(x) || !finiteNumber(y) || !finiteNumber(width) || !finiteNumber(height) || width <= 0 || height <= 0) {
    return null;
  }
  const left = Math.max(0, Math.ceil(x));
  const top = Math.max(0, Math.ceil(y));
  const right = Math.min(viewport.width, Math.floor(x + width));
  const bottom = Math.min(viewport.height, Math.floor(y + height));
  if (right <= left || bottom <= top) return null;
  return { x: left, y: top, width: right - left, height: bottom - top };
}

/** The browser's flattened layout snapshot. Strings and node indices are table references. */
interface DomSnapshot {
  strings: string[];
  documents: {
    documentURL: number;
    nodes: { parentIndex: number[]; nodeName: number[]; backendNodeId: number[] };
    layout: { nodeIndex: number[]; styles: number[][]; text: number[] };
  }[];
}

interface WebsiteAnchor extends PresentationWebsiteSection {
  backendNodeId: number;
}

function compactText(value: string): string {
  return value.replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, " ").replace(/\s+/g, " ").trim();
}

function readProductSections(snapshot: DomSnapshot): WebsiteAnchor[] {
  const { documents, strings } = snapshot;
  const document = documents[0];
  if (!document || !isPresentationPage(strings[document.documentURL] ?? "")) return [];
  const { nodes, layout } = document;
  const names = nodes.nodeName.map((index) => strings[index] ?? "");
  const parent = (index: number) => nodes.parentIndex[index] ?? -1;
  const exposed: boolean[] = [];
  for (let index = 0; index < names.length; index++) {
    // Snapshot nodes are in tree order. Skip editorially unrelated ancestors as well as their children.
    exposed.push(!NON_EDITORIAL_TAGS.has(names[index] ?? "") && exposed[parent(index)] !== false);
  }
  const rendered = layout.nodeIndex.flatMap((node, row) => {
    if (!exposed[node] || strings[layout.styles[row]?.[0] ?? -1] !== "visible") return [];
    const text = compactText(strings[layout.text[row] ?? -1] ?? "");
    return text ? [{ node, text }] : [];
  });
  const textWithin = (ancestor: number) => rendered.filter(({ node }) => {
    for (let current = node; current > ancestor; current = parent(current)) {
      if (parent(current) === ancestor) return true;
    }
    return node === ancestor;
  }).map(({ text }) => text).join(" ");

  const found = new Set<string>();
  const sections: WebsiteAnchor[] = [];
  for (const [index, name] of names.entries()) {
    if (!exposed[index] || !/^H[1-6]$/.test(name)) continue;
    const title = textWithin(index);
    const key = title.toLowerCase().replace(/[‐‑–—]/g, "-");
    if (!PRODUCT_HEADINGS.has(key) || found.has(key)) continue;
    const card = textWithin(parent(index));
    // The page also repeats some names in summary cards. Use the full product description below the heading.
    const copy = card.startsWith(title) ? card.slice(title.length).trim() : "";
    const backendNodeId = nodes.backendNodeId[index];
    if (!copy.startsWith("Core Functionality:") || backendNodeId === undefined) continue;
    const text = copy.slice("Core Functionality:".length).trim();
    if (!text) continue;
    sections.push({ title, text: Array.from(text).slice(0, 1000).join(""), backendNodeId });
    found.add(key);
    if (sections.length === PRODUCT_HEADINGS.size) break;
  }
  return sections;
}

/** Uses only fixed Chromium DOM commands. Remote scripts stay disabled and no JavaScript is evaluated. */
async function withWebsiteDom<T>(contents: WebContents, run: () => Promise<T>): Promise<T | null> {
  if (contents.isDestroyed() || contents.debugger.isAttached()) return null;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  let attached = false;
  try {
    contents.debugger.attach("1.3");
    attached = true;
    return await Promise.race([
      run(),
      new Promise<null>((resolve) => { timeout = setTimeout(() => resolve(null), DOM_TIMEOUT_MS); }),
    ]);
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
    if (attached && !contents.isDestroyed() && contents.debugger.isAttached()) contents.debugger.detach();
  }
}

let websiteSession: Session | undefined;

function getWebsiteSession(): Session {
  if (websiteSession) return websiteSession;
  // This partition is in-memory and never shares the desktop app's session or preload.
  const isolated = session.fromPartition("da-presentation-website", { cache: false });
  isolated.setPermissionCheckHandler(() => false);
  isolated.setPermissionRequestHandler((_contents, _permission, reply) => reply(false));
  isolated.setDevicePermissionHandler(() => false);
  isolated.setDisplayMediaRequestHandler((_request, reply) => reply(null));
  isolated.on("will-download", (event) => event.preventDefault());
  isolated.webRequest.onBeforeRequest(({ url, method, resourceType }, reply) => {
    reply({ cancel: !isPresentationRequest(url, method, resourceType) });
  });
  isolated.webRequest.onBeforeSendHeaders(({ url, resourceType, requestHeaders }, reply) => {
    // AKOOL redirects other locales, while the allowlist and section titles use its English page.
    const englishPage = resourceType === "mainFrame" && isPresentationPage(url);
    const publicHeaders = Object.fromEntries(Object.entries(requestHeaders).filter(([name]) => {
      const header = name.toLowerCase();
      return !["authorization", "cookie", "referer"].includes(header) && !(englishPage && header === "accept-language");
    }));
    if (englishPage) publicHeaders["Accept-Language"] = "en-US,en;q=0.9";
    reply({ requestHeaders: publicHeaders });
  });
  websiteSession = isolated;
  return isolated;
}

interface OpenWebsite {
  view: WebContentsView;
  requestedBounds: unknown;
  cancel: AbortController;
  committed: boolean;
  attached: boolean;
  result: Promise<boolean>;
  sections?: Promise<WebsiteAnchor[]>;
}

export function createPresentationWebsite(owner: BrowserWindow) {
  let current: OpenWebsite | null = null;

  function close(): void {
    const page = current;
    if (!page) return;
    current = null;
    page.cancel.abort();
    if (page.attached && !owner.isDestroyed()) owner.contentView.removeChildView(page.view);
    if (!page.view.webContents.isDestroyed()) page.view.webContents.close({ waitForBeforeUnload: false });
  }

  function updateBounds(): void {
    if (!current?.attached || owner.isDestroyed()) return;
    const bounds = fitWebsiteBounds(current.requestedBounds, owner.getContentBounds());
    if (bounds) current.view.setBounds(bounds);
    current.view.setVisible(bounds !== null);
  }

  function activePage(site: unknown): OpenWebsite | null {
    if (site !== SITE || !current?.attached || !current.committed || owner.isDestroyed() ||
        !current.view.getVisible()) return null;
    const { webContents } = current.view;
    return !webContents.isDestroyed() && isPresentationPage(webContents.getURL()) ? current : null;
  }

  function captureSections(page: OpenWebsite): Promise<WebsiteAnchor[]> {
    const contents = page.view.webContents;
    return page.sections ??= withWebsiteDom(contents, async () => {
      const snapshot: DomSnapshot = await contents.debugger.sendCommand("DOMSnapshot.captureSnapshot", {
        computedStyles: ["visibility"],
      });
      return readProductSections(snapshot);
    }).then((sections) => sections ?? []);
  }

  async function load(page: OpenWebsite): Promise<boolean> {
    const timeout = setTimeout(() => {
      if (current === page) close();
    }, LOAD_TIMEOUT_MS);
    try {
      const contents = page.view.webContents;
      const domReady = once(contents, "dom-ready", { signal: page.cancel.signal });
      void contents.loadURL(PAGE_URL).catch(() => {
        if (current === page && !page.attached) close();
      });
      // The page is usable once its document is ready. Video metadata and other assets can load later.
      await domReady;
      if (current !== page || !page.committed || owner.isDestroyed() || contents.isDestroyed() || !isPresentationPage(contents.getURL())) {
        return false;
      }
      const bounds = fitWebsiteBounds(page.requestedBounds, owner.getContentBounds());
      if (!bounds) return false;
      page.view.setBounds(bounds);
      owner.contentView.addChildView(page.view);
      page.attached = true;
      return true;
    } catch {
      return false;
    } finally {
      clearTimeout(timeout);
      if (current === page && !page.attached) close();
    }
  }

  owner.on("resize", updateBounds);
  owner.once("closed", close);
  owner.webContents.on("render-process-gone", close);
  owner.webContents.on("did-start-navigation", ({ isMainFrame, isSameDocument }) => {
    if (isMainFrame && !isSameDocument) close();
  });

  return {
    async websiteSections(site: unknown): Promise<PresentationWebsiteSection[]> {
      const page = activePage(site);
      if (!page) return [];
      const sections = await captureSections(page);
      return activePage(site) === page ? sections.map(({ title, text }) => ({ title, text })) : [];
    },
    async scrollWebsite(site: unknown, index: unknown): Promise<boolean> {
      const page = activePage(site);
      if (!page || typeof index !== "number" || !Number.isInteger(index) ||
          index < 0 || index >= PRODUCT_HEADINGS.size) return false;
      // After overlays or a visibility change the stage may have reopened while the same section is speaking.
      const section = (await captureSections(page))[index];
      if (!section || activePage(site) !== page) return false;
      const contents = page.view.webContents;
      const scrolled = await withWebsiteDom(contents, async () => {
        await contents.debugger.sendCommand("DOM.scrollIntoViewIfNeeded", { backendNodeId: section.backendNodeId });
        return true;
      });
      return scrolled === true && activePage(site) === page;
    },
    show(site: unknown, bounds: unknown): Promise<boolean> {
      if (site === null) {
        close();
        return Promise.resolve(false);
      }
      if (site !== SITE || owner.isDestroyed()) return Promise.resolve(false);
      if (!fitWebsiteBounds(bounds, owner.getContentBounds())) {
        close();
        return Promise.resolve(false);
      }
      if (current) {
        current.requestedBounds = bounds;
        updateBounds();
        return current.result;
      }

      let view: WebContentsView;
      try {
        view = new WebContentsView({ webPreferences: {
          session: getWebsiteSession(),
          sandbox: true,
          contextIsolation: true,
          nodeIntegration: false,
          webSecurity: true,
          javascript: false,
          devTools: false,
          disableDialogs: true,
          autoplayPolicy: "user-gesture-required",
        } });
      } catch {
        return Promise.resolve(false);
      }
      const contents = view.webContents;
      const page: OpenWebsite = {
        view,
        requestedBounds: bounds,
        cancel: new AbortController(),
        committed: false,
        attached: false,
        result: Promise.resolve(false),
      };
      current = page;
      const closeThisPage = () => {
        if (current === page) close();
      };
      const blockNavigation = (event: { isMainFrame: boolean; url: string; preventDefault(): void }) => {
        if (!event.isMainFrame || !isPresentationPage(event.url)) event.preventDefault();
      };
      contents.setAudioMuted(true);
      contents.setWindowOpenHandler(() => ({ action: "deny" }));
      contents.on("will-frame-navigate", blockNavigation);
      contents.on("will-redirect", blockNavigation);
      contents.on("did-navigate", (_event, url, status) => {
        page.committed = isPresentationPage(url) && status >= 200 && status < 300;
        if (!page.committed) closeThisPage();
      });
      contents.on("did-navigate-in-page", (_event, url, isMainFrame) => {
        if (isMainFrame && !isPresentationPage(url)) closeThisPage();
      });
      contents.on("login", (event, _details, _authInfo, reply) => {
        event.preventDefault();
        reply();
      });
      contents.on("select-client-certificate", (event) => event.preventDefault());
      contents.once("render-process-gone", closeThisPage);
      contents.once("unresponsive", closeThisPage);
      contents.once("destroyed", closeThisPage);
      page.result = load(page);
      return page.result;
    },
  };
}
