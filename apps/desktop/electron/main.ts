import {
  app,
  BrowserWindow,
  ipcMain,
  Menu,
  protocol,
  safeStorage,
  session,
  shell,
  systemPreferences,
  type IpcMainInvokeEvent,
  type MenuItemConstructorOptions,
} from "electron";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { IPC_CHANNELS } from "./api.js";
import { readPresentationFile } from "./presentationFile.js";
import { PRESENTATION_VIDEO_ROUTE, PresentationVideoFiles } from "./presentationVideo.js";
import { createPresentationWebsite } from "./presentationWebsite.js";
import { createSkillFiles, type SkillFiles } from "./skillFiles.js";
import {
  APP_ORIGIN,
  APP_SCHEME,
  contentSecurityPolicy,
  devServerOrigin,
  isPermissionAllowed,
  isTrustedUrl,
  mimeType,
  resolveAppPath,
} from "./security.js";
import { createTokenVault, type TokenVault, type VaultBackend } from "./tokenVault.js";

// Hard ceiling for decks read on behalf of the PPT presenter, whatever the server asks for.
const MAX_PRESENTATION_BYTES = 200 * 1024 * 1024;

const here = path.dirname(fileURLToPath(import.meta.url));
const RENDERER_ROOT = path.join(here, "..", "dist");
// The Vite dev server is only honoured for unpackaged runs (`npm run electron:dev`).
const devOrigin = app.isPackaged ? null : devServerOrigin(process.env.DA_DESKTOP_DEV_URL);
const trustedOrigins: readonly string[] = [devOrigin ?? APP_ORIGIN];
const startUrl = devOrigin ? `${devOrigin}/` : `${APP_ORIGIN}/index.html`;
const csp = contentSecurityPolicy(devOrigin !== null);
const presentationWebsites = new WeakMap<BrowserWindow, ReturnType<typeof createPresentationWebsite>>();
const presentationVideos = new PresentationVideoFiles();

protocol.registerSchemesAsPrivileged([
  { scheme: APP_SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, codeCache: true } },
]);

async function serveAppFile(request: Request): Promise<Response> {
  if (request.method !== "GET" && request.method !== "HEAD") return new Response(null, { status: 405 });
  if (URL.parse(request.url)?.pathname.startsWith(PRESENTATION_VIDEO_ROUTE)) return presentationVideos.serve(request);
  const file = resolveAppPath(request.url, RENDERER_ROOT);
  if (!file) return new Response("Not found", { status: 404 });
  try {
    const body = await fs.readFile(file);
    return new Response(request.method === "HEAD" ? null : body, {
      status: 200,
      headers: {
        "Content-Type": mimeType(file),
        "Content-Security-Policy": csp,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
      },
    });
  } catch {
    return new Response("Not found", { status: 404 });
  }
}

/** macOS needs an explicit TCC prompt; other platforms rely on Chromium's permission flow. */
async function ensureOsMediaAccess(mediaTypes: readonly string[]): Promise<boolean> {
  if (process.platform !== "darwin") return true;
  const kinds: Array<"camera" | "microphone"> = [];
  if (mediaTypes.includes("video")) kinds.push("camera");
  if (mediaTypes.includes("audio")) kinds.push("microphone");
  for (const kind of kinds) {
    if (systemPreferences.getMediaAccessStatus(kind) === "granted") continue;
    if (!(await systemPreferences.askForMediaAccess(kind))) return false;
  }
  return true;
}

function configureSession(): void {
  const ses = session.defaultSession;
  ses.setPermissionRequestHandler((_contents, permission, callback, details) => {
    if (!isPermissionAllowed(permission, details.requestingUrl, trustedOrigins, details.isMainFrame)) {
      callback(false);
      return;
    }
    const mediaTypes = "mediaTypes" in details ? (details.mediaTypes ?? []) : [];
    ensureOsMediaAccess(mediaTypes).then(callback, () => callback(false));
  });
  ses.setPermissionCheckHandler((_contents, permission, requestingOrigin, details) =>
    isPermissionAllowed(permission, requestingOrigin, trustedOrigins, details.isMainFrame),
  );
  ses.setDevicePermissionHandler(() => false);
  if (devOrigin) {
    ses.webRequest.onHeadersReceived({ urls: [`${devOrigin}/*`] }, (details, callback) => {
      callback({ responseHeaders: { ...details.responseHeaders, "Content-Security-Policy": [csp] } });
    });
  }
}

