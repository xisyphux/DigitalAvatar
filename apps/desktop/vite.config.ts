import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Fixed loopback port: `npm run electron:dev` loads it (see scripts/electron-dev.mjs).
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  envPrefix: ["VITE_"],
  server: {
    port: 1420,
    strictPort: true,
    host: "127.0.0.1",
  },
  build: {
    target: "es2022",
    sourcemap: true,
  },
  test: {
    include: ["test/**/*.test.ts"],
    environment: "node",
  },
});
