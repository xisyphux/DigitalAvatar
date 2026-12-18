// Sandboxed preload: CommonJS, may only require the "electron" module. Channel names must match
// IPC_CHANNELS in ./api.ts.
import electron = require("electron");
import type { DesktopApi, PresentationReadResult, SkillFile, TokenSaveResult } from "./api.js";

const api: DesktopApi = {
  shell: "electron",
  platform: process.platform,
  systemVersion: process.getSystemVersion(),
  versions: { electron: process.versions.electron, chrome: process.versions.chrome },
  token: {
    load: () => electron.ipcRenderer.invoke("da:token:load") as Promise<string | null>,
    save: (token: string) => electron.ipcRenderer.invoke("da:token:save", token) as Promise<TokenSaveResult>,
    clear: () => electron.ipcRenderer.invoke("da:token:clear") as Promise<void>,
  },
  presentation: {
    read: (path: string, maxBytes: number) =>
      electron.ipcRenderer.invoke("da:presentation:read", path, maxBytes) as Promise<PresentationReadResult>,
    pathForFile: (file: File) => electron.webUtils.getPathForFile(file),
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
