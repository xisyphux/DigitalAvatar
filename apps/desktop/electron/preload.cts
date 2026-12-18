// Sandboxed preload: CommonJS, may only require the "electron" module. Channel names must match
// IPC_CHANNELS in ./api.ts.
import electron = require("electron");
import type { DesktopApi, PresentationReadResult, TokenSaveResult } from "./api.js";

const api: DesktopApi = {
  shell: "electron",
  platform: process.platform,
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
};

electron.contextBridge.exposeInMainWorld("daDesktop", api);
