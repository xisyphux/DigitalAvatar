import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");

export interface Fixture {
  name: string;
  direction: "client" | "server";
  data: unknown;
}

export function loadFixtures(kind: "valid" | "invalid"): Fixture[] {
  const dir = join(root, "fixtures", kind);
  return readdirSync(dir)
    .filter((file) => file.endsWith(".json"))
    .sort()
    .map((file) => ({
      name: file.replace(/\.json$/, ""),
      direction: file.startsWith("client.") ? "client" : "server",
      data: JSON.parse(readFileSync(join(dir, file), "utf8")) as unknown,
    }));
}

export interface JsonSchemaDoc {
  "x-schema-version": string;
  "x-trigger-token-prefix": string;
  "x-roots": string[];
  $defs: Record<string, Record<string, unknown>>;
}

export function loadSchema(): JsonSchemaDoc {
  return JSON.parse(readFileSync(join(root, "schema", "protocol.schema.json"), "utf8")) as JsonSchemaDoc;
}
