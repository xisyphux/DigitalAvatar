import { EventEmitter } from "node:events";
import type { BrowserWindow } from "electron";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PresentationChromeEvent } from "../../electron/presentationChrome.js";
import { createPresentationWebsite, isPresentationPage, isPresentationRequest } from "../../electron/presentationWebsite.js";

const { openChrome } = vi.hoisted(() => ({ openChrome: vi.fn() }));
vi.mock("../../electron/presentationChrome.js", () => ({ openPresentationChrome: openChrome }));
vi.mock("electron", () => ({ app: { focus: vi.fn() } }));

const url = "https://main.akool.com/live-camera";
const site = "akool-live-camera";
const targetId = "demo-target";
const sessionId = "demo-session";
const frameId = "demo-frame";

function stage() {
  const owner = Object.assign(new EventEmitter(), {
    webContents: new EventEmitter(),
    isDestroyed: () => false,
    isMinimized: () => false,
    focus: vi.fn(),
  });
  return { owner, presenter: createPresentationWebsite(owner as unknown as BrowserWindow) };
}

function fakeChrome() {
  const listeners = new Set<(event: PresentationChromeEvent) => void>();
  const emit = (method: string, params: Record<string, unknown>, eventSession = sessionId) => {
    for (const listener of listeners) listener({ method, params, sessionId: eventSession });
  };
  const loaded = (status = 200, pageUrl = url) => {
    emit("Network.responseReceived", { type: "Document", frameId, response: { url: pageUrl, status } });
    emit("Page.domContentEventFired", {});
  };
  const send = vi.fn(async (method: string, _params?: Record<string, unknown>, _session?: string) => {
    if (method === "Target.getTargets") return { targetInfos: [{ targetId, type: "page", url: "about:blank" }] };
    if (method === "Target.attachToTarget") return { sessionId };
    if (method === "Page.getFrameTree") return { frameTree: { frame: { id: frameId } } };
    if (method === "DOMSnapshot.captureSnapshot") return productSnapshot().snapshot;
    if (method === "Page.createIsolatedWorld") return { executionContextId: 1 };
    if (method === "DOM.resolveNode") return { object: { objectId: "heading" } };
    if (method === "Runtime.callFunctionOn") return { result: { value: true } };
    if (method === "Fetch.getResponseBody") return { body: "<p>Live Camera</p>", base64Encoded: false };
    return {};
  });
  const close = vi.fn(async () => {});
  const onEvent = (listener: (event: PresentationChromeEvent) => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  };
  const chrome = { send, close, onEvent, emit, loaded };
  openChrome.mockResolvedValueOnce(chrome);
  return chrome;
}

async function expectNavigation(chrome: ReturnType<typeof fakeChrome>, pageUrl = url) {
  await vi.waitFor(() => expect(chrome.send).toHaveBeenCalledWith("Page.navigate", { url: pageUrl }, sessionId), { interval: 1 });
}

function productSnapshot() {
  const strings = [url, "visible", "hidden"];
  const nodes = { parentIndex: [-1], nodeName: [strings.push("BODY") - 1], backendNodeId: [100] };
  const layout = { nodeIndex: [] as number[], styles: [] as number[][], text: [] as number[] };
  const element = (name: string, parent: number): number => {
    const node = nodes.parentIndex.push(parent) - 1;
    nodes.nodeName.push(strings.push(name) - 1);
    nodes.backendNodeId.push(100 + node);
    return node;
  };
  const text = (value: string, parent: number, visible = true) => {
    layout.nodeIndex.push(element("#text", parent));
    layout.styles.push([visible ? 1 : 2]);
    layout.text.push(strings.push(value) - 1);
  };
  const card = (title: string, description: string, root = 0) => {
    const box = element("DIV", root);
    const heading = element("H6", box);
    text(title, heading);
    text(description, box);
    text("Try now", element("A", box));
    text("Hidden", box, false);
    return 100 + heading;
  };
  card("Streaming Avatar", "Core Functionality: Site chrome", element("NAV", 0));
  card("Real-time Translation", "Summary card");
  const anchors = [
    card("Streaming Avatar", "Core Functionality: Animate a public photo."),
    card("Real-time Translation", "Core Functionality: Translate live speech."),
    card("Live Face Swap", "Core Functionality: Replace a face in a live feed."),
  ];
  return { snapshot: { strings, documents: [{ documentURL: 0, nodes, layout }] }, anchors };
}

