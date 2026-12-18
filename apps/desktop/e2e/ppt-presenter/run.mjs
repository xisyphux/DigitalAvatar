// PPT presenter E2E: saves the present-ppt skill, starts a conversation, presses "开始讲解", then records slide changes,
// avatar audio, a mid-talk question, "continue", a "next" button press and "stop". Results → $DA_E2E_OUTPUT.
// DA_E2E_REQUEST types that request instead of pressing the button; DA_E2E_SCENARIO=timed then lets the talk run to
// its end (e.g. DA_E2E_REQUEST="请用5分钟介绍这个PPT" to measure the time budget).
import { app, BrowserWindow } from "electron";
import { execFileSync } from "node:child_process";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

// The built app's main process (npm run build -w apps/desktop) opens the window this script drives.
import "../../dist-electron/main.js";

const output = process.env.DA_E2E_OUTPUT;
const deck = process.env.DA_E2E_DECK;
const address = process.env.DA_E2E_ORCHESTRATOR ?? "http://127.0.0.1:8100";
const request = process.env.DA_E2E_REQUEST;
const scenario = process.env.DA_E2E_SCENARIO ?? "controls";
const SKILL = `---
name: present-ppt
description: 当用户要求讲解、介绍或汇报 PPT 时使用
---
# PPT 讲解

PPT 文件位置：${deck}
`;

const poll = async (what, predicate, timeout = 15000, step = 100) => {
  const start = performance.now();
  while (performance.now() - start < timeout) {
    const value = await predicate();
    if (value) return value;
    await delay(step);
  }
  throw Error("Timed out: " + what);
};
const clientToken = () => process.env.DA_E2E_TOKEN || execFileSync("docker", ["exec", "digital-avatar-orchestrator-1", "python", "-c",
  "import os; print(os.environ['DA_CLIENT_ACCESS_TOKENS'].split(',')[0].strip())"], { encoding: "utf8" }).trim();