function safeStorageBackend(file: string): VaultBackend {
  return {
    isAvailable: () => {
      if (!safeStorage.isEncryptionAvailable()) return false;
      // Without a secret service Linux falls back to a hard-coded key: treat as unavailable.
      if (process.platform !== "linux") return true;
      const backend = safeStorage.getSelectedStorageBackend();
      return backend !== "basic_text" && backend !== "unknown";
    },
    encrypt: (plain) => safeStorage.encryptString(plain),
    decrypt: (data) => safeStorage.decryptString(Buffer.from(data)),
    read: async () => {
      try {
        return await fs.readFile(file);
      } catch (err) {
        if ((err as NodeJS.ErrnoException).code === "ENOENT") return null;
        throw err;
      }
    },
    write: async (data) => {
      const tmp = `${file}.tmp`;
      await fs.writeFile(tmp, data, { mode: 0o600 });
      await fs.rename(tmp, file);
    },
    remove: async () => {
      await fs.rm(file, { force: true });
    },
  };
}

function registerIpc(vault: TokenVault, skills: SkillFiles): void {
  const trusted = (event: IpcMainInvokeEvent) => {
    if (!isTrustedUrl(event.senderFrame?.url, trustedOrigins)) throw new Error("untrusted IPC sender");
  };
  const presentationOwner = (event: IpcMainInvokeEvent): BrowserWindow | null => {
    trusted(event);
    const owner = BrowserWindow.fromWebContents(event.sender);
    return owner && !owner.isDestroyed() && owner.webContents === event.sender &&
      event.senderFrame === event.sender.mainFrame ? owner : null;
  };
  ipcMain.handle(IPC_CHANNELS.audioAuthorizeDevices, (event) => {
    trusted(event);
    return event.senderFrame === event.sender.mainFrame ? ensureOsMediaAccess(["audio"]) : false;
  });
  ipcMain.handle(IPC_CHANNELS.tokenLoad, (event) => {
    trusted(event);
    return vault.load();
  });
  ipcMain.handle(IPC_CHANNELS.tokenSave, (event, token: unknown) => {
    trusted(event);
    return vault.save(token);
  });
  ipcMain.handle(IPC_CHANNELS.tokenClear, (event) => {
    trusted(event);
    return vault.clear();
  });
  ipcMain.handle(IPC_CHANNELS.presentationRead, (event, file: unknown, maxBytes: unknown) => {
    trusted(event);
    if (typeof file !== "string" || typeof maxBytes !== "number" || !Number.isFinite(maxBytes) || maxBytes <= 0) {
      throw new Error("invalid presentation read request");
    }
    return readPresentationFile(file, Math.min(maxBytes, MAX_PRESENTATION_BYTES));
  });
  ipcMain.handle(IPC_CHANNELS.presentationShowWebsite, (event, site: unknown) => {
    const owner = presentationOwner(event);
    return owner ? (presentationWebsites.get(owner)?.show(site) ?? false) : false;
  });
  ipcMain.handle(IPC_CHANNELS.presentationWebsiteSections, (event, site: unknown) => {
    const owner = presentationOwner(event);
    return owner ? (presentationWebsites.get(owner)?.websiteSections(site) ?? []) : [];
  });
  ipcMain.handle(IPC_CHANNELS.presentationScrollWebsite, (event, site: unknown, index: unknown) => {
    const owner = presentationOwner(event);
    return owner ? (presentationWebsites.get(owner)?.scrollWebsite(site, index) ?? false) : false;
  });
  ipcMain.handle(IPC_CHANNELS.presentationOpenVideo, (event, file: unknown) => {
    const owner = presentationOwner(event);
    if (!owner) throw new Error("无权打开本地演示视频。");
    return presentationVideos.open(owner.id, file, skills.list);
  });
  ipcMain.handle(IPC_CHANNELS.presentationCloseVideo, (event, url: unknown) => {
    const owner = presentationOwner(event);
    if (owner) presentationVideos.close(owner.id, url);
  });
  ipcMain.handle(IPC_CHANNELS.skillsList, async (event) => {
    trusted(event);
    return { location: skills.root, skills: await skills.list() };
  });
  ipcMain.handle(IPC_CHANNELS.skillsSave, (event, name: unknown, text: unknown, previousName: unknown) => {
    trusted(event);
    if (typeof name !== "string" || typeof text !== "string" || (previousName !== null && typeof previousName !== "string")) {
      throw new Error("invalid skill save request");
    }
    return skills.save(name, text, previousName);
  });
  ipcMain.handle(IPC_CHANNELS.skillsRemove, (event, name: unknown) => {
    trusted(event);
    if (typeof name !== "string") throw new Error("invalid skill remove request");
    return skills.remove(name);
  });
  ipcMain.handle(IPC_CHANNELS.skillsSetEnabled, (event, name: unknown, enabled: unknown) => {
    trusted(event);
    if (typeof name !== "string" || typeof enabled !== "boolean") throw new Error("invalid skill toggle request");
    return skills.setEnabled(name, enabled);
  });
  ipcMain.handle(IPC_CHANNELS.skillsReveal, async (event) => {
    trusted(event);
    await fs.mkdir(skills.root, { recursive: true });
    const failure = await shell.openPath(skills.root);
    if (failure) throw new Error(failure);
  });
}