describe("presentation Chrome restrictions", () => {
  it("allows the official page and denies localized redirects and foreign pages", () => {
    expect(isPresentationPage(url)).toBe(true);
    expect(isPresentationPage(`${url}/#section`)).toBe(true);
    for (const candidate of [
      "https://user:pass@main.akool.com/live-camera",
      "https://main.akool.com@elsewhere.example/live-camera",
      "https://main.akool.com.example/live-camera",
      "https://main.akool.com:8443/live-camera",
      "http://main.akool.com/live-camera",
      "https://main.akool.com/login",
      "https://main.akool.com/zh-cn/live-camera",
      "https://main.akool.com/live-camera?next=/login",
      "file:///etc/hosts",
    ]) {
      expect(isPresentationPage(candidate), candidate).toBe(false);
    }
  });

  it("limits case previews to their own official page and approved static assets", () => {
    const caseUrl = "https://www.handtalk.me/en/app/";
    const asset = "https://www.handtalk.me/en/wp-content/themes/hand-talk/assets/imgs/video.mp4";
    expect(isPresentationRequest(caseUrl, "GET", "Document", "hand-talk")).toBe(true);
    expect(isPresentationRequest(asset, "GET", "Media", "hand-talk")).toBe(true);
    expect(isPresentationRequest(asset, "GET", "Document", "hand-talk")).toBe(false);
    expect(isPresentationRequest(asset, "POST", "Media", "hand-talk")).toBe(false);
    expect(isPresentationRequest("https://heybondio.com/", "GET", "Document", "hand-talk")).toBe(false);
    expect(isPresentationRequest("https://www.handtalk.me/en/app/?next=anything", "GET", "Document", "hand-talk")).toBe(false);
    expect(isPresentationRequest("https://127.0.0.1/media/a.mp4", "GET", "Media", "hand-talk")).toBe(false);
  });

  it("allows the official page, its assets and only the registered client scripts", () => {
    const video = "https://static.website-files.org/assets/preview.mp4";
    const cdn = "https://ddenxr7gdwm90.cloudfront.net/b/prod/_next/static/chunks";
    expect(isPresentationRequest(url, "GET", "Document")).toBe(true);
    expect(isPresentationRequest(video, "GET", "Media")).toBe(true);
    expect(isPresentationRequest(`${cdn}/a.css`, "GET", "Stylesheet")).toBe(true);
    expect(isPresentationRequest(`${cdn}/a.js`, "GET", "Script")).toBe(true);
    expect(isPresentationRequest(video, "GET", "Document")).toBe(false);
    expect(isPresentationRequest(url, "POST", "Document")).toBe(false);
    expect(isPresentationRequest(video, "GET", "XHR")).toBe(false);
    expect(isPresentationRequest(video, "GET", "Script")).toBe(false);
    expect(isPresentationRequest("https://127.0.0.1/assets/preview.mp4", "GET", "Media")).toBe(false);
  });
});

