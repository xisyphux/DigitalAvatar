import type { PresentationWebsiteCue, PresentationWebsitePositionPayload, PresentationWebsiteSection } from "@da/protocol";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { DesktopPresentationApi, PresentationWebsitePreviewSite, PresentationWebsiteSite } from "../../electron/api.js";

type WebsiteApi = Pick<DesktopPresentationApi, "showWebsite" | "websiteSections" | "scrollWebsite">;
type WebsiteStatus = "loading" | "live" | "fallback";
const SLIDE_BEFORE_PREVIEW_MS = 3000;
const WEBSITE_PREVIEW_MS = 4000;

/** Shows each official source briefly while the current slide's narration continues. */
export function startWebsitePreviews(
  sites: readonly PresentationWebsitePreviewSite[],
  show: WebsiteApi["showWebsite"],
  onStatus: (status: WebsiteStatus | null) => void,
): () => void {
  let cancelled = false;
  let requested = false;
  const close = () => {
    if (!requested) return;
    requested = false;
    void show(null).catch(() => {});
  };
  function advance(index: number): void {
    const site = sites[index];
    if (!site) {
      close();
      onStatus(null);
      return;
    }
    requested = true;
    onStatus("loading");
    const complete = (ok: boolean) => {
      if (cancelled) return;
      onStatus(ok ? "live" : "fallback");
      timer = setTimeout(() => advance(index + 1), ok ? WEBSITE_PREVIEW_MS : 0);
    };
    void show(site).then(complete, () => complete(false));
  }
  let timer = setTimeout(() => advance(0), SLIDE_BEFORE_PREVIEW_MS);
  return () => {
    cancelled = true;
    clearTimeout(timer);
    close();
  };
}

/** Keeps the Chrome demo open for the current website cue, even while the PPT window is in the background. */
export function useWebsiteStage(
  site: PresentationWebsiteSite | null,
  previewSites: readonly PresentationWebsitePreviewSite[] | undefined,
  pageKey: string,
  api: WebsiteApi | undefined,
  cue: PresentationWebsiteCue | undefined,
  onContent: (id: string, sections: PresentationWebsiteSection[]) => boolean,
  onPosition: (id: string, section: number, status: PresentationWebsitePositionPayload["status"]) => void,
): { status: WebsiteStatus | null; scrolledSection?: number } {
  const showWebsite = api?.showWebsite;
  const [load, setLoad] = useState<{ pageKey: string; status: WebsiteStatus | null }>();
  let status: WebsiteStatus | null = previewSites ? null : "loading";
  if (!showWebsite) status = "fallback";
  else if (load?.pageKey === pageKey) status = load.status;
  const [located, setLocated] = useState<{ id: string; section: number }>();
  const sent = useRef<string | null>(null);
  const id = cue?.id;
  const section = cue?.section;

  useLayoutEffect(() => {
    if (!showWebsite) return;
    if (previewSites?.length) {
      setLoad({ pageKey, status: null });
      return startWebsitePreviews(previewSites, showWebsite, (status) => setLoad({ pageKey, status }));
    }
    if (!site) return;
    let cancelled = false;
    setLoad({ pageKey, status: "loading" });
    const complete = (ok: boolean) => {
      if (!cancelled) setLoad({ pageKey, status: ok ? "live" : "fallback" });
    };
    void showWebsite(site).then(complete, () => complete(false));
    return () => {
      cancelled = true;
      void showWebsite(null).catch(() => undefined);
    };
  }, [site, previewSites, pageKey, showWebsite]);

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
    status: site || previewSites?.length ? status : null,
    scrolledSection: site && status === "live" && located?.id === id && located?.section === section
      ? located?.section : undefined,
  };
}
