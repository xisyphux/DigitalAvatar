import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { PresentationVideoFiles, videoRange } from "../../electron/presentationVideo.js";
import { presentationVideoDirectives } from "../../electron/presentationVideoPolicy.js";
import type { SkillFile } from "../../electron/api.js";

const directories: string[] = [];
const windows: Array<{ videos: PresentationVideoFiles; owner: number }> = [];

afterEach(async () => {
  for (const { videos, owner } of windows.splice(0)) videos.closeOwner(owner);
  await Promise.all(directories.splice(0).map((file) => fs.rm(file, { recursive: true, force: true })));
});

function skill(directives: string, enabled = true): SkillFile[] {
  return [{ name: "test", text: `---\nname: test\ndescription: Clip\n---\n${directives}`, enabled, updatedAtMs: 0 }];
}

describe("local PPT video", () => {
  it("accepts one explicit local file with spaces and skips Markdown examples and URLs", () => {
    const body = ["<!--", "PPT 视频：1 /tmp/hidden.mp4", "-->", "```md", "PPT 视频：2 /tmp/example.mp4", "```",
      "PPT 视频: 16 ~/演示 1.mp4", "PPT 视频：17 有声 https://example.com/a.mp4",
      "PPT 视频：18 有声 ~/演示 2.mp4"].join("\n");
    expect(presentationVideoDirectives(body)).toEqual([
      { slide: 16, path: "~/演示 1.mp4" }, { slide: 18, path: "~/演示 2.mp4", audio: true },
    ]);
  });

  it("reads only the explicitly enabled, validated file and revokes the opaque URL on close", async () => {
    const dir = await fs.mkdtemp(path.join(os.tmpdir(), "da-presentation-video-"));
    directories.push(dir);
    const file = path.join(dir, "演示片段.mp4");
    const bytes = Buffer.from([0, 0, 0, 12, 0x66, 0x74, 0x79, 0x70, 0x69, 0x73, 0x6f, 0x6d, 12, 13, 14]);
    await fs.writeFile(file, bytes);
    const videos = new PresentationVideoFiles();
    windows.push({ videos, owner: 1 });
    await expect(videos.open(1, file, async () => skill(`PPT 视频：16 ${file}`, false))).rejects.toThrow();
    await expect(videos.open(1, file, async () => skill(`\`\`\`md\nPPT 视频：16 ${file}\n\`\`\``))).rejects.toThrow();
    const url = await videos.open(1, file, async () => skill(`PPT 视频：16 有声 ${file}`));
    expect(url).toMatch(/^app:\/\/desktop\/_presentation-video\/[0-9a-f-]{36}$/);
    const response = videos.serve(new Request(url, { headers: { Range: "bytes=12-" } }));
    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Range")).toBe("bytes 12-14/15");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(new Uint8Array([12, 13, 14]));
    expect(videos.serve(new Request(url, { headers: { Range: "bytes=99-" } })).status).toBe(416);
    videos.close(2, url);
    expect(videos.serve(new Request(url, { method: "HEAD" })).headers.get("Content-Length")).toBe("15");
    videos.close(1, url);
    expect(videos.serve(new Request(url)).status).toBe(404);
  });

  it.each([["bytes=-10", 90, 99], ["bytes=90-200", 90, 99], ["bytes=0-0", 0, 0]])(
    "resolves a single valid range %s", (range, start, end) => {
      expect(videoRange(range, 100)).toEqual({ start, end });
    },
  );
});
