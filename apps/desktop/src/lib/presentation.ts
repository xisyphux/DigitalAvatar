import {
  AVATAR_TEXT_STREAM_KEY_RE,
  type PlaybackPayload,
  type PlaybackPhase,
  type PresentationStatePayload,
  type PresentationStatus,
  type PresentationWebsiteCue,
  type SlideImages,
  type SlideSummary,
} from "@da/protocol";
import type { PresentationWebsiteSite } from "../../electron/api.js";
import type { OacMessage } from "./oacChannel.js";
import type { DeckWebsite, DeckWebsitePreview } from "./skills.js";

export interface PresentationView {
  status: PresentationStatus;
  deckId: string | null;
  sourceRequestId: string | null;
  /** The server is currently waiting for a local clip after this slide's narration. */
  videoId: string | null;
  website?: PresentationWebsiteCue;
  title: string;
  fileName: string;
  slideCount: number;
  /** Slide on screen while presenting / paused / finished; null before the talk starts. */
  currentSlide: number | null;
  plan: number[];
  images: SlideImages;
  /** Slides already rendered while `images` is still pending. */
  readySlides: number[];
  imageUrlTemplate: string;
  slides: SlideSummary[];
  message: string;
  /** Requested talk length ("请用5分钟介绍"); null = no time limit. */
  budgetMs: number | null;
  /** Talk time used when the state arrived (`elapsedAtMs`, local clock); it only runs while presenting. */
  elapsedMs: number;
  elapsedAtMs: number;
}

/** Merges a `presentation.state`; slide summaries are only resent when the deck changes. */
export function presentationReducer(
  prev: PresentationView | null,
  p: PresentationStatePayload,
  receivedAtMs = Date.now(),
): PresentationView {
  const deckId = p.deck_id ?? null;
  const slides = p.slides ?? (prev && prev.deckId === deckId ? prev.slides : []);
  return {
    status: p.status,
    deckId,
    sourceRequestId: p.source_request_id ?? null,
    videoId: p.video_id ?? null,
    ...(p.website ? { website: p.website } : {}),
    title: p.title ?? "",
    fileName: p.file_name ?? "",
    slideCount: p.slide_count ?? 0,
    currentSlide: p.current_slide ?? null,
    plan: p.plan ?? [],
    images: p.images ?? "pending",
    readySlides: p.ready_slides ?? [],
    imageUrlTemplate: p.image_url_template ?? "",
    slides,
    message: p.message ?? "",
    budgetMs: p.budget_ms ?? null,
    elapsedMs: p.elapsed_ms ?? 0,
    elapsedAtMs: receivedAtMs,
  };
}

export interface TalkTime {
  budgetMs: number;
  elapsedMs: number;
  /** Negative once the talk runs over. */
  remainingMs: number;
}

/** Time used and left under a time budget, advanced locally while presenting; null without a budget. */
export function talkTime(view: PresentationView, nowMs: number): TalkTime | null {
  if (view.budgetMs === null) return null;
  const running = view.status === "presenting" ? Math.max(0, nowMs - view.elapsedAtMs) : 0;
  const elapsedMs = view.elapsedMs + running;
  return { budgetMs: view.budgetMs, elapsedMs, remainingMs: view.budgetMs - elapsedMs };
}

/** The slide to show: the one being presented, else the first planned one, else slide 1 (preview). */
export function displayedSlide(view: PresentationView): number | null {
  if (!view.deckId || view.slideCount === 0) return null;
  return view.currentSlide ?? view.plan[0] ?? 1;
}

export function slideImageUrl(view: PresentationView, slide: number): string | null {
  if (!view.imageUrlTemplate) return null;
  if (view.images !== "ready" && !(view.images === "pending" && view.readySlides.includes(slide))) return null;
  return view.imageUrlTemplate.replace("{n}", String(slide));
}

/** Whether the slide stage replaces the full-screen avatar (the avatar moves to a corner). */
export function presentationOnStage(view: PresentationView | null): boolean {
  if (!view) return false;
  if (view.status === "loading") return true;
  return view.deckId !== null && view.status !== "idle" && view.status !== "error";
}

function websitePageOnStage(view: PresentationView | null): number | null {
  if (!view?.deckId || view.status !== "presenting" || view.videoId || view.currentSlide === null ||
      view.currentSlide > view.slideCount) return null;
  return view.currentSlide;
}

/** A website can open only during its designated slide. */
export function websiteOnStage(
  view: PresentationView | null,
  website: DeckWebsite | null,
): PresentationWebsiteSite | null {
  return website && websitePageOnStage(view) === website.slide ? website.site : null;
}

export function websitePreviewOnStage(view: PresentationView | null, previews: readonly DeckWebsitePreview[]): DeckWebsitePreview | null {
  const slide = websitePageOnStage(view);
  return previews.find((preview) => preview.slide === slide) ?? null;
}

const PLAYBACK_PHASES: Record<string, PlaybackPhase> = {
  stream_begin: "started",
  stream_end: "ended",
  stream_cancel: "cancelled",
};

/** OAC reports each avatar reply's playback as a `client_playback` stream; the presenter paces slides on it. */
export function playbackEvent(message: OacMessage, correlateAnswer = false): PlaybackPayload | null {
  if (message.kind !== "chat_signal" || !message.streamKey) return null;
  if (message.payload.stream_type !== "client_playback") return null;
  const phase = PLAYBACK_PHASES[message.signalType];
  if (!phase) return null;
  const playback: PlaybackPayload = { phase, stream_key: message.streamKey.slice(0, 128) };
  const signal = message.payload.signal_data;
  if (correlateAnswer && signal && typeof signal === "object" && "avatar_text_stream_key" in signal) {
    const key = signal.avatar_text_stream_key;
    if (typeof key === "string" && key.length <= 128 && AVATAR_TEXT_STREAM_KEY_RE.test(key)) {
      playback.avatar_text_stream_key = key;
    }
  }
  return playback;
}

export const PRESENTATION_STATUS_TEXT: Record<PresentationStatus, string> = {
  idle: "未打开",
  loading: "正在打开",
  ready: "已打开",
  presenting: "讲解中",
  paused: "已暂停",
  finished: "已讲完",
  error: "打开失败",
};
