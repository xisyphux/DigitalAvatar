import { spawn, type ChildProcess } from "node:child_process";
import { constants } from "node:fs";
import { access, mkdtemp, rm, stat } from "node:fs/promises";
import { homedir, tmpdir } from "node:os";
import { isAbsolute, join } from "node:path";
import { Readable, Writable } from "node:stream";

const COMMAND_TIMEOUT_MS = 2_500;
const NAVIGATION_TIMEOUT_MS = 8_000;
const MAX_MESSAGE_BYTES = 16 * 1024 * 1024;
const CLOSE_WAIT_MS = 600;

export interface PresentationChromeEvent {
  method: string;
  params?: Record<string, unknown>;
  sessionId?: string;
}

export interface PresentationChrome {
  send<T = unknown>(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<T>;
  onEvent(listener: (event: PresentationChromeEvent) => void): () => void;
  close(): Promise<void>;
}

function defaultChromePaths(): string[] {
  if (process.platform === "darwin") {
    const executable = "Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
    return [join("/", executable), join(homedir(), executable)];
  }
  if (process.platform === "win32") {
    return [process.env.PROGRAMFILES, process.env["PROGRAMFILES(X86)"], process.env.LOCALAPPDATA]
      .filter((directory): directory is string => !!directory)
      .map((directory) => join(directory, "Google", "Chrome", "Application", "chrome.exe"));
  }
  if (process.platform === "linux") {
    return ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/opt/google/chrome/google-chrome",
      "/usr/local/bin/google-chrome"];
  }
  return [];
}

async function chromeExecutable(): Promise<string> {
  const configured = process.env.DA_PRESENTATION_CHROME_PATH;
  for (const path of configured ? [configured] : defaultChromePaths()) {
    if (!isAbsolute(path)) continue;
    try {
      if (!(await stat(path)).isFile()) continue;
      await access(path, constants.X_OK);
      return path;
    } catch {
      // Check the next standard install location.
    }
  }
  throw new Error("Google Chrome executable is unavailable");
}

function chromeEnvironment(): NodeJS.ProcessEnv {
  // Inherit the desktop environment without passing app or service credentials to Chrome.
  const desktopVariables = new Set([
    "APPDATA", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "HOME", "LANG", "LANGUAGE", "LOCALAPPDATA", "LOGNAME",
    "PATH", "PROGRAMDATA", "SESSIONNAME", "SHELL", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR",
    "USER", "USERNAME", "USERPROFILE", "WAYLAND_DISPLAY", "WINDIR", "XAUTHORITY", "XDG_CONFIG_HOME",
    "XDG_DATA_DIRS", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "__CF_USER_TEXT_ENCODING",
  ]);
  return Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    desktopVariables.has(name.toUpperCase()) || name.startsWith("LC_")));
}

function removeProfile(profile: string): Promise<void> {
  return rm(profile, { recursive: true, force: true, maxRetries: 2, retryDelay: 100 }).catch(() => undefined);
}

type PendingCommand = { settle(error?: Error, result?: unknown): void };

class ChromePipe implements PresentationChrome {
  private nextId = 0;
  private readonly pending = new Map<number, PendingCommand>();
  private readonly listeners = new Set<(event: PresentationChromeEvent) => void>();
  private readonly exit: Promise<void>;
  private exited = false;
  private pipeOpen = true;
  private closing = false;
  private shutdown?: Promise<void>;
  private chunks: Buffer[] = [];
  private length = 0;

  constructor(private readonly child: ChildProcess, private readonly input: Writable,
    private readonly output: Readable, private readonly profile: string) {
    this.exit = new Promise((resolve) => {
      const didExit = () => {
        this.exited = true;
        resolve();
        this.disconnected();
      };
      child.once("exit", didExit);
      child.once("error", didExit);
    });
    input.on("error", () => this.disconnected());
    output.on("error", () => this.disconnected());
    output.on("end", () => this.disconnected());
    output.on("data", (chunk: Buffer) => this.receive(chunk));
  }

  send<T = unknown>(method: string, params?: Record<string, unknown>, sessionId?: string): Promise<T> {
    if (this.closing || !this.pipeOpen) return Promise.reject(new Error("Chrome connection closed"));
    const id = ++this.nextId;
    return new Promise<T>((resolve, reject) => {
      const settle = (error?: Error, result?: unknown) => {
        if (!this.pending.delete(id)) return;
        clearTimeout(timer);
        if (error) reject(error);
        else resolve(result as T);
      };
      // Chrome answers Page.navigate after the main document commits, which can require several network round trips.
      const timeout = method === "Page.navigate" ? NAVIGATION_TIMEOUT_MS : COMMAND_TIMEOUT_MS;
      const timer = setTimeout(() => settle(new Error(`Chrome command timed out: ${method}`)), timeout);
      this.pending.set(id, { settle });
      this.input.write(`${JSON.stringify({ id, method, params, sessionId })}\0`, (error) => {
        if (error) settle(new Error("Chrome command could not be sent"));
      });
    });
  }

