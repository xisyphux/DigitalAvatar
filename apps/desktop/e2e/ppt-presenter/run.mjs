// PPT presenter E2E: saves the present-ppt skill, starts a conversation, presses "开始讲解", then records slide changes,
// avatar audio, a mid-talk question, "continue", a "next" button press and "stop". Results → $DA_E2E_OUTPUT.
// DA_E2E_REQUEST types that request instead of pressing the button; DA_E2E_SCENARIO=timed then lets the talk run to
// its end (e.g. DA_E2E_REQUEST="请用5分钟介绍这个PPT" to measure the time budget).
// DA_E2E_SCENARIO=webpage verifies the AKOOL Chrome window on slide 4. webpage-fallback simulates a DNS failure.
// DA_E2E_SCENARIO=webpage-through verifies Chrome scrolls with narration on slide 4 and returns to PPT.
// DA_E2E_SCENARIO=video-through uses two local MP4s and checks that slides 1–3 advance after playback.
import { app, BrowserWindow } from "electron";
import childProcess, { execFileSync } from "node:child_process";
import { readFile, realpath, stat, writeFile } from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { join } from "node:path";
import { StringDecoder } from "node:string_decoder";
import { setTimeout as delay } from "node:timers/promises";
import { isPresentationVideoPath } from "../../dist-electron/presentationVideoPolicy.js";

const output = process.env.DA_E2E_OUTPUT;
const deck = process.env.DA_E2E_DECK;
const address = process.env.DA_E2E_ORCHESTRATOR ?? "http://127.0.0.1:8100";
const scenario = process.env.DA_E2E_SCENARIO ?? "controls";
const uninterruptedWebsite = scenario === "webpage-through";
const akoolSections = ["Streaming Avatar", "Real-time Translation", "Live Face Swap"];
const uninterruptedVideo = scenario === "video-through";
const videoSlides = [1, 2];
const returnSlide = 3;
const checkWebpage = uninterruptedWebsite || scenario === "webpage" || scenario === "webpage-fallback";
const simulateOfflineWebsite = scenario === "webpage-fallback";
const checkWindowFocus = Boolean(process.env.DA_E2E_WINDOW_MANAGER);
const request = process.env.DA_E2E_REQUEST ??
  (uninterruptedVideo ? "请依次讲解这份 PPT 的第 1、2、3 页，只讲这三页。每页简要说明。" :
    uninterruptedWebsite ? "请按 AKOOL Live Camera 官网演示技能，依次讲解这份 PPT 的第 3、4、5 页，只讲这三页。" :
    checkWebpage ? "请用PPT讲解技能，按顺序只讲这份PPT的第3、4、5页，从第3页开始。" : undefined);
const chrome = checkWebpage ? observeDemoChrome() : null;
// Start the built app after installing the probe. The observer only runs in this test process.
await import("../../dist-electron/main.js");

const SKILL = `---
name: present-ppt
description: 当用户要求讲解、介绍或汇报 PPT 时使用
---
# PPT 讲解

PPT 文件位置：${deck}
${checkWebpage ? "PPT 网页：4 akool-live-camera\n" : ""}
`;

function observePackets(visit) {
  const decoder = new StringDecoder("utf8");
  let tail = "";
  return (chunk) => {
    const packets = (tail + decoder.write(Buffer.from(chunk))).split("\0");
    tail = packets.pop();
    for (const packet of packets) visit(JSON.parse(packet));
  };
}

