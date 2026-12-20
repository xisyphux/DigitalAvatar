import type { PresentationAction, PresentationWebsitePositionPayload, PresentationWebsiteSection } from "@da/protocol";
import { ChevronLeft, ChevronRight, LoaderCircle, Pause, Play, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { DesktopPresentationApi } from "../../electron/api.js";
import {
  displayedSlide,
  PRESENTATION_STATUS_TEXT,
  slideImageUrl,
  talkTime,
  type PresentationView,
} from "../lib/presentation.js";
import { formatElapsed } from "../lib/status.js";
import type { PresentationVideoCue, PresentationVideoStatus, PresentationWebsiteStage } from "../lib/sessionController.js";
import { useNow } from "./hooks.js";
import { PresentationClip } from "./PresentationClip.js";
import { useWebsiteStage } from "./useWebsiteStage.js";

interface Props {
  view: PresentationView;
  loadImage(url: string): Promise<Blob>;
  onControl(action: PresentationAction, slide?: number): void;
  website: PresentationWebsiteStage | null;
  websiteApi: Pick<DesktopPresentationApi, "showWebsite" | "websiteSections" | "scrollWebsite"> | undefined;
  onWebsiteContent(id: string, sections: PresentationWebsiteSection[]): boolean;
  onWebsitePosition(id: string, section: number, status: PresentationWebsitePositionPayload["status"]): void;
  video: PresentationVideoCue | null;
  openVideo: DesktopPresentationApi["openVideo"] | undefined;
  closeVideo: DesktopPresentationApi["closeVideo"] | undefined;
  audioOutputDeviceId?: string | null;
  onVideoStatus(id: string, status: PresentationVideoStatus): void;
}

const WEBSITE_STATUS = {
  loading: "正在用 Chrome 打开 AKOOL…",
  live: "正在 Chrome 中演示 AKOOL",
  fallback: "AKOOL 暂不可用，显示幻灯片",
};

const PREVIEW_STATUS = {
  loading: "正在用 Chrome 打开官网…",
  live: "正在 Chrome 中预览案例官网",
  fallback: "案例官网暂不可用",
};

/** Countdown of a timed talk ("请用5分钟介绍"); questions and pauses do not use up the time. */
function TalkTimer({ view }: { view: PresentationView }) {
  const now = useNow(view.budgetMs !== null && view.status === "presenting");
  const time = talkTime(view, now);
  if (!time || view.plan.length === 0) return null;
  const over = time.remainingMs < 0;
  const text = view.status === "finished"
    ? `用时 ${formatElapsed(time.elapsedMs)} / ${formatElapsed(time.budgetMs)}`
    : over ? `超时 ${formatElapsed(-time.remainingMs)}` : `剩余 ${formatElapsed(time.remainingMs)}`;
  return (
    <span className={`slide-timer${over ? " over" : ""}`}
      title={`限时 ${formatElapsed(time.budgetMs)}，已讲 ${formatElapsed(time.elapsedMs)}（回答提问和暂停不计时）`}>
      {text}
    </span>
  );
}

/** Object URLs for slide images, fetched with the session token; the next planned slide is prefetched. */
function useSlideImages(view: PresentationView, slide: number | null, loadImage: Props["loadImage"]) {
  const cache = useRef(new Map<string, string>());
  const [, setVersion] = useState(0);
  const deckId = view.deckId;

  useEffect(() => {
    const urls = cache.current;
    return () => {
      for (const url of urls.values()) if (url) URL.revokeObjectURL(url);
      cache.current = new Map();
    };
  }, [deckId]);

  const wanted: string[] = [];
  if (slide !== null) {
    const current = slideImageUrl(view, slide);
    if (current) wanted.push(current);
    const at = view.plan.indexOf(slide);
    const next = at >= 0 ? view.plan[at + 1] : undefined;
    const nextUrl = next !== undefined ? slideImageUrl(view, next) : null;
    if (nextUrl) wanted.push(nextUrl);
  }
  const key = wanted.join("|");

  useEffect(() => {
    const images = cache.current;
    for (const url of wanted) {
      if (images.has(url)) continue;
      images.set(url, "");
      loadImage(url)
        .then((blob) => {
          if (cache.current !== images) return;
          images.set(url, URL.createObjectURL(blob));
          setVersion((v) => v + 1);
        })
        .catch(() => images.delete(url));
    }
  }, [deckId, key, loadImage]); // `wanted` is derived from `key`

  const current = slide !== null ? slideImageUrl(view, slide) : null;
  return current ? cache.current.get(current) || null : null;
}

export function SlideStage({ view, loadImage, onControl, website, websiteApi, onWebsiteContent,
  onWebsitePosition, video, openVideo, closeVideo, audioOutputDeviceId, onVideoStatus }: Props) {
  const slide = displayedSlide(view);
  const image = useSlideImages(view, slide, loadImage);
  const summary = slide !== null ? view.slides.find((s) => s.number === slide) : undefined;
  const at = slide !== null ? view.plan.indexOf(slide) : -1;
  const presenting = view.status === "presenting";
  const started = view.plan.length > 0 && view.currentSlide !== null;
  const waitingForImages = view.images === "pending";
  const previewSites = website?.preview?.sites;
  const { status: websiteStatus, scrolledSection } = useWebsiteStage(website?.site ?? null, previewSites,
    `${view.deckId}:${slide}:${website?.cue?.id ?? previewSites?.join(",") ?? ""}`,
    websiteApi, website?.cue, onWebsiteContent, onWebsitePosition);

  return (
    <section className="slide-stage" aria-label="PPT 讲解">
      <header className="slide-header">
        <span className="slide-title" title={view.fileName}>{view.title || view.fileName || "PPT"}</span>
        <span className={`slide-status ${view.status}`}>{PRESENTATION_STATUS_TEXT[view.status]}</span>
        <TalkTimer view={view} />
        {slide !== null && view.slideCount > 0 && (
          <span className="slide-counter">第 {slide} / {view.slideCount} 页</span>
        )}
      </header>

      <div className="slide-frame">
        {view.status === "loading" && (
          <div className="slide-placeholder"><LoaderCircle className="spin" size={28} /> {view.message || "正在打开 PPT…"}</div>
        )}
        {view.status !== "loading" && image && <img className="slide-image" src={image} alt={summary?.title ?? `第 ${slide} 页`} />}
        {view.status !== "loading" && !image && summary && (
          <div className="slide-text">
            <h2>{summary.title}</h2>
            <p>{summary.text}</p>
            {waitingForImages && <span className="slide-note"><LoaderCircle className="spin" size={14} /> 正在生成页面图片…</span>}
          </div>
        )}
        {video && <PresentationClip key={video.id} cue={video} openVideo={openVideo} closeVideo={closeVideo}
          audioOutputDeviceId={audioOutputDeviceId} onStatus={onVideoStatus} />}
      </div>

      <footer className="slide-controls">
        {view.message && view.status !== "loading" && <span className="slide-message">{view.message}</span>}
        {websiteStatus && (
          <span className="slide-website-status" role="status" data-website-status={websiteStatus}
            data-website-section={scrolledSection}>
            {(previewSites ? PREVIEW_STATUS : WEBSITE_STATUS)[websiteStatus]}
          </span>
        )}
        <button type="button" className="icon-btn" disabled={!started || at <= 0} onClick={() => onControl("previous")}
          aria-label="上一页" title="上一页"><ChevronLeft size={18} /></button>
        {presenting ? (
          <button type="button" className="icon-btn" onClick={() => onControl("pause")} aria-label="暂停讲解" title="暂停讲解">
            <Pause size={18} />
          </button>
        ) : (
          <button type="button" className="icon-btn" disabled={!started || view.status === "finished"}
            onClick={() => onControl("resume")} aria-label="继续讲解" title="继续讲解"><Play size={18} /></button>
        )}
        <button type="button" className="icon-btn" disabled={!started || at < 0 || at + 1 >= view.plan.length}
          onClick={() => onControl("next")} aria-label="下一页" title="下一页"><ChevronRight size={18} /></button>
        <button type="button" className="icon-btn" onClick={() => onControl("stop")} aria-label="结束讲解" title="结束讲解">
          <Square size={16} />
        </button>
      </footer>
    </section>
  );
}
