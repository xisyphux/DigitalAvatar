import type { PresentationStatePayload } from "@da/protocol";
import { describe, expect, it } from "vitest";
import { parseOacMessage } from "../src/lib/oacChannel.js";
import {
  displayedSlide,
  playbackEvent,
  presentationOnStage,
  presentationReducer,
  slideImageUrl,
  talkTime,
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
});
