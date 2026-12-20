import { app, type BrowserWindow } from "electron";
import { isPresentationWebsitePreviewSite, type PresentationWebsiteSection, type PresentationWebsiteSite } from "./api.js";
import { openPresentationChrome, type PresentationChrome } from "./presentationChrome.js";
import { isPresentationPreviewAsset, presentationPreviewUrl } from "./presentationWebsitePreviews.js";

const SITE = "akool-live-camera";
const PAGE_URL = "https://main.akool.com/live-camera";
const PAGE_ORIGIN = "https://main.akool.com";
const LOAD_TIMEOUT_MS = 10_500;
const CONTENT_SECURITY_POLICY = "sandbox allow-scripts allow-same-origin; frame-src 'none'; worker-src 'none'; connect-src 'none'";
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
const STATIC_TYPES = new Set(["Stylesheet", "Image", "Font", "Media"]);
const PRODUCT_HEADINGS = new Set(["streaming avatar", "real-time translation", "live face swap"]);
const NON_EDITORIAL_TAGS = new Set(["A", "ASIDE", "BUTTON", "FOOTER", "FORM", "HEADER", "NAV", "NOSCRIPT", "SCRIPT", "STYLE"]);

function parseHttpsUrl(value: string): URL | null {
  const url = URL.parse(value);
  return url?.protocol === "https:" && !url.port && !url.username && !url.password ? url : null;
}

function websiteUrl(site: PresentationWebsiteSite): string {
  return site === SITE ? PAGE_URL : presentationPreviewUrl(site);
}

export function isPresentationPage(value: string, site: PresentationWebsiteSite = SITE): boolean {
  const url = parseHttpsUrl(value);
  if (site === SITE) return url?.origin === PAGE_ORIGIN && !url.search &&
    (url.pathname === "/live-camera" || url.pathname === "/live-camera/");
  const registered = new URL(presentationPreviewUrl(site));
  return url?.origin === registered.origin && !url.search &&
    url.pathname.replace(/\/$/, "") === registered.pathname.replace(/\/$/, "");
}

export function isPresentationRequest(value: string, method: string, resourceType: string, site: PresentationWebsiteSite = SITE): boolean {
  if (method !== "GET" && method !== "HEAD") return false;
  if (resourceType === "Document") return isPresentationPage(value, site);
  const url = parseHttpsUrl(value);
  if (!url) return false;
  if (site !== SITE) return STATIC_TYPES.has(resourceType) && isPresentationPreviewAsset(site, url, resourceType);
  if (url.origin === "https://ddenxr7gdwm90.cloudfront.net" && url.pathname.startsWith("/b/prod/_next/static/")) {
    return STATIC_TYPES.has(resourceType) || resourceType === "Script";
  }
  return STATIC_TYPES.has(resourceType) && (
    (url.origin === PAGE_ORIGIN && resourceType === "Image" && url.pathname === "/favicon.ico") ||
    (url.origin === "https://static.website-files.org" && url.pathname.startsWith("/assets/"))
  );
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
  cardNodeId: number;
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
    sections.push({
      title, text: Array.from(text).slice(0, 1000).join(""), backendNodeId,
      cardNodeId: nodes.backendNodeId[parent(index)] ?? backendNodeId,
    });
    found.add(key);
    if (sections.length === PRODUCT_HEADINGS.size) break;
  }
  return sections;
}

interface OpenWebsite {
  site: PresentationWebsiteSite;
  cancel: AbortController;
  result: Promise<boolean>;
  chrome?: PresentationChrome;
  sessionId?: string;
  frameId?: string;
  stopEvents?: () => void;
  ready: boolean;
  sections?: Promise<WebsiteAnchor[]>;
}

interface ChromeTarget {
  targetId: string;
  type: string;
  url: string;
}

interface PausedRequest {
  requestId: string;
  frameId: string;
  resourceType: string;
  request: { url: string; method: string; headers: Record<string, string> };
  responseStatusCode?: number;
  responseErrorReason?: string;
  responseHeaders?: { name: string; value: string }[];
}

