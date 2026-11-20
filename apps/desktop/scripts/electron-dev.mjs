// `npm run electron:dev`: starts the Vite dev server (HMR) and launches Electron against it.
// Extra CLI arguments are forwarded to Electron, e.g. `npm run electron:dev -- --no-sandbox`
// for headless Linux test boxes (never ship that flag).
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const appDir = join(dirname(fileURLToPath(import.meta.url)), "..");
const server = await createServer({ root: appDir, configFile: join(appDir, "vite.config.ts") });
await server.listen();
const url = server.resolvedUrls?.local[0] ?? "http://127.0.0.1:1420/";
console.log(`vite dev server: ${url}`);

// The "electron" package's main export is the path to the downloaded binary.
const electronBinary = createRequire(import.meta.url)("electron");
const child = spawn(electronBinary, [appDir, ...process.argv.slice(2)], {
  stdio: "inherit",
  env: { ...process.env, DA_DESKTOP_DEV_URL: url },
});
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => child.kill(signal));
child.on("exit", async (code) => {
  await server.close();
  process.exit(code ?? 0);
});