describe("presentation Chrome lifecycle", () => {
  beforeEach(() => openChrome.mockReset());

  it("opens only one Chrome window, waits for document readiness and restores PPT on close", async () => {
    const { presenter, owner } = stage();
    const chrome = fakeChrome();
    expect(await presenter.show("https://elsewhere.example")).toBe(false);
    const opening = presenter.show(site);
    expect(presenter.show(site)).toBe(opening);
    await expectNavigation(chrome);
    expect(openChrome).toHaveBeenCalledTimes(1);
    expect(chrome.send).not.toHaveBeenCalledWith("Page.bringToFront", {}, sessionId);
    chrome.loaded();
    await expect(opening).resolves.toBe(true);
    expect(chrome.send).toHaveBeenCalledWith("Page.bringToFront", {}, sessionId);
    await presenter.show(null);
    expect(chrome.close).toHaveBeenCalledTimes(1);
    expect(owner.focus).toHaveBeenCalledTimes(1);
  });

  it("replaces the previous preview and keeps its DOM private from narration reads", async () => {
    const { presenter, owner } = stage();
    const first = fakeChrome();
    const frame = presenter.show("heybondio");
    const frameUrl = "https://heybondio.com/";
    await expectNavigation(first, frameUrl);
    first.loaded(200, frameUrl);
    await expect(frame).resolves.toBe(true);
    await expect(presenter.websiteSections(site)).resolves.toEqual([]);

    const second = fakeChrome();
    const handTalk = presenter.show("hand-talk");
    const handTalkUrl = "https://www.handtalk.me/en/app/";
    await expectNavigation(second, handTalkUrl);
    expect(first.close).toHaveBeenCalledTimes(1);
    expect(owner.focus).not.toHaveBeenCalled();
    second.loaded(200, handTalkUrl);
    await expect(handTalk).resolves.toBe(true);
    await presenter.show(null);
    expect(second.close).toHaveBeenCalledTimes(1);
    expect(owner.focus).toHaveBeenCalledTimes(1);
  });

  it("cancels setup without showing a late document", async () => {
    const { presenter } = stage();
    const chrome = fakeChrome();
    const opening = presenter.show(site);
    await expectNavigation(chrome);
    await presenter.show(null);
    chrome.loaded();
    await expect(opening).resolves.toBe(false);
    expect(chrome.close).toHaveBeenCalledTimes(1);
    expect(chrome.send).not.toHaveBeenCalledWith("Page.bringToFront", {}, sessionId);
  });

  it("keeps PPT visible when Chrome is absent or the document fails to load", async () => {
    const { presenter } = stage();
    openChrome.mockRejectedValueOnce(new Error("Google Chrome unavailable"));
    await expect(presenter.show(site)).resolves.toBe(false);
    const chrome = fakeChrome();
    const opening = presenter.show(site);
    await expectNavigation(chrome);
    chrome.loaded(503);
    await expect(opening).resolves.toBe(false);
    expect(chrome.close).toHaveBeenCalledTimes(1);
  });

  it("uses the English main document, strips private headers and blocks subframes", async () => {
    const { presenter } = stage();
    const chrome = fakeChrome();
    const opening = presenter.show(site);
    await expectNavigation(chrome);
    const request = { url, method: "GET", headers: {
      "accept-language": "zh-CN,zh;q=0.9", Authorization: "test", Cookie: "test", Referer: "test", Accept: "*/*",
    } };
    chrome.emit("Fetch.requestPaused", { requestId: "main", request, resourceType: "Document", frameId });
    expect(chrome.send).toHaveBeenCalledWith("Fetch.continueRequest", {
      requestId: "main", headers: [{ name: "Accept", value: "*/*" }, { name: "Accept-Language", value: "en-US,en;q=0.9" }],
      interceptResponse: true,
    }, sessionId);
    chrome.emit("Fetch.requestPaused", { requestId: "child", request, resourceType: "Document", frameId: "subframe" });
    expect(chrome.send).toHaveBeenCalledWith("Fetch.failRequest", {
      requestId: "child", errorReason: "BlockedByClient",
    }, sessionId);
    chrome.emit("Fetch.requestPaused", {
      requestId: "redirect", request: { ...request, url: "https://main.akool.com/zh-cn/live-camera" },
      resourceType: "Document", frameId,
    });
    expect(chrome.send).toHaveBeenCalledWith("Fetch.failRequest", {
      requestId: "redirect", errorReason: "BlockedByClient",
    }, sessionId);
    const responseHeaders = [
      { name: "Content-Type", value: "text/html; charset=utf-8" },
      { name: "Content-Security-Policy", value: "base-uri 'self'" },
    ];
    chrome.emit("Fetch.requestPaused", {
      requestId: "response", request, resourceType: "Document", frameId, responseStatusCode: 200,
      responseHeaders: [...responseHeaders, { name: "Content-Encoding", value: "gzip" }],
    });
    await vi.waitFor(() => expect(chrome.send).toHaveBeenCalledWith("Fetch.fulfillRequest", {
      requestId: "response", responseCode: 200, body: Buffer.from("<p>Live Camera</p>").toString("base64"),
      responseHeaders: [...responseHeaders, {
        name: "Content-Security-Policy",
        value: "sandbox allow-scripts allow-same-origin; frame-src 'none'; worker-src 'none'; connect-src 'none'",
      }],
    }, sessionId), { interval: 1 });
    chrome.emit("Fetch.requestPaused", {
      requestId: "partial", request, resourceType: "Document", frameId, responseStatusCode: 206, responseHeaders,
    });
    await vi.waitFor(() => expect(chrome.send).toHaveBeenCalledWith("Fetch.failRequest",
      { requestId: "partial", errorReason: "BlockedByClient" }, sessionId), { interval: 1 });
    await presenter.show(null);
    await expect(opening).resolves.toBe(false);
  });

  it("reads public descriptions and scrolls to the corresponding native DOM nodes", async () => {
    const { presenter, owner } = stage();
    const chrome = fakeChrome();
    await expect(presenter.websiteSections(site)).resolves.toEqual([]);
    const opening = presenter.show(site);
    await expectNavigation(chrome);
    chrome.loaded();
    await expect(opening).resolves.toBe(true);
    await expect(presenter.websiteSections("https://elsewhere.example")).resolves.toEqual([]);
    const first = await presenter.websiteSections(site);
    expect(first).toEqual([
      { title: "Streaming Avatar", text: "Animate a public photo." },
      { title: "Real-time Translation", text: "Translate live speech." },
      { title: "Live Face Swap", text: "Replace a face in a live feed." },
    ]);
    await expect(presenter.websiteSections(site)).resolves.toEqual(first);
    for (const invalid of [-1, 3, 1.5, "1", NaN]) {
      await expect(presenter.scrollWebsite(site, invalid)).resolves.toBe(false);
    }
    await expect(presenter.scrollWebsite(site, 1)).resolves.toBe(true);
    expect(chrome.send.mock.calls.filter(([method]) => method === "DOMSnapshot.captureSnapshot" || method === "DOM.resolveNode")).toEqual([
      ["DOMSnapshot.captureSnapshot", { computedStyles: ["visibility"] }, sessionId],
      ["DOM.resolveNode", { backendNodeId: productSnapshot().anchors[1], executionContextId: 1 }, sessionId],
    ]);
    expect(chrome.send).toHaveBeenCalledWith("Runtime.callFunctionOn", expect.objectContaining({
      objectId: "heading", functionDeclaration: expect.stringContaining('block: "center"'),
    }), sessionId);
    expect(chrome.send).toHaveBeenCalledWith("Overlay.highlightNode", expect.objectContaining({
      backendNodeId: productSnapshot().anchors[1]! - 1,
    }), sessionId);
    owner.webContents.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
    expect(chrome.close).toHaveBeenCalledTimes(1);
    await expect(presenter.scrollWebsite(site, 1)).resolves.toBe(false);
  });

  it("discards content returned after the Chrome demo was closed", async () => {
    const { presenter } = stage();
    const chrome = fakeChrome();
    const opening = presenter.show(site);
    await expectNavigation(chrome);
    chrome.loaded();
    await expect(opening).resolves.toBe(true);
    let finish = () => {};
    chrome.send.mockImplementationOnce(() => new Promise((resolve) => {
      finish = () => resolve(productSnapshot().snapshot);
    }));
    const captured = presenter.websiteSections(site);
    await presenter.show(null);
    finish();
    await expect(captured).resolves.toEqual([]);
  });
});