async function applyDocumentPolicy(chrome: PresentationChrome, sessionId: string, event: PausedRequest,
  site: PresentationWebsiteSite): Promise<void> {
  const { requestId, responseStatusCode, responseHeaders } = event;
  if (responseStatusCode !== 200) {
    const location = responseHeaders?.find(({ name }) => name.toLowerCase() === "location");
    const destination = location && URL.parse(location.value, event.request.url);
    if (!REDIRECT_STATUSES.has(responseStatusCode ?? 0) || !destination || !isPresentationPage(destination.href, site)) {
      throw new Error("Chrome document response is not allowed");
    }
    await chrome.send("Fetch.continueResponse", { requestId }, sessionId);
    return;
  }
  if (!responseHeaders) throw new Error("Chrome document response is missing headers");
  const { body, base64Encoded } = await chrome.send<{ body: string; base64Encoded: boolean }>(
    "Fetch.getResponseBody", { requestId }, sessionId,
  );
  // Supplying the decoded body makes Chrome parse the appended policy as a new response.
  // Reusing the original response body only updates the visible header list in DevTools.
  const originalHeaders = responseHeaders.filter(({ name }) =>
    !["content-encoding", "content-length", "transfer-encoding"].includes(name.toLowerCase()),
  );
  await chrome.send("Fetch.fulfillRequest", {
    requestId,
    responseCode: responseStatusCode,
    responseHeaders: [...originalHeaders, { name: "Content-Security-Policy", value: CONTENT_SECURITY_POLICY }],
    body: base64Encoded ? body : Buffer.from(body, "utf8").toString("base64"),
  }, sessionId);
}

function respondToRequest(chrome: PresentationChrome, sessionId: string, frameId: string, event: PausedRequest,
  site: PresentationWebsiteSite): void {
  const { requestId, request, resourceType } = event;
  const blockRequest = () => chrome.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" }, sessionId)
    .catch(() => {});
  if (!isPresentationRequest(request.url, request.method, resourceType, site) ||
      (resourceType === "Document" && event.frameId !== frameId)) {
    void blockRequest();
    return;
  }
  if (event.responseStatusCode !== undefined || event.responseErrorReason !== undefined) {
    void applyDocumentPolicy(chrome, sessionId, event, site).catch(blockRequest);
    return;
  }
  const publicHeaders = Object.entries(request.headers).filter(([name]) =>
    !["authorization", "cookie", "referer", "proxy-authorization"].includes(name.toLowerCase()),
  );
  // The three function headings are read from the English page even on a Chinese system.
  const headers = (resourceType === "Document"
    ? [...publicHeaders.filter(([name]) => name.toLowerCase() !== "accept-language"), ["Accept-Language", "en-US,en;q=0.9"]]
    : publicHeaders).map(([name, value]) => ({ name, value }));
  void chrome.send("Fetch.continueRequest", {
    requestId, headers, ...(resourceType === "Document" ? { interceptResponse: true } : {}),
  }, sessionId).catch(() => {});
}

async function scrollToSection(chrome: PresentationChrome, sessionId: string, frameId: string, section: WebsiteAnchor): Promise<void> {
  const { executionContextId } = await chrome.send<{ executionContextId: number }>(
    "Page.createIsolatedWorld", { frameId, worldName: "DigitalAvatar presentation" }, sessionId,
  );
  const { object: { objectId } } = await chrome.send<{ object: { objectId: string } }>(
    "DOM.resolveNode", { backendNodeId: section.backendNodeId, executionContextId }, sessionId,
  );
  try {
    // A heading may already be at the bottom of the viewport. Center it so the following copy is visible.
    const { result } = await chrome.send<{ result: { value?: boolean } }>("Runtime.callFunctionOn", {
      objectId,
      functionDeclaration: `function () {
        if (!this.isConnected) return false;
        this.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
        return true;
      }`,
      returnByValue: true,
    }, sessionId);
    if (result.value !== true) throw new Error("Chrome section no longer available");
  } finally {
    void chrome.send("Runtime.releaseObject", { objectId }, sessionId).catch(() => {});
  }
  // On a wide viewport two cards can share a row. Outline only the card being narrated.
  void chrome.send("Overlay.highlightNode", {
    backendNodeId: section.cardNodeId,
    highlightConfig: {
      borderColor: { r: 0, g: 120, b: 180, a: 1 },
      contentColor: { r: 0, g: 120, b: 180, a: 0.12 },
      showInfo: false,
    },
  }, sessionId).catch(() => {});
}