async function main() {
  await app.whenReady();
  const win = await poll("window", () => BrowserWindow.getAllWindows()[0]);
  win.setSize(1440, 900);
  const wc = win.webContents;
  wc.setBackgroundThrottling(false);
  const call = (fn, ...args) => wc.executeJavaScript("(" + fn.toString() + ")(..." + JSON.stringify(args) + ")", true);
  const exists = (q) => call((s) => !!document.querySelector(s), q);
  const click = (q) => call((s) => {
    const el = document.querySelector(s);
    if (!(el instanceof HTMLElement) || el.disabled) throw Error("unavailable: " + s);
    el.click();
  }, q);
  const setValue = (q, v) => call((s, value) => {
    const el = document.querySelector(s);
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
    el.dispatchEvent(new InputEvent("input", { bubbles: true }));
  }, q, v);
  const shot = async (name) => writeFile(join(output, name), (await win.capturePage()).toPNG());
  const now = () => call(() => performance.now());
  const results = { steps: [] };
  const step = async (name, extra = {}) => {
    const entry = { name, t: Math.round(await now()), ...extra };
    results.steps.push(entry);
    console.log("[e2e]", JSON.stringify(entry));
  };
  const view = () => call(() => ({
    counter: document.querySelector(".slide-counter")?.textContent ?? null,
    status: document.querySelector(".slide-status")?.textContent ?? null,
    image: !!document.querySelector(".slide-image"),
    message: document.querySelector(".slide-message")?.textContent ?? null,
    timer: document.querySelector(".slide-timer")?.textContent ?? null,
  }));
  const sendText = async (text) => {
    await click("button[aria-label='对话记录']");
    await setValue("input[aria-label='发送文字']", text);
    await call(() => document.querySelector(".composer").requestSubmit());
    await click(".transcript-sheet button[aria-label='关闭']");
  };

  let stage = "boot";
  try {
    await poll("app", async () => wc.getURL().startsWith("app://desktop/") && await exists(".app"));
    stage = "settings";
    await click("button[aria-label='设置']");
    await setValue("#da-base-url", address);
    await setValue("#da-token", clientToken());
    await click(".settings-sheet button[aria-label='关闭']");
    await click("button[aria-label='关闭麦克风']");
    await call(() => [...document.querySelectorAll(".mode")].find((x) => x.textContent.trim() === "语音").click());

    stage = "skill";
    await click("button[aria-label='技能']");
    await poll("skill library", () => exists(".skill-item[data-skill='present-ppt'] .skill-open"));
    await click(".skill-item[data-skill='present-ppt'] .skill-open");
    await setValue(".skill-editor", SKILL);
    await poll("skill parsed", () => call(() => document.querySelector(".skill-status")?.textContent.includes("present-ppt")));
    results.skillPaths = await call(() => [...document.querySelectorAll(".skill-path .row-label")].map((x) => x.textContent));
    await shot("01-skill-sheet.png");
    await click(".skill-save");
    await poll("skill saved", () => exists(".skill-item[data-skill='present-ppt']"));
    await click(".skill-sheet button[aria-label='关闭']");

    stage = "connect";
    await click(".shutter");
    await poll("avatar video", () => call(() => {
      const v = document.querySelector(".stage .media.avatar video");
      return !!v && v.srcObject && v.videoWidth > 0;
    }), 60000);
    await delay(6000); // OAC ignores DataChannel text during stream_start_delay
    await step("avatar connected");

    // Avatar audio monitor + slide timeline, both on the renderer clock.
    await call(() => {
      const video = document.querySelector(".stage .media.avatar video");
      const ctx = new AudioContext();
      const analyser = ctx.createAnalyser();
      ctx.createMediaStreamSource(video.srcObject).connect(analyser);
      const buf = new Float32Array(analyser.fftSize);
      const audio = { segments: [], loud: false, lastLoud: 0 };
      window.__audio = audio;
      void ctx.resume();
      setInterval(() => {
        analyser.getFloatTimeDomainData(buf);
        const rms = Math.sqrt(buf.reduce((s, x) => s + x * x, 0) / buf.length);
        const t = performance.now();
        if (rms > 0.004) {
          if (!audio.loud) audio.segments.push([t, t]);
          audio.loud = true; audio.lastLoud = t;
          audio.segments[audio.segments.length - 1][1] = t;
        } else if (audio.loud && t - audio.lastLoud > 300) audio.loud = false;
      }, 20);
      window.__timeline = [];
      let last = "";
      setInterval(() => {
        const key = [document.querySelector(".slide-counter")?.textContent, document.querySelector(".slide-status")?.textContent,
          !!document.querySelector(".slide-image")].join("|");
        if (key !== last) { last = key; window.__timeline.push([Math.round(performance.now()), key]); }
      }, 50);
    });

    stage = "start";
    if (request) {
      await sendText(request);
      await step("sent request", { request });
    } else {
      await click("button[aria-label='技能']");
      await poll("开始讲解 enabled", () => call(() => !document.querySelector(".skill-footer .album-button").disabled), 20000);
      await click(".skill-footer .album-button");
      await step("clicked 开始讲解");
    }
    await poll("deck loading/ready", () => exists(".slide-stage"), 60000);
    await step("slide stage shown", await view());
    await shot("02-opening.png");
    await poll("presenting slide 1", async () => (await view()).counter?.startsWith("第 1 /") && (await view()).status === "讲解中", 60000);
    await step("presenting slide 1", await view());
    await poll("slide image", async () => (await view()).image, 60000);
    await step("slide image shown", await view());
    await delay(4000);
    await shot("03-slide-1.png");

    if (scenario === "timed") {
      stage = "timed";
      await poll("talk finished", async () => (await view()).status === "已讲完", 15 * 60000, 500);
      await step("finished", await view());
      await shot("08-finished.png");
      await poll("closing words finished",
        () => call(() => !window.__audio.loud && performance.now() - window.__audio.lastLoud > 3000), 90000, 200);
      await step("closing words finished", await view());
    } else {
      stage = "auto-advance";
      for (const n of [2, 3]) {
        await poll(`slide ${n}`, async () => (await view()).counter?.startsWith(`第 ${n} /`), 120000);
        await step(`slide ${n}`, await view());
        await delay(3000);
        await shot(`04-slide-${n}.png`);
      }

      stage = "question";
      await delay(4000); // mid-way through slide 3
      await sendText("等一下，灵巡猫和灵巡岛分别是做什么的？");
      await step("asked question");
      await poll("paused", async () => (await view()).status === "已暂停", 20000);
      await step("paused", await view());
      await delay(2500);
      await shot("05-question.png");
      await poll("answer finished", () => call(() => !window.__audio.loud && performance.now() - window.__audio.lastLoud > 2500), 90000, 200);
      await step("answer finished");

      stage = "resume";
      await sendText("好的，请继续讲");
      await step("said continue");
      await poll("presenting again", async () => (await view()).status === "讲解中", 20000);
      await step("presenting again", await view());
      await poll("next slide after resume", async () => (await view()).counter?.startsWith("第 4 /"), 150000);
      await step("slide 4", await view());

      stage = "buttons";
      await delay(5000);
      await click(".slide-controls button[aria-label='下一页']");
      await step("clicked 下一页");
      await poll("slide 5", async () => (await view()).counter?.startsWith("第 5 /"), 10000);
      await step("slide 5", await view());
      await delay(7000);
      await shot("06-slide-5-button.png");
      await click(".slide-controls button[aria-label='结束讲解']");
      await step("clicked 结束讲解");
      await poll("stage hidden", async () => !(await exists(".slide-stage")), 10000);
      await step("stage hidden");
      await delay(1500);
      await shot("07-stopped.png");
    }

    stage = "transcript";
    await click("button[aria-label='对话记录']");
    results.transcript = await call(() => [...document.querySelectorAll(".bubble")].map((b) => `${b.className.replace("bubble ", "")}: ${b.textContent}`));
    await click(".transcript-sheet button[aria-label='关闭']");
    results.ok = true;
  } catch (err) {
    results.ok = false;
    results.error = `${stage}: ${err instanceof Error ? err.message : String(err)}`;
    await shot("99-failure.png").catch(() => undefined);
  }
  results.timeline = await call(() => window.__timeline ?? []).catch(() => []);
  results.audio = await call(() => (window.__audio?.segments ?? []).map(([a, b]) => [Math.round(a), Math.round(b)])).catch(() => []);
  await writeFile(join(output, "results.json"), JSON.stringify(results, null, 2));
  await click(".shutter").catch(() => undefined); // end the session (DELETE /v1/sessions)
  await delay(1500);
  app.quit();
}

main().catch((err) => {
  console.error(err);
  app.exit(1);
});