function observeDemoChrome() {
  const spawn = childProcess.spawn;
  const alive = new Set();
  let current;
  let nextId = 2_000_000_000;
  childProcess.spawn = function (executable, args, options) {
    if (!Array.isArray(args) || !args.includes("--remote-debugging-pipe") ||
        !args.some((arg) => arg.startsWith("--user-data-dir=") && arg.includes("da-presentation-chrome-"))) {
      return Reflect.apply(spawn, this, arguments);
    }
    const chromeArgs = simulateOfflineWebsite ? ["--host-resolver-rules=MAP main.akool.com ~NOTFOUND", ...args] : args;
    const child = spawn(executable, chromeArgs, options);
    const writer = child.stdio[3];
    const reader = child.stdio[4];
    if (!writer || !reader) throw Error("The demo Chrome has no DevTools pipe");
    const probe = { child, write: writer.write.bind(writer), pending: new Map() };
    current = probe;
    alive.add(probe);
    const outbound = observePackets(({ method, params, sessionId }) => {
      if (method === "Target.attachToTarget") probe.targetId = params.targetId;
      if (method === "Page.navigate") probe.sessionId = sessionId;
      if (method === "Overlay.highlightNode") probe.highlightedCard = params.backendNodeId;
    });
    writer.write = function (chunk) {
      outbound(chunk);
      return probe.write(...arguments);
    };
    reader.on("data", observePackets(({ id, error, result }) => {
      probe.pending.get(id)?.(error ? Error(error.message) : null, result);
    }));
    const ended = () => {
      alive.delete(probe);
      for (const settle of probe.pending.values()) settle(Error("Demo Chrome exited"));
    };
    child.once("exit", ended);
    child.once("error", ended);
    return child;
  };
  syncBuiltinESMExports();
  return {
    live: () => alive.size > 0,
    launched: () => Boolean(current?.child.pid),
    target: () => alive.has(current) && current.sessionId ? current : null,
    command(method, params = {}, browser = false) {
      const probe = this.target();
      if (!probe) throw Error("The demo Chrome target is closed");
      const id = nextId++;
      const sessionId = browser ? undefined : probe.sessionId;
      return new Promise((resolve, reject) => {
        const settle = (error, result) => {
          clearTimeout(timer);
          probe.pending.delete(id);
          if (error) reject(error);
          else resolve(result);
        };
        const timer = setTimeout(() => settle(Error(`Chrome observation timed out for ${method}`)), 5000);
        probe.pending.set(id, settle);
        probe.write(JSON.stringify({ id, method, params, sessionId }) + "\0", (error) => {
          if (error) settle(error);
        });
      });
    },
  };
}

async function localVideoPath(variable) {
  const value = process.env[variable];
  if (!value) throw Error(`Set ${variable} to a local MP4 file`);
  const file = (await realpath(value).catch(() => "")).normalize("NFC");
  if (!isPresentationVideoPath(file) || !(await stat(file).catch(() => null))?.isFile()) {
    throw Error(`${variable} must resolve to an existing regular MP4 file`);
  }
  return file;
}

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

function audibleTime(audio, start, end) {
  return audio.reduce((total, [from, to]) =>
    total + Math.max(0, Math.min(end, to) - Math.max(start, from)), 0);
}