function installMenu(): void {
  if (process.platform !== "darwin") {
    Menu.setApplicationMenu(null);
    return;
  }
  // macOS needs the Edit menu for copy/paste shortcuts in text fields.
  const template: MenuItemConstructorOptions[] = [
    { role: "appMenu" },
    { role: "editMenu" },
    ...(app.isPackaged ? [] : [{ role: "viewMenu" as const }]),
    { role: "windowMenu" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function createWindow(): BrowserWindow {
  const mac = process.platform === "darwin";
  const win = new BrowserWindow({
    width: 1280,
    height: 820,
    minWidth: 760,
    minHeight: 560,
    title: "DigitalAvatar",
    backgroundColor: "#000000",
    show: false,
    titleBarStyle: mac ? "hiddenInset" : "hidden",
    ...(mac
      ? { trafficLightPosition: { x: 18, y: 18 } }
      : { titleBarOverlay: { color: "#000000", symbolColor: "#ffffff", height: 52 } }),
    webPreferences: {
      preload: path.join(here, "preload.cjs"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
      spellcheck: false,
      devTools: !app.isPackaged,
    },
  });
  win.once("ready-to-show", () => win.show());
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const blockForeign = (event: { preventDefault(): void }, url: string) => {
    if (!isTrustedUrl(url, trustedOrigins)) event.preventDefault();
  };
  win.webContents.on("will-navigate", blockForeign);
  win.webContents.on("will-redirect", blockForeign);
  presentationWebsites.set(win, createPresentationWebsite(win));
  const ownerId = win.id;
  const closePresentationVideo = () => presentationVideos.closeOwner(ownerId);
  win.once("closed", closePresentationVideo);
  win.webContents.on("render-process-gone", closePresentationVideo);
  win.webContents.on("did-start-navigation", ({ isMainFrame, isSameDocument }) => {
    if (isMainFrame && !isSameDocument) closePresentationVideo();
  });
  if (devOrigin && process.env.DA_DESKTOP_DEVTOOLS === "1") win.webContents.openDevTools({ mode: "detach" });
  void win.loadURL(startUrl);
  return win;
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    const win = BrowserWindow.getAllWindows()[0];
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.on("web-contents-created", (_event, contents) => {
    contents.on("will-attach-webview", (event) => event.preventDefault());
  });
  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });

  void app.whenReady().then(() => {
    protocol.handle(APP_SCHEME, serveAppFile);
    configureSession();
    const userData = app.getPath("userData");
    registerIpc(
      createTokenVault(safeStorageBackend(path.join(userData, "client-token.bin"))),
      createSkillFiles(path.join(userData, "skills"), path.join(userData, "skills-config.json")),
    );
    installMenu();
    createWindow();
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow();
    });
  });
}
