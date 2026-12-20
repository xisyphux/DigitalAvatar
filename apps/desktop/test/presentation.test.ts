import type { PresentationStatePayload } from "@da/protocol";
import { afterEach, describe, expect, it, vi } from "vitest";
import { presentationUploadUrl } from "../src/lib/api.js";
import { parseOacMessage } from "../src/lib/oacChannel.js";
import { startWebsitePreviews } from "../src/ui/useWebsiteStage.js";
import {
  displayedSlide,
  playbackEvent,
  presentationOnStage,
  presentationReducer,
  slideImageUrl,
  talkTime,
  websiteOnStage,
  websitePreviewOnStage,
} from "../src/lib/presentation.js";

const loaded: PresentationStatePayload = {
  status: "ready",
  deck_id: "deck-1",
  slide_count: 3,
  images: "pending",
  image_url_template: "http://srv:8100/v1/sessions/s/presentation/deck-1/slides/{n}.png",
  slides: [{ number: 1, title: "封面" }, { number: 2, title: "背景" }, { number: 3, title: "附录", hidden: true }],
};

describe("presentationReducer", () => {
  it("keeps slide summaries across updates of the same deck and drops them for a new deck", () => {
    let view = presentationReducer(null, loaded);
    view = presentationReducer(view, { status: "presenting", deck_id: "deck-1", slide_count: 3, current_slide: 2,
      plan: [1, 2], images: "ready", image_url_template: loaded.image_url_template });
    expect(view.slides.map((s) => s.title)).toEqual(["封面", "背景", "附录"]);
    expect(displayedSlide(view)).toBe(2);
    expect(slideImageUrl(view, 2)).toBe("http://srv:8100/v1/sessions/s/presentation/deck-1/slides/2.png");
    expect(presentationReducer(view, { status: "loading" }).slides).toEqual([]);
  });

  it("shows a loaded deck from slide 1 and never shows images before they are rendered", () => {
    const view = presentationReducer(null, loaded);
    expect(displayedSlide(view)).toBe(1);
    expect(slideImageUrl(view, 1)).toBeNull();
    expect(presentationOnStage(view)).toBe(true);
    expect(presentationOnStage(presentationReducer(view, { status: "error", message: "x" }))).toBe(false);
  });

  it("uses slides that are already rendered while the rest of the deck is pending", () => {
    const view = presentationReducer(null, { ...loaded, ready_slides: [1] });
    expect(slideImageUrl(view, 1)).toContain("/slides/1.png");
    expect(slideImageUrl(view, 2)).toBeNull();
  });
});

describe("talkTime", () => {
  const timed: PresentationStatePayload = { ...loaded, status: "presenting", plan: [1, 2], budget_ms: 300_000,
    elapsed_ms: 60_000 };

  it("counts down locally only while presenting", () => {
    const view = presentationReducer(null, timed, 1_000);
    expect(talkTime(view, 11_000)).toEqual({ budgetMs: 300_000, elapsedMs: 70_000, remainingMs: 230_000 });
    const paused = presentationReducer(view, { ...timed, status: "paused", elapsed_ms: 70_000 }, 11_000);
    expect(talkTime(paused, 99_000)?.elapsedMs).toBe(70_000); // questions and pauses do not use up the time
  });

  it("goes negative when the talk runs over and is absent without a budget", () => {
    const view = presentationReducer(null, { ...timed, elapsed_ms: 299_000 }, 0);
    expect(talkTime(view, 5_000)?.remainingMs).toBe(-4_000);
    expect(talkTime(presentationReducer(null, loaded), 5_000)).toBeNull();
  });
});

describe("websiteOnStage", () => {
  const configured = { slide: 2, site: "akool-live-camera" } as const;
  const presenting = { ...loaded, status: "presenting", current_slide: 2, source_request_id: "pfr-1" } as const;

  it("shows the website only on the configured live slide", () => {
    const current = presentationReducer(null, presenting);
    expect(current.sourceRequestId).toBe("pfr-1");
    expect(websiteOnStage(current, configured)).toBe("akool-live-camera");
    expect(websiteOnStage(current, null)).toBeNull();
    expect(websiteOnStage(presentationReducer(current, { ...presenting, current_slide: 1 }), configured)).toBeNull();
    for (const status of ["ready", "paused", "finished", "error"] as const) {
      expect(websiteOnStage(presentationReducer(current, { ...presenting, status }), configured)).toBeNull();
    }
  });

  it("uses a website during narration and removes it while the local video cue is active", () => {
    const waiting = presentationReducer(null, { ...presenting, video_id: "video-1" });
    expect(waiting.videoId).toBe("video-1");
    expect(websiteOnStage(waiting, configured)).toBeNull();
    expect(presentationReducer(waiting, { ...presenting, status: "paused" }).videoId).toBeNull();
  });

  it("replaces website cues and clears them on fallback or advancing", () => {
    const website = { id: "website-1", site: "akool-live-camera" } as const;
    const loading = presentationReducer(null, { ...presenting, website });
    const started = presentationReducer(loading, { ...presenting, website: { ...website, section: 0 } });
    expect(loading.website?.section).toBeUndefined();
    expect(started.website?.section).toBe(0);
    expect(presentationReducer(started, presenting).website).toBeUndefined();
    expect(presentationReducer(started, { ...presenting, current_slide: 3 }).website).toBeUndefined();
  });

  it("only selects a preview on the designated live slide before an MP4 takes over", () => {
    const preview = { slide: 2, sites: ["qualcomm-ces", "sunfeast"] } as const;
    expect(websitePreviewOnStage(presentationReducer(null, presenting), [preview])).toBe(preview);
    for (const state of [
      { ...presenting, current_slide: 1 },
      { ...presenting, status: "paused" as const },
      { ...presenting, video_id: "video-1" },
      { ...presenting, slide_count: 1 },
    ]) expect(websitePreviewOnStage(presentationReducer(null, state), [preview])).toBeNull();
  });
});

