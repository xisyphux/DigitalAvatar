// Copies the MediaPipe Tasks Vision WASM runtime into public/ so it is served from the app origin
// (no CDN at runtime; keeps the renderer CSP strict). Models are still fetched from the configured URL.
import { cpSync, existsSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

// The package's "exports" hide package.json, so locate it via node_modules lookup (works with hoisting).
function findPackageDir(name, from) {
  for (let dir = from; ; dir = dirname(dir)) {
    const candidate = join(dir, "node_modules", name);
    if (existsSync(join(candidate, "package.json"))) return candidate;
    if (dirname(dir) === dir) throw new Error(`${name} is not installed`);
  }
}
const source = join(findPackageDir("@mediapipe/tasks-vision", here), "wasm");
const target = join(here, "..", "public", "mediapipe", "wasm");

if (!existsSync(source)) {
  console.error(`MediaPipe wasm directory not found: ${source}`);
  process.exit(1);
}
mkdirSync(target, { recursive: true });
cpSync(source, target, { recursive: true });
console.log(`copied ${readdirSync(target).length} MediaPipe wasm files -> ${target}`);