function narratedSlides(timeline, audio, expected = [3, 4, 5]) {
  const slides = [];
  for (const [time, key] of timeline) {
    const [counter, status] = key.split("|");
    if (status === "已暂停") throw Error("The presentation paused during uninterrupted narration");
    if (status === "已讲完") {
      if (slides.length > 0) slides.at(-1).end = time;
      break;
    }
    if (status !== "讲解中") continue;
    const number = Number(/^第 (\d+) \//.exec(counter)?.[1]);
    const previous = slides.at(-1);
    if (previous?.number === number) continue;
    if (previous) previous.end = time;
    slides.push({ number, start: time, end: null });
  }
  if (slides.map((slide) => slide.number).join(",") !== expected.join(",") || slides.at(-1)?.end === null) {
    throw Error(`Expected only slides ${expected} followed by completion; observed ${slides.map((slide) => slide.number)}`);
  }
  return slides.map(({ number, start, end }) => {
    const audioMs = audibleTime(audio, start, end);
    if (audioMs < 300) throw Error(`Slide ${number} had no recorded narration`);
    return { number, start, end, audioMs };
  });
}

async function main() {
  await app.whenReady();
  const win = await poll("window", () => BrowserWindow.getAllWindows()[0]);
  win.setSize(1440, 900);
  const wc = win.webContents;
  if (!checkWebpage) wc.setBackgroundThrottling(false);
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
  const view = () => call(() => {
    const image = document.querySelector(".slide-image");
    const website = document.querySelector("[data-website-status]");
    const section = website?.getAttribute("data-website-section");
    return {
      counter: document.querySelector(".slide-counter")?.textContent ?? null,
      status: document.querySelector(".slide-status")?.textContent ?? null,
      image: image instanceof HTMLImageElement && image.naturalWidth > 0,
      message: document.querySelector(".slide-message")?.textContent ?? null,
      timer: document.querySelector(".slide-timer")?.textContent ?? null,
      website: website?.getAttribute("data-website-status") ?? null,
      websiteSection: section == null ? null : Number(section),
    };
  });
  const liveWebsite = async () => {
    const current = await view();
    const target = chrome.target();
    if (!current.counter?.startsWith("第 4 /") || current.website !== "live" || !target ||
        (checkWindowFocus && win.isFocused())) return null;
    const { targetInfo } = await chrome.command("Target.getTargetInfo", { targetId: target.targetId }, true);
    const { bounds } = await chrome.command("Browser.getWindowForTarget", { targetId: target.targetId }, true);
    const { title } = targetInfo;
    const url = new URL(targetInfo.url);
    if (url.origin !== "https://main.akool.com" || !/^\/live-camera\/?$/.test(url.pathname) || !/\bAkool\b/i.test(title)) {
      throw Error("Chrome did not load the official AKOOL Live Camera page");
    }
    if (bounds.windowState === "minimized" || !(bounds.width > 0) || !(bounds.height > 0)) {
      throw Error("The official AKOOL page is outside a visible Chrome window");
    }
    return { url: url.href, title, bounds, chromePid: target.child.pid };
  };
  const browserScreenshot = async (name) => {
    const { data } = await chrome.command("Page.captureScreenshot", { format: "png" });
    await writeFile(join(output, name), Buffer.from(data, "base64"));
  };
  const recordLiveWebsite = async (name, screenshot) => {
    const info = await poll(name, liveWebsite, 30000);
    const visibleSince = await now();
    const { product: browserProduct } = await chrome.command("Browser.getVersion", {}, true);
    if (!/^Chrome\//.test(browserProduct)) throw Error("The demo is not running in Chrome");
    await browserScreenshot(screenshot);
    await step(name, { ...await view(), ...info, browserProduct });
    return visibleSince;
  };
  const recordWebsiteSection = async (index, section, previous) => {
    const start = await poll(`browser scroll completed for ${section}`, async () => {
      const current = await view();
      return current.websiteSection === index && await liveWebsite() ? Math.round(await now()) : null;
    }, 120000);
    const backendNodeId = chrome.target()?.highlightedCard;
    if (!backendNodeId || previous?.backendNodeId === backendNodeId) throw Error(`No distinct Chrome card for ${section}`);
    const { object: { objectId } } = await chrome.command("DOM.resolveNode", { backendNodeId });
    let location;
    try {
      const { result } = await chrome.command("Runtime.callFunctionOn", {
        objectId, returnByValue: true, functionDeclaration: `function () {
          const heading = this.querySelector("h1,h2,h3,h4,h5,h6");
          if (!heading) return null;
          const { top, bottom } = heading.getBoundingClientRect();
          return { title: heading.textContent.trim(), top, bottom, viewport: innerHeight, scrollY };
        }`,
      });
      location = result.value;
    } finally {
      await chrome.command("Runtime.releaseObject", { objectId }).catch(() => {});
    }
    if (!location || location.title !== section || location.top < 0 || location.bottom > location.viewport ||
        !Number.isFinite(location.scrollY) || location.scrollY <= 0) {
      throw Error(`Chrome did not scroll ${section} into view`);
    }
    const { scrollY } = location;
    const documentTop = location.top + scrollY;
    // Two neighboring cards can share a row on a wide Chrome window.
    if (previous && documentTop > previous.documentTop + 3 && scrollY <= previous.scrollY) {
      throw Error(`Chrome did not advance when scrolling to ${section}`);
    }
    const screenshot = `04-website-section-${index}.png`;
    await browserScreenshot(screenshot);
    const entry = { index, section, start, scrollY, documentTop, backendNodeId, screenshot };
    await step(`scrolled to ${section}`, { ...await view(), ...entry });
    return entry;
  };
  const sendText = async (text) => {
    await click("button[aria-label='对话记录']");
    await setValue("input[aria-label='发送文字']", text);
    await call(() => document.querySelector(".composer").requestSubmit());
    await click(".transcript-sheet button[aria-label='关闭']");
  };
  const audioTimeline = () => call(() => (window.__audio?.segments ?? []).map(([a, b]) =>
    [Math.round(a), Math.round(b)]));

  let stage = "boot";
  try {
    if (uninterruptedVideo && (!deck || /[\r\n]/.test(deck))) throw Error("Invalid local PPT path");
    const videoFiles = uninterruptedVideo
      ? await Promise.all(["DA_E2E_VIDEO_FIRST", "DA_E2E_VIDEO_SECOND"].map(localVideoPath))
      : [];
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
    const skillName = uninterruptedWebsite ? "present-akool-live-camera" : "present-ppt";
    if (uninterruptedWebsite) {
      const skillUrl = new URL("../../examples/present-akool-live-camera/SKILL.md", import.meta.url);
      const example = await readFile(skillUrl, "utf8");
      const pathLine = /^PPT 文件位置：[^\r\n]*$/m;
      if (!pathLine.test(example)) throw Error("The example skill is missing a deck path");
      const configured = example.replace(pathLine, () => `PPT 文件位置：${deck}`);
      await poll("skill importer", () => exists(".skill-toolbar input[type='file']"));
      await call((skill) => {
        const input = document.querySelector(".skill-toolbar input[type='file']");
        const files = new DataTransfer();
        files.items.add(new File([skill], "SKILL.md", { type: "text/markdown" }));
        input.files = files.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      }, configured);
    } else {
      await poll("skill library", () => exists(".skill-item[data-skill='present-ppt'] .skill-open"));
      await click(".skill-item[data-skill='present-ppt'] .skill-open");
      const bindings = videoFiles.map((file, index) => `PPT 视频：${videoSlides[index]} ${file}\n`).join("");
      await setValue(".skill-editor", SKILL + bindings);
    }
    await poll("skill parsed", () => call((name) => document.querySelector(".skill-status")?.textContent.includes(name), skillName));
    results.skillPaths = await call(() => [...document.querySelectorAll(".skill-path .row-label")].map((x) => x.textContent));
    if ((uninterruptedWebsite || uninterruptedVideo) && (results.skillPaths.length !== 1 || results.skillPaths[0] !== deck)) {
      throw Error("The skill could not resolve the exact deck path");
    }
    await shot("01-skill-sheet.png");
    await click(".skill-save");
    await poll("skill saved", () => exists(`.skill-item[data-skill='${skillName}']`));
    await click(".skill-sheet button[aria-label='关闭']");

    stage = "connect";
    await click(".shutter");
    await poll("avatar video", () => call(() => {
      const v = document.querySelector(".stage .media.avatar video");
      return !!v && v.srcObject && v.videoWidth > 0;
    }), 60000);
    if (uninterruptedWebsite) {
      await poll("avatar audio track", () => call(() =>
        document.querySelector(".stage .media.avatar video")?.srcObject?.getAudioTracks().length > 0), 30000);
    }
    await delay(6000); // OAC ignores DataChannel text during stream_start_delay
    await step("avatar connected");

    // Avatar audio monitor + slide timeline, both on the renderer clock.
    await call((recordAudio, recordVideo) => {
      const video = document.querySelector(".stage .media.avatar video");
      if (recordAudio) {
        const recorder = new MediaRecorder(new MediaStream(video.srcObject.getAudioTracks()),
          { mimeType: "audio/webm;codecs=opus" });
        const chunks = [];
        recorder.ondataavailable = ({ data }) => { if (data.size > 0) chunks.push(data); };
        recorder.start(1000);
        window.__narrationRecording = { recorder, chunks };
      }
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
      if (recordVideo) {
        window.__clips = [];
        const recordClip = ({ target, type }) => {
          if (!(target instanceof HTMLVideoElement) || !target.matches(".presentation-clip")) return;
          const page = document.querySelector(".slide-counter")?.textContent ?? "";
          window.__clips.push({
            event: type, page: Number(/^第 (\d+) \//.exec(page)?.[1]), id: target.dataset.videoId,
            t: Math.round(performance.now()), src: target.currentSrc,
            width: target.videoWidth, current: target.currentTime, duration: target.duration,
          });
        };
        document.addEventListener("playing", recordClip, true);
        document.addEventListener("ended", recordClip, true);
      }
      let last = "";
      setInterval(() => {
        const key = [document.querySelector(".slide-counter")?.textContent, document.querySelector(".slide-status")?.textContent,
          !!document.querySelector(".slide-image"), document.querySelector("[data-website-status]")?.getAttribute("data-website-status")].join("|");
        if (key !== last) { last = key; window.__timeline.push([Math.round(performance.now()), key]); }
      }, 50);
    }, uninterruptedWebsite, uninterruptedVideo);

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
    const firstSlide = checkWebpage ? 3 : 1;
    await poll(`presenting slide ${firstSlide}`, async () => {
      const current = await view();
      return current.counter?.startsWith(`第 ${firstSlide} /`) && current.status === "讲解中";
    }, 60000);
    await step(`presenting slide ${firstSlide}`, await view());
    await poll("slide image", async () => (await view()).image, 60000);
    await step("slide image shown", await view());
    if (!checkWebpage && !uninterruptedVideo) await delay(4000);
    await shot(`03-slide-${firstSlide}.png`);

    if (uninterruptedVideo) {
      const count = Number(/\/ (\d+) 页$/.exec((await view()).counter ?? "")?.[1]);
      if (!(count >= returnSlide)) throw Error("The video test needs a deck of at least three slides");
      const clips = [];
      for (const page of videoSlides) {
        stage = `video-on-slide-${page}`;
        const play = await poll(`MP4 plays on page ${page}`, () => call((number) =>
          window.__clips.find((event) => event.page === number && event.event === "playing"), page), 120000);
        if (!play.id || !play.src.startsWith("app://desktop/_presentation-video/") || play.width <= 0 ||
            !Number.isFinite(play.duration) || play.duration <= 0) {
          throw Error(`Unexpected local media on page ${page}`);
        }
        await step(`local MP4 playing on slide ${page}`, { page, width: play.width, duration: play.duration });
        const end = await poll(`MP4 plays to the end on page ${page}`, () => call((id) =>
          window.__clips.find((event) => event.id === id && event.event === "ended"), play.id), 185000);
        if (end.page !== page || !Number.isFinite(end.current) || end.current < play.duration - 0.2) {
          throw Error(`Clip ended prematurely or outside its slide on page ${page}`);
        }
        clips.push({ play, end });
        await step(`local MP4 ended on slide ${page}`, { page, duration: end.duration });
      }
      stage = "video-return";
      await poll("return to PPT on slide 3", async () => {
        const current = await view();
        return current.counter?.startsWith(`第 ${returnSlide} /`) && current.image && !await exists(".presentation-clip");
      }, 60000);
      await step("returned to PPT on slide 3", await view());
      await shot("07-video-return.png");
      await poll("uninterrupted video talk finished", () => call(() =>
        window.__timeline.some(([, key]) => key.split("|")[1] === "已讲完")), 120000, 200);
      const finalSlide = await view();
      if (!finalSlide.counter?.startsWith(`第 ${returnSlide} /`) || !finalSlide.image || await exists(".presentation-clip")) {
        throw Error("The finished presentation did not keep PPT slide 3 visible");
      }
      const audio = await audioTimeline();
      results.narration = narratedSlides(await call(() => window.__timeline), audio, [...videoSlides, returnSlide]);
      for (const { play, end } of clips) {
        const slide = results.narration.find(({ number }) => number === play.page);
        if (audibleTime(audio, slide.start, play.t) < 300 || end.t > slide.end) {
          throw Error(`Slide ${play.page} did not finish its narration and clip before advancing`);
        }
      }
      results.clips = clips;
      await step("finished the talk on slide 3", finalSlide);
    } else if (checkWebpage) {
      stage = "website-off-slide";
      if ((await view()).website || chrome.live()) throw Error("The website is already showing before its slide");

      stage = "website-slide";
      await poll("automatic transition to slide 4", async () => (await view()).counter?.startsWith("第 4 /"), 120000);
      let narrationSince = await now();
      if (simulateOfflineWebsite) {
        await poll("website failure falls back to PPT", async () => {
          const current = await view();
          return current.counter?.startsWith("第 4 /") && current.website === "fallback" &&
            current.image && !chrome.live();
        }, 30000);
        if (!chrome.launched()) throw Error("Google Chrome was not available for the DNS failure test");
        await step("website failure falls back to PPT", await view());
        await shot("04-website-fallback.png");
      } else {
        const visibleSince = await recordLiveWebsite("official AKOOL page loaded on slide 4", "04-website-live.png");
        if (uninterruptedWebsite) narrationSince = visibleSince;
      }

      if (scenario === "webpage") {
        stage = "website-pause";
        await click(".slide-controls button[aria-label='暂停讲解']");
        await poll("pause restores slide 4", async () => {
          const current = await view();
          return current.counter?.startsWith("第 4 /") && current.status === "已暂停" &&
            current.image && !current.website && !chrome.live();
        });
        await step("paused with PPT on slide 4", await view());
        await shot("05-website-paused.png");
        narrationSince = await now();
        await click(".slide-controls button[aria-label='继续讲解']");
        await recordLiveWebsite("resume reopens the AKOOL page", "06-website-resumed.png");
      }

      if (uninterruptedWebsite) {
        results.websiteSections = [];
        for (const [index, section] of akoolSections.entries()) {
          stage = `website-section-${index}`;
          results.websiteSections.push(await recordWebsiteSection(index, section, results.websiteSections.at(-1)));
        }
      }

      stage = "website-return";
      await poll("automatic return to PPT on slide 5", async () => {
        const current = await view();
        return current.counter?.startsWith("第 5 /") && current.image && !current.website &&
          !chrome.live() && (!checkWindowFocus || win.isFocused());
      }, 120000);
      const returnedAt = await now();
      const heardNarration = audibleTime(await audioTimeline(), narrationSince, returnedAt) >= 300;
      if (!heardNarration) throw Error(uninterruptedWebsite
        ? "Slide 4 advanced without audible narration while the AKOOL page was visible"
        : "Slide 4 advanced without audible narration");
      await step("automatically returned to PPT on slide 5", await view());
      await shot("07-website-return.png");
      if (uninterruptedWebsite) {
        stage = "website-finished";
        await poll("uninterrupted talk finished", () => call(() =>
          window.__timeline.some(([, key]) => key.split("|")[1] === "已讲完")), 120000, 200);
        const audio = await audioTimeline();
        results.narration = narratedSlides(await call(() => window.__timeline), audio);
        const slide4 = results.narration.find(({ number }) => number === 4);
        for (const [index, cue] of results.websiteSections.entries()) {
          const end = results.websiteSections[index + 1]?.start ?? slide4.end;
          cue.end = end;
          cue.audioMs = audibleTime(audio, cue.start, end);
          if (cue.audioMs < 300) throw Error(`No audible narration while the website displayed ${cue.section}`);
        }
        const finalSlide = await view();
        if (!finalSlide.counter?.startsWith("第 5 /") || !finalSlide.image || finalSlide.website || chrome.live()) {
          throw Error("The finished presentation did not keep PPT slide 5 visible");
        }
        await step("finished PPT on slide 5", finalSlide);
        await shot("08-website-finished.png");
        await poll("closing audio finished",
          () => call(() => !window.__audio.loud && performance.now() - window.__audio.lastLoud > 3000), 90000, 200);
        const dataUrl = await call(() => new Promise((resolve, reject) => {
          const { recorder, chunks } = window.__narrationRecording;
          recorder.addEventListener("stop", () => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(new Blob(chunks, { type: recorder.mimeType }));
          }, { once: true });
          recorder.stop();
        }));
        const audioBytes = Buffer.from(dataUrl.slice(dataUrl.indexOf(",") + 1), "base64");
        if (audioBytes.length === 0) throw Error("The narration recording is empty");
        results.audioFile = "09-website-narration.webm";
        await writeFile(join(output, results.audioFile), audioBytes);
      } else {
        await click(".slide-controls button[aria-label='结束讲解']");
        await poll("stage hidden", async () => !(await exists(".slide-stage")));
      }
    } else if (scenario === "timed") {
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
  results.audio = await audioTimeline().catch(() => []);
  await writeFile(join(output, "results.json"), JSON.stringify(results, null, 2));
  await click(".shutter").catch(() => undefined); // end the session (DELETE /v1/sessions)
  await delay(1500);
  if (results.ok) app.quit();
  else app.exit(1);
}

main().catch((err) => {
  console.error(err);
  app.exit(1);
});
