import type { PresentationWebsiteCue, PresentationWebsitePositionPayload, PresentationWebsiteSection } from "@da/protocol";
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import type { DesktopPresentationApi, PresentationWebsiteSite } from "../../electron/api.js";

type WebsiteApi = Pick<DesktopPresentationApi, "showWebsite" | "websiteSections" | "scrollWebsite">;
type WebsiteStatus = "loading" | "live" | "fallback";

/** Keeps an Electron view aligned to the current slide's rectangle and detaches it before UI overlays. */
export function useWebsiteStage(
  frame: RefObject<HTMLDivElement | null>,
  site: PresentationWebsiteSite | null,
  pageKey: string,
  api: WebsiteApi | undefined,
  cue: PresentationWebsiteCue | undefined,
  onContent: (id: string, sections: PresentationWebsiteSection[]) => boolean,
  onPosition: (id: string, section: number, status: PresentationWebsitePositionPayload["status"]) => void,
): { status: WebsiteStatus | null; scrolledSection?: number } {
  const showWebsite = api?.showWebsite;
  const [load, setLoad] = useState<{ pageKey: string; status: WebsiteStatus }>();
  const status = load?.pageKey === pageKey ? load.status : "loading";
  const [located, setLocated] = useState<{ id: string; section: number }>();
  const sent = useRef<string | null>(null);
  const id = cue?.id;
  const section = cue?.section;

  useLayoutEffect(() => {
    const node = frame.current;
    if (!site || !showWebsite || !node) return;
    let animation = 0;
    let placed = "";
    let revision = 0;
    let failed = false;
    const setStatus = (next: WebsiteStatus) => setLoad({ pageKey, status: next });
    setStatus("loading");

    const hide = () => {
      revision++;
      if (!placed) return;
      placed = "";
      void showWebsite(null).catch(() => undefined);
    };

    const sync = () => {
      animation = 0;
      if (failed) return;
      const rect = node.getBoundingClientRect();
      const x = Math.max(0, Math.ceil(rect.left));
      const y = Math.max(0, Math.ceil(rect.top));
      const width = Math.floor(Math.min(window.innerWidth, rect.right)) - x;
      const height = Math.floor(Math.min(window.innerHeight, rect.bottom)) - y;
      if (document.hidden || width <= 0 || height <= 0) {
        hide();
        setStatus("loading");
        return;
      }
      const key = `${x},${y},${width},${height}`;
      if (placed === key) return;
      placed = key;
      const request = ++revision;
      const complete = (ok: boolean) => {
        if (request !== revision) return;
        if (!ok) {
          failed = true;
          hide();
        }
        setStatus(ok ? "live" : "fallback");
      };
      void showWebsite(site, { x, y, width, height }).then(complete, () => complete(false));
    };
    const schedule = () => {
      if (!animation) animation = window.requestAnimationFrame(sync);
    };
    const visibility = () => {
      if (document.hidden) {
        hide();
        if (!failed) setStatus("loading");
      } else {
        schedule();
      }
    };

    const observer = new ResizeObserver(schedule);
    observer.observe(node);
    window.addEventListener("resize", schedule);
    window.addEventListener("transitionend", schedule);
    document.addEventListener("visibilitychange", visibility);
    schedule();
    return () => {
      window.cancelAnimationFrame(animation);
      observer.disconnect();
      window.removeEventListener("resize", schedule);
      window.removeEventListener("transitionend", schedule);
      document.removeEventListener("visibilitychange", visibility);
      hide();
    };
  }, [frame, site, pageKey, showWebsite]);

  useEffect(() => {
    if (!site || !id || section != null || status === "loading" || sent.current === id) return;
    let cancelled = false;
    const send = (sections: PresentationWebsiteSection[]) => {
      if (!cancelled && sent.current !== id && onContent(id, sections)) sent.current = id;
    };
    if (status === "live" && api?.websiteSections) void api.websiteSections(site).then(send, () => send([]));
    else send([]);
    return () => { cancelled = true; };
  }, [api, id, onContent, section, site, status]);

  useEffect(() => {
    if (!site || !id || section == null || status === "loading") return;
    let cancelled = false;
    const complete = (ok: boolean) => {
      if (cancelled) return;
      if (ok) setLocated({ id, section });
      onPosition(id, section, ok ? "located" : "unavailable");
    };
    if (status === "live" && api?.scrollWebsite) void api.scrollWebsite(site, section).then(complete, () => complete(false));
    else complete(false);
    return () => { cancelled = true; };
  }, [api, id, onPosition, section, site, status]);

  return {
    status: site ? (showWebsite ? status : "fallback") : null,
    scrolledSection: site && status === "live" && located?.id === id && located?.section === section
      ? located?.section : undefined,
  };
}