describe("local website preview sequence", () => {
  afterEach(() => vi.useRealTimers());

  it("keeps the slide visible initially, shows each successful site in order, and returns to the slide", async () => {
    vi.useFakeTimers();
    const show = vi.fn(async () => true);
    const status = vi.fn();
    const stop = startWebsitePreviews(["qualcomm-ces", "sunfeast"], show, status);

    await vi.advanceTimersByTimeAsync(2999);
    expect(show).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(show.mock.calls).toEqual([["qualcomm-ces"]]);
    await vi.advanceTimersByTimeAsync(4000);
    expect(show.mock.calls).toEqual([["qualcomm-ces"], ["sunfeast"]]);
    await vi.advanceTimersByTimeAsync(4000);
    expect(show.mock.calls).toEqual([["qualcomm-ces"], ["sunfeast"], [null]]);
    expect(status.mock.calls).toEqual([["loading"], ["live"], ["loading"], ["live"], [null]]);
    stop();
    expect(show).toHaveBeenCalledTimes(3);
  });

  it("skips unreachable sites and cancels an in-flight preview on pause or slide change", async () => {
    vi.useFakeTimers();
    let finish!: (value: boolean) => void;
    const pending = new Promise<boolean>((resolve) => { finish = resolve; });
    const show = vi.fn(async () => true).mockRejectedValueOnce(new Error("unavailable"))
      .mockReturnValueOnce(pending);
    const status = vi.fn();
    const stop = startWebsitePreviews(["qualcomm-ces", "sunfeast", "livex-ai"], show, status);

    await vi.advanceTimersByTimeAsync(3001);
    expect(show.mock.calls).toEqual([["qualcomm-ces"], ["sunfeast"]]);
    expect(status.mock.calls).toEqual([["loading"], ["fallback"], ["loading"]]);
    stop();
    finish(true);
    await vi.advanceTimersByTimeAsync(10000);
    expect(show.mock.calls).toEqual([["qualcomm-ces"], ["sunfeast"], [null]]);
    expect(status.mock.calls).toEqual([["loading"], ["fallback"], ["loading"]]);
  });
});

describe("presentationUploadUrl", () => {
  it("sends only local slide numbers and preserves the source upload binding", () => {
    const upload = new URL(presentationUploadUrl("http://localhost:8100", "http://foreign/api/presentation?request_id=req-1&video_slides=9", [16, 17]));
    expect(upload.origin).toBe("http://localhost:8100");
    expect(upload.searchParams.getAll("request_id")).toEqual(["req-1"]);
    expect(upload.searchParams.getAll("video_slides")).toEqual(["16", "17"]);
  });

  it("replaces server-provided website metadata with the local binding", () => {
    const upload = new URL(presentationUploadUrl("http://localhost:8100", "/api/presentation?website_slide=9", [], 4));
    expect(upload.searchParams.getAll("website_slide")).toEqual(["4"]);
  });

  it("does not add media metadata without local authorization", () => {
    const upload = new URL(presentationUploadUrl("http://localhost:8100",
      "/api/presentation?request_id=req-1&video_slides=9&website_slide=4", []));
    expect(upload.searchParams.has("video_slides")).toBe(false);
    expect(upload.searchParams.has("website_slide")).toBe(false);
  });
});

describe("playbackEvent", () => {
  const signal = (type: string, streamType: string) => parseOacMessage(JSON.stringify({
    header: { name: "ChatSignal" },
    payload: { type, stream_type: streamType, stream_key: "stream_1_0", stream_producer: "FlashHead" },
  }));

  it.each([
    ["stream_begin", "started"],
    ["stream_end", "ended"],
    ["stream_cancel", "cancelled"],
  ])("maps client_playback %s to %s", (type, phase) => {
    expect(playbackEvent(signal(type, "client_playback"))).toEqual({ phase, stream_key: "stream_1_0" });
  });

  it("ignores other streams", () => {
    expect(playbackEvent(signal("stream_end", "avatar_audio"))).toBeNull();
  });

  it.each(["stream_begin", "stream_end", "stream_cancel"])("correlates %s only in the opted-in session", (type) => {
    const message = parseOacMessage(JSON.stringify({
      header: { name: "ChatSignal" },
      payload: { type, stream_type: "client_playback", stream_key: "stream_1_0",
        signal_data: { avatar_text_stream_key: "s_example-r1:stream_3_2" } },
    }));
    expect(playbackEvent(message, true)?.avatar_text_stream_key).toBe("s_example-r1:stream_3_2");
    expect(playbackEvent(message)).not.toHaveProperty("avatar_text_stream_key");
  });

  it.each(["stream_3_2", "s_example:stream_3_2 other", 12, "s_example:stream_3_2\n"])(
    "drops malformed answer provenance %s", (key) => {
      const message = parseOacMessage(JSON.stringify({
        header: { name: "ChatSignal" },
        payload: { type: "stream_end", stream_type: "client_playback", stream_key: "stream_1_0",
          signal_data: { avatar_text_stream_key: key } },
      }));
      expect(playbackEvent(message, true)).toEqual({ phase: "ended", stream_key: "stream_1_0" });
    },
  );
});