export function createPresentationWebsite(owner: BrowserWindow) {
  let current: OpenWebsite | null = null;
  let closing = Promise.resolve();

  function close(restoreFocus: boolean): Promise<void> {
    const page = current;
    if (!page) return closing;
    current = null;
    page.stopEvents?.();
    page.cancel.abort();
    closing = (page.chrome
      ? page.chrome.close()
      : page.result.then(() => {})).then(() => {
      if (!restoreFocus || !page.chrome || current || owner.isDestroyed()) return;
      if (process.platform === "darwin") app.focus({ steal: true });
      if (owner.isMinimized()) owner.restore();
      owner.focus();
    });
    return closing;
  }

  function activePage(site: unknown) {
    const page = current;
    return site === SITE && page?.site === SITE && page.ready && page.chrome && page.sessionId && page.frameId && !owner.isDestroyed()
      ? { page, chrome: page.chrome, sessionId: page.sessionId, frameId: page.frameId }
      : null;
  }

  async function captureSections(chrome: PresentationChrome, sessionId: string): Promise<WebsiteAnchor[]> {
    try {
      const snapshot = await chrome.send<DomSnapshot>("DOMSnapshot.captureSnapshot", {
        computedStyles: ["visibility"],
      }, sessionId);
      return readProductSections(snapshot);
    } catch {
      return [];
    }
  }

  async function load(page: OpenWebsite, previousClose: Promise<void>): Promise<boolean> {
    const { site, cancel: { signal } } = page;
    const timer = setTimeout(() => page.cancel.abort(), LOAD_TIMEOUT_MS);
    let completeDocument = (_ready: boolean) => {};
    const documentReady = new Promise<boolean>((resolve) => { completeDocument = resolve; });
    const onAbort = () => completeDocument(false);
    signal.addEventListener("abort", onAbort, { once: true });
    try {
      await previousClose;
      if (signal.aborted) return false;
      const chrome = await openPresentationChrome(signal);
      page.chrome = chrome;
      if (signal.aborted) {
        await chrome.close();
        return false;
      }
      const { targetInfos } = await chrome.send<{ targetInfos: ChromeTarget[] }>("Target.getTargets");
      const target = targetInfos.find(({ type, url }) => type === "page" && url === "about:blank");
      if (!target) return false;
      const { targetId } = target;
      const { sessionId } = await chrome.send<{ sessionId: string }>("Target.attachToTarget", { targetId, flatten: true });
      const { frameTree: { frame: { id: frameId } } } = await chrome.send<{ frameTree: { frame: { id: string } } }>(
        "Page.getFrameTree", {}, sessionId,
      );
      page.sessionId = sessionId;
      page.frameId = frameId;
      let committed = false;
      page.stopEvents = chrome.onEvent(({ method, params, sessionId: eventSession }) => {
        if (current !== page || !params) return;
        if (method === "Target.targetDestroyed" && params.targetId === targetId) {
          void close(false);
          return;
        }
        if (method === "Target.targetCreated") {
          const info = params.targetInfo as ChromeTarget;
          if (info.type === "page" && info.targetId !== targetId) {
            void chrome.send("Target.closeTarget", { targetId: info.targetId }).catch(() => {});
          }
          return;
        }
        if (eventSession !== sessionId) return;
        if (method === "Fetch.requestPaused") {
          respondToRequest(chrome, sessionId, frameId, params as unknown as PausedRequest, site);
        } else if (method === "Fetch.authRequired") {
          void chrome.send("Fetch.continueWithAuth", {
            requestId: params.requestId,
            authChallengeResponse: { response: "CancelAuth" },
          }, sessionId).catch(() => {});
        } else if (method === "Page.javascriptDialogOpening") {
          void chrome.send("Page.handleJavaScriptDialog", { accept: false }, sessionId).catch(() => {});
        } else if (method === "Network.responseReceived" && params.type === "Document" && params.frameId === frameId) {
          const response = params.response as { url: string; status: number };
          committed = isPresentationPage(response.url, site) && response.status === 200;
          if (!committed) completeDocument(false);
        } else if (method === "Page.frameNavigated") {
          const frame = params.frame as { id: string; url: string };
          if (frame.id === frameId && !isPresentationPage(frame.url, site)) void close(true);
        } else if (method === "Page.navigatedWithinDocument" && params.frameId === frameId &&
                   typeof params.url === "string" && !isPresentationPage(params.url, site)) {
          void close(true);
        } else if (method === "Page.domContentEventFired" && committed) {
          completeDocument(true);
        }
      });
      await Promise.all([
        chrome.send("Target.setDiscoverTargets", { discover: true }),
        chrome.send("Browser.setDownloadBehavior", { behavior: "deny" }),
        chrome.send("Page.enable", {}, sessionId),
        chrome.send("DOM.enable", {}, sessionId).then(() => chrome.send("Overlay.enable", {}, sessionId)),
        chrome.send("Network.enable", {}, sessionId),
        chrome.send("Network.setBypassServiceWorker", { bypass: true }, sessionId),
        chrome.send("Fetch.enable", { handleAuthRequests: true }, sessionId),
        // The case pages are previews of public, server-rendered material. Their marketing scripts are unnecessary.
        ...(site === SITE ? [] : [chrome.send("Emulation.setScriptExecutionDisabled", { value: true }, sessionId)]),
      ]);
      if (signal.aborted) return false;
      const navigation = await chrome.send<{ errorText?: string }>("Page.navigate", { url: websiteUrl(site) }, sessionId);
      if (navigation.errorText || !(await documentReady) || signal.aborted || owner.isDestroyed()) return false;
      await chrome.send("Page.bringToFront", {}, sessionId);
      page.ready = current === page && !signal.aborted;
      return page.ready;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
      if (current === page && !page.ready) void close(true);
    }
  }

  owner.once("closed", () => void close(false));
  owner.webContents.on("render-process-gone", () => void close(false));
  owner.webContents.on("did-start-navigation", ({ isMainFrame, isSameDocument }) => {
    if (isMainFrame && !isSameDocument) void close(false);
  });

  return {
    async websiteSections(site: unknown): Promise<PresentationWebsiteSection[]> {
      const active = activePage(site);
      if (!active) return [];
      const { page, chrome, sessionId } = active;
      const sections = await (page.sections ??= captureSections(chrome, sessionId));
      return activePage(site)?.page === page ? sections.map(({ title, text }) => ({ title, text })) : [];
    },
    async scrollWebsite(site: unknown, index: unknown): Promise<boolean> {
      const active = activePage(site);
      if (!active || typeof index !== "number" || !Number.isInteger(index) ||
          index < 0 || index >= PRODUCT_HEADINGS.size) return false;
      const { page, chrome, sessionId, frameId } = active;
      const section = (await (page.sections ??= captureSections(chrome, sessionId)))[index];
      if (!section || activePage(site)?.page !== page) return false;
      try {
        await scrollToSection(chrome, sessionId, frameId, section);
      } catch {
        // Hydration can replace nodes between the initial read and an individual segment.
        const refreshed = (await captureSections(chrome, sessionId)).find(({ title }) => title === section.title);
        if (!refreshed || activePage(site)?.page !== page) return false;
        try {
          await scrollToSection(chrome, sessionId, frameId, refreshed);
        } catch {
          return false;
        }
      }
      return activePage(site)?.page === page;
    },
    show(site: unknown): Promise<boolean> {
      if (site === null) return close(true).then(() => false);
      if (typeof site !== "string" || (site !== SITE && !isPresentationWebsitePreviewSite(site)) || owner.isDestroyed()) {
        return Promise.resolve(false);
      }
      if (current?.site === site) return current.result;
      if (current) void close(false);
      const newPage: OpenWebsite = { site, cancel: new AbortController(), result: Promise.resolve(false), ready: false };
      current = newPage;
      newPage.result = load(newPage, closing);
      return newPage.result;
    },
  };
}
