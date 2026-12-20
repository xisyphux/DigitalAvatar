// Sandboxed preload: CommonJS, may only require the "electron" module. Channel names must match
// IPC_CHANNELS in ./api.ts.
import electron = require("electron");
import type { DesktopApi, PresentationReadResult, PresentationWebsiteSection, SkillFile, TokenSaveResult } from "./api.js";

const api: DesktopApi = {
  shell: "electron",
  platform: process.platform,
  systemVersion: process.getSystemVersion(),
  versions: { electron: process.versions.electron, chrome: process.versions.chrome },
  authorizeAudioDevices: () => electron.ipcRenderer.invoke("da:audio:authorize-devices") as Promise<boolean>,
  token: {
    load: () => electron.ipcRenderer.invoke("da:token:load") as Promise<string | null>,
    save: (token: string) => electron.ipcRenderer.invoke("da:token:save", token) as Promise<TokenSaveResult>,
    clear: () => electron.ipcRenderer.invoke("da:token:clear") as Promise<void>,
  },
  presentation: {
    read: (path: string, maxBytes: number) =>
      electron.ipcRenderer.invoke("da:presentation:read", path, maxBytes) as Promise<PresentationReadResult>,
    pathForFile: (file: File) => electron.webUtils.getPathForFile(file),
    showWebsite: (site) =>
      electron.ipcRenderer.invoke("da:presentation:show-website", site) as Promise<boolean>,
    websiteSections: (site) =>
      electron.ipcRenderer.invoke("da:presentation:website-sections", site) as Promise<PresentationWebsiteSection[]>,
    scrollWebsite: (site, index) =>
      electron.ipcRenderer.invoke("da:presentation:scroll-website", site, index) as Promise<boolean>,
    openVideo: (path) => electron.ipcRenderer.invoke("da:presentation:open-video", path) as Promise<string>,
    closeVideo: (url) => electron.ipcRenderer.invoke("da:presentation:close-video", url) as Promise<void>,
  },
  skills: {
    list: () => electron.ipcRenderer.invoke("da:skills:list") as Promise<{ location: string; skills: SkillFile[] }>,
    save: (name: string, text: string, previousName: string | null) =>
      electron.ipcRenderer.invoke("da:skills:save", name, text, previousName) as Promise<SkillFile>,
    remove: (name: string) => electron.ipcRenderer.invoke("da:skills:remove", name) as Promise<void>,
    setEnabled: (name: string, enabled: boolean) =>
      electron.ipcRenderer.invoke("da:skills:set-enabled", name, enabled) as Promise<void>,
    reveal: () => electron.ipcRenderer.invoke("da:skills:reveal") as Promise<void>,
  },
};

electron.contextBridge.exposeInMainWorld("daDesktop", api);
