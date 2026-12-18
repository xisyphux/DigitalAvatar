import type { PresentationAction } from "@da/protocol";
import { ChevronLeft, ChevronRight, LoaderCircle, Pause, Play, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  displayedSlide,
  PRESENTATION_STATUS_TEXT,
  slideImageUrl,
  type PresentationView,
} from "../lib/presentation.js";

interface Props {
  view: PresentationView;
  loadImage(url: string): Promise<Blob>;
  onControl(action: PresentationAction, slide?: number): void;
}

/** Object URLs for slide images, fetched with the session token; the next planned slide is prefetched. */
function useSlideImages(view: PresentationView, slide: number | null, loadImage: Props["loadImage"]) {
  const cache = useRef(new Map<string, string>());
  const [, setVersion] = useState(0);
  const deckId = view.deckId;

  useEffect(() => {
    const urls = cache.current;
    return () => {
      for (const url of urls.values()) URL.revokeObjectURL(url);
      urls.clear();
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
    let cancelled = false;
    for (const url of wanted) {
      if (cache.current.has(url)) continue;
      cache.current.set(url, "");
      loadImage(url)
        .then((blob) => {
          if (cancelled) return;
          cache.current.set(url, URL.createObjectURL(blob));
          setVersion((v) => v + 1);
        })
        .catch(() => cache.current.delete(url));
    }
    return () => {
      cancelled = true;
    };
  }, [key, loadImage]); // `wanted` is derived from `key`

  const current = slide !== null ? slideImageUrl(view, slide) : null;
  return current ? cache.current.get(current) || null : null;
}

export function SlideStage({ view, loadImage, onControl }: Props) {
  const slide = displayedSlide(view);
  const image = useSlideImages(view, slide, loadImage);
  const summary = slide !== null ? view.slides.find((s) => s.number === slide) : undefined;
  const at = slide !== null ? view.plan.indexOf(slide) : -1;
  const presenting = view.status === "presenting";
  const started = view.plan.length > 0 && view.currentSlide !== null;
  const waitingForImages = view.images === "pending";

  return (
    <section className="slide-stage" aria-label="PPT 讲解">
      <header className="slide-header">
        <span className="slide-title" title={view.fileName}>{view.title || view.fileName || "PPT"}</span>
        <span className={`slide-status ${view.status}`}>{PRESENTATION_STATUS_TEXT[view.status]}</span>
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
      </div>

      <footer className="slide-controls">
        {view.message && view.status !== "loading" && <span className="slide-message">{view.message}</span>}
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
