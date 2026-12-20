import { EventEmitter } from "node:events";
import type { BrowserWindow, Rectangle, Session } from "electron";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createPresentationWebsite, fitWebsiteBounds, isPresentationPage, isPresentationRequest } from "../../electron/presentationWebsite.js";

interface TestView {
  webContents: EventEmitter & {
    finishLoad(): void;
    close(): void;
    debugger: {
      isAttached(): boolean;
      attach: ReturnType<typeof vi.fn>;
      detach: ReturnType<typeof vi.fn>;
      sendCommand: ReturnType<typeof vi.fn>;
    };
  };
  setBounds: ReturnType<typeof vi.fn>;
}

const { views, onBeforeSendHeaders } = vi.hoisted(() => ({
  views: [] as TestView[],
  onBeforeSendHeaders: vi.fn<Session["webRequest"]["onBeforeSendHeaders"]>(),
}));

vi.mock("electron", async () => {
  const { EventEmitter } = await import("node:events");
  class TestContents extends EventEmitter {
    destroyed = false;
    loadedUrl = "";
    finishLoad = () => {};
    debugger = {
      attached: false,
      isAttached() { return this.attached; },
      attach: vi.fn(() => { this.debugger.attached = true; }),
      detach: vi.fn(() => { this.debugger.attached = false; }),
      sendCommand: vi.fn(),
    };
    setAudioMuted() {}
    setWindowOpenHandler() {}
    getURL() { return this.loadedUrl; }
    isDestroyed() { return this.destroyed; }
    loadURL(url: string): Promise<void> {
      this.finishLoad = () => {
        this.loadedUrl = url;
        this.emit("did-navigate", {}, url, 200);
        this.emit("dom-ready");
      };
      // The view must open for a usable document even while media is still loading.
      return new Promise<void>(() => {});
    }
    close() {
      this.destroyed = true;
      this.emit("destroyed");
    }
  }
  class TestContentsView implements TestView {
    webContents = new TestContents();
    setBounds = vi.fn();
    visible = true;
    getVisible() { return this.visible; }
    setVisible(visible: boolean) { this.visible = visible; }
    constructor() { views.push(this); }
  }
  return {
    WebContentsView: TestContentsView,
    session: {
      fromPartition: () => ({
        setPermissionCheckHandler() {},
        setPermissionRequestHandler() {},
        setDevicePermissionHandler() {},
        setDisplayMediaRequestHandler() {},
        on() {},
        webRequest: { onBeforeRequest() {}, onBeforeSendHeaders },
      }),
    },
  };
});

const url = "https://main.akool.com/live-camera";
const bounds = { x: 0, y: 0, width: 640, height: 480 };

