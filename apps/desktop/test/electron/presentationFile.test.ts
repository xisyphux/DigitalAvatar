import path from "node:path";
import { describe, expect, it } from "vitest";
import { readPresentationFile, type PresentationFs } from "../../electron/presentationFile.js";

function fakeFs(files: Record<string, number>, home = "/home/me"): PresentationFs & { reads: string[] } {
  const reads: string[] = [];
  return {
    reads,
    homedir: () => home,
    stat: async (file) => {
      if (file.endsWith("dir.pptx")) return { isFile: () => false, size: 0 };
      const size = files[file];
      if (size === undefined) throw Object.assign(new Error("missing"), { code: "ENOENT" });
      return { isFile: () => true, size };
    },
    readFile: async (file) => {
      reads.push(file);
      return new Uint8Array(files[file] ?? 0);
    },
  };
}

describe("readPresentationFile", () => {
  it("reads an absolute or home-relative .pptx", async () => {
    const io = fakeFs({ "/a/产品.pptx": 3, [path.join("/home/me", "Docs/x.PPTX")]: 2 });
    expect(await readPresentationFile("/a/产品.pptx", 10, io)).toEqual({ ok: true, name: "产品.pptx", data: new Uint8Array(3) });
    expect((await readPresentationFile("~/Docs/x.PPTX", 10, io)).ok).toBe(true);
  });

  it.each([
    ["relative.pptx", "unsupported"],
    ["/etc/passwd", "unsupported"],
    ["/a/missing.pptx", "not_found"],
    ["/a/dir.pptx", "not_found"],
    ["/a/big.pptx", "too_large"],
  ] as const)("refuses %s (%s) without reading it", async (file, status) => {
    const io = fakeFs({ "/a/big.pptx": 11 });
    const result = await readPresentationFile(file, 10, io);
    expect(result).toMatchObject({ ok: false, status });
    expect(io.reads).toEqual([]);
  });
});