  onEvent(listener: (event: PresentationChromeEvent) => void): () => void {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }

  close(): Promise<void> {
    if (this.shutdown) return this.shutdown;
    this.closing = true;
    this.shutdown = this.stopChrome();
    return this.shutdown;
  }

  private disconnected(): void {
    this.pipeOpen = false;
    void this.close();
  }

  private receive(chunk: Buffer): void {
    // Chrome's private DevTools pipe frames each UTF-8 JSON message with a NUL.
    let start = 0;
    while (start < chunk.length && !this.closing) {
      const delimiter = chunk.indexOf(0, start);
      const part = chunk.subarray(start, delimiter === -1 ? undefined : delimiter);
      this.length += part.length;
      if (this.length > MAX_MESSAGE_BYTES) {
        this.disconnected();
        return;
      }
      this.chunks.push(part);
      if (delimiter === -1) return;
      const message = Buffer.concat(this.chunks, this.length).toString("utf8");
      this.chunks = [];
      this.length = 0;
      this.dispatch(message);
      start = delimiter + 1;
    }
  }

  private dispatch(message: string): void {
    let packet: Record<string, unknown> | null;
    try {
      packet = JSON.parse(message) as Record<string, unknown> | null;
    } catch {
      this.disconnected();
      return;
    }
    if (!packet || typeof packet !== "object") return;
    if (typeof packet.id === "number") {
      const error = packet.error ? new Error("Chrome command failed") : undefined;
      this.pending.get(packet.id)?.settle(error, packet.result);
      return;
    }
    if (typeof packet.method !== "string") return;
    const params = packet.params && typeof packet.params === "object" && !Array.isArray(packet.params)
      ? packet.params as Record<string, unknown> : undefined;
    const sessionId = typeof packet.sessionId === "string" ? packet.sessionId : undefined;
    for (const listener of this.listeners) listener({ method: packet.method, params, sessionId });
  }

  private async waitForExit(): Promise<void> {
    if (this.exited) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([this.exit, new Promise<void>((resolve) => { timer = setTimeout(resolve, CLOSE_WAIT_MS); })]);
    } finally {
      clearTimeout(timer);
    }
  }

  private async stopChrome(): Promise<void> {
    if (this.pipeOpen && !this.exited) {
      this.input.write(`${JSON.stringify({ id: ++this.nextId, method: "Browser.close" })}\0`);
    }
    this.listeners.clear();
    for (const command of this.pending.values()) command.settle(new Error("Chrome connection closed"));
    this.chunks = [];
    this.length = 0;
    await this.waitForExit();
    if (!this.exited) {
      this.child.kill("SIGTERM");
      await this.waitForExit();
    }
    if (!this.exited) {
      this.child.kill("SIGKILL");
      await this.waitForExit();
    }
    this.input.destroy();
    this.output.destroy();
    if (this.exited) await removeProfile(this.profile);
    else {
      this.child.unref();
      void this.exit.then(() => removeProfile(this.profile));
    }
  }
}

export async function openPresentationChrome(signal: AbortSignal): Promise<PresentationChrome> {
  const executable = await chromeExecutable();
  signal.throwIfAborted();
  const profile = await mkdtemp(join(tmpdir(), "da-presentation-chrome-"));
  let chrome: ChromePipe | undefined;
  const cancel = () => { void chrome?.close(); };
  try {
    signal.throwIfAborted();
    const child = spawn(executable, [
      `--user-data-dir=${profile}`, "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
      "--disable-background-networking", "--disable-sync", "--disable-extensions", "--deny-permission-prompts", "--mute-audio",
      "--start-maximized", "--window-size=1280,800", "about:blank",
    ], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"], env: chromeEnvironment() });
    const input = child.stdio[3];
    const output = child.stdio[4];
    if (!(input instanceof Writable) || !(output instanceof Readable)) {
      child.on("error", () => undefined);
      child.kill();
      throw new Error("Chrome debug pipe is unavailable");
    }
    chrome = new ChromePipe(child, input, output, profile);
    signal.addEventListener("abort", cancel, { once: true });
    await chrome.send("Browser.getVersion");
    signal.throwIfAborted();
    return chrome;
  } catch (error) {
    if (chrome) await chrome.close();
    else await removeProfile(profile);
    throw error;
  } finally {
    signal.removeEventListener("abort", cancel);
  }
}