function stage() {
  const children = new Set<TestView>();
  const owner = Object.assign(new EventEmitter(), {
    contentView: {
      addChildView: (view: TestView) => children.add(view),
      removeChildView: (view: TestView) => children.delete(view),
    },
    webContents: new EventEmitter(),
    getContentBounds: (): Rectangle => ({ x: 0, y: 0, width: 900, height: 600 }),
    isDestroyed: () => false,
  });
  return { owner, children, presenter: createPresentationWebsite(owner as unknown as BrowserWindow) };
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

describe("presentation website restrictions", () => {
  it("accepts the official page and same-page anchors", () => {
    expect(isPresentationPage(url)).toBe(true);
    expect(isPresentationPage(`${url}/#section`)).toBe(true);
  });

  it("rejects credential, origin, protocol, port, path and query changes", () => {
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

  it("permits only the page and the public static subresources it uses", () => {
    const video = "https://static.website-files.org/assets/preview.mp4";
    expect(isPresentationRequest(url, "GET", "mainFrame")).toBe(true);
    expect(isPresentationRequest(video, "GET", "media")).toBe(true);
    expect(isPresentationRequest("https://ddenxr7gdwm90.cloudfront.net/b/prod/_next/static/chunks/a.css", "GET", "stylesheet")).toBe(true);
    expect(isPresentationRequest(video, "GET", "mainFrame")).toBe(false);
    expect(isPresentationRequest(url, "GET", "subFrame")).toBe(false);
    expect(isPresentationRequest(url, "POST", "mainFrame")).toBe(false);
    expect(isPresentationRequest(video, "GET", "xhr")).toBe(false);
    expect(isPresentationRequest(video, "GET", "script")).toBe(false);
    expect(isPresentationRequest("https://127.0.0.1/assets/preview.mp4", "GET", "media")).toBe(false);
  });

  it("keeps finite native rectangles entirely inside the client viewport", () => {
    expect(fitWebsiteBounds({ x: -80, y: 10.5, width: 500, height: 590 }, { width: 500, height: 600 })).toEqual({
      x: 0, y: 11, width: 420, height: 589,
    });
    for (const candidate of [null, { ...bounds, x: Infinity }, { ...bounds, height: NaN }, { ...bounds, width: 0 }, { ...bounds, x: 900 }]) {
      expect(fitWebsiteBounds(candidate, { width: 900, height: 600 })).toBeNull();
    }
  });
});

describe("presentation website lifecycle", () => {
  beforeEach(() => { views.length = 0; });

  it("requests English on the official document without changing asset languages", async () => {
    const { presenter } = stage();
    const opening = presenter.show("akool-live-camera", bounds);
    const intercept = onBeforeSendHeaders.mock.calls[0]![0]!;
    const requestHeaders = {
      "accept-language": "zh-CN,zh;q=0.9",
      Authorization: "test",
      Cookie: "test",
      Referer: "test",
      Accept: "*/*",
    };
    const request = { id: 1, url, method: "GET", referrer: "", timestamp: 0, requestHeaders };
    const reply = vi.fn();
    intercept({ ...request, resourceType: "mainFrame" }, reply);
    expect(reply).toHaveBeenLastCalledWith({
      requestHeaders: { Accept: "*/*", "Accept-Language": "en-US,en;q=0.9" },
    });
    intercept({ ...request, url: "https://static.website-files.org/assets/a.png", resourceType: "image" }, reply);
    expect(reply).toHaveBeenLastCalledWith({
      requestHeaders: { Accept: "*/*", "accept-language": "zh-CN,zh;q=0.9" },
    });
    await presenter.show(null, undefined);
    await expect(opening).resolves.toBe(false);
  });

  it("shares one load among geometry changes and attaches using the latest bounds", async () => {
    const { presenter, children } = stage();
    const first = presenter.show("akool-live-camera", bounds);
    const latest = { ...bounds, width: 800 };
    const resized = presenter.show("akool-live-camera", latest);
    expect(resized).toBe(first);
    expect(views).toHaveLength(1);
    expect(children.size).toBe(0);
    views[0]!.webContents.finishLoad();
    await expect(resized).resolves.toBe(true);
    expect(views[0]!.setBounds).toHaveBeenLastCalledWith(latest);
    expect(children.size).toBe(1);
    await presenter.show(null, undefined);
    expect(children.size).toBe(0);
  });

  it("cancels an in-progress page on hide and ignores late completion", async () => {
    const { presenter, children } = stage();
    const interrupted = presenter.show("akool-live-camera", bounds);
    const first = views[0]!;
    await presenter.show(null, undefined);
    await expect(interrupted).resolves.toBe(false);
    const opened = presenter.show("akool-live-camera", bounds);
    const second = views[1]!;
    first.webContents.finishLoad();
    second.webContents.finishLoad();
    await expect(opened).resolves.toBe(true);
    expect([...children]).toEqual([second]);
    await presenter.show(null, undefined);
  });

  it("removes the native stage when the top-level owner reloads", async () => {
    const { presenter, children, owner } = stage();
    const opened = presenter.show("akool-live-camera", bounds);
    views[0]!.webContents.finishLoad();
    await expect(opened).resolves.toBe(true);
    owner.webContents.emit("did-start-navigation", { isMainFrame: true, isSameDocument: false });
    expect(children.size).toBe(0);
  });

  it("leaves the slide visible if the website returns a server error", async () => {
    const { presenter, children } = stage();
    const opened = presenter.show("akool-live-camera", bounds);
    views[0]!.webContents.emit("did-navigate", {}, url, 503);
    await expect(opened).resolves.toBe(false);
    expect(children.size).toBe(0);
  });

  it("reads visible product details once and scrolls by the same captured anchor", async () => {
    const { presenter } = stage();
    const { snapshot, anchors } = productSnapshot();
    await expect(presenter.websiteSections("akool-live-camera")).resolves.toEqual([]);
    const opened = presenter.show("akool-live-camera", bounds);
    const contents = views[0]!.webContents;
    contents.finishLoad();
    await expect(opened).resolves.toBe(true);
    contents.debugger.sendCommand.mockResolvedValueOnce(snapshot);
    await expect(presenter.websiteSections("https://elsewhere.example")).resolves.toEqual([]);
    const first = await presenter.websiteSections("akool-live-camera");
    expect(first).toEqual([
      { title: "Streaming Avatar", text: "Animate a public photo." },
      { title: "Real-time Translation", text: "Translate live speech." },
      { title: "Live Face Swap", text: "Replace a face in a live feed." },
    ]);
    await expect(presenter.websiteSections("akool-live-camera")).resolves.toEqual(first);
    for (const invalid of [-1, 3, 1.5, "1", NaN]) {
      await expect(presenter.scrollWebsite("akool-live-camera", invalid)).resolves.toBe(false);
    }
    await expect(presenter.scrollWebsite("akool-live-camera", 1)).resolves.toBe(true);
    expect(contents.debugger.sendCommand.mock.calls).toEqual([
      ["DOMSnapshot.captureSnapshot", { computedStyles: ["visibility"] }],
      ["DOM.scrollIntoViewIfNeeded", { backendNodeId: anchors[1] }],
    ]);
    expect(contents.debugger.isAttached()).toBe(false);
    await presenter.show(null, undefined);
    await expect(presenter.scrollWebsite("akool-live-camera", 1)).resolves.toBe(false);
  });

  it("discards an old snapshot if its native page closes during capture", async () => {
    const { presenter } = stage();
    const opened = presenter.show("akool-live-camera", bounds);
    const contents = views[0]!.webContents;
    contents.finishLoad();
    await expect(opened).resolves.toBe(true);
    let resolve: (value: unknown) => void = () => undefined;
    const promise = new Promise<unknown>((complete) => { resolve = complete; });
    contents.debugger.sendCommand.mockReturnValueOnce(promise);
    const captured = presenter.websiteSections("akool-live-camera");
    await presenter.show(null, undefined);
    resolve(productSnapshot().snapshot);
    await expect(captured).resolves.toEqual([]);
  });

  it("recaptures the native anchor when a section scrolls after reopening the website", async () => {
    const { presenter } = stage();
    const first = presenter.show("akool-live-camera", bounds);
    views[0]!.webContents.finishLoad();
    await expect(first).resolves.toBe(true);
    await presenter.show(null, undefined);
    const reopened = presenter.show("akool-live-camera", bounds);
    const contents = views[1]!.webContents;
    contents.finishLoad();
    await expect(reopened).resolves.toBe(true);
    const { snapshot, anchors } = productSnapshot();
    contents.debugger.sendCommand.mockResolvedValueOnce(snapshot);
    await expect(presenter.scrollWebsite("akool-live-camera", 2)).resolves.toBe(true);
    expect(contents.debugger.sendCommand).toHaveBeenLastCalledWith(
      "DOM.scrollIntoViewIfNeeded", { backendNodeId: anchors[2] },
    );
  });
});
