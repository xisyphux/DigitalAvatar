import type { PresentationWebsitePreviewSite } from "./api.js";

interface PresentationPreview {
  url: string;
  assets: readonly string[];
}

const AKOOL_CASE_ASSETS = [
  "https://cdn.prod.website-files.com/68871ce93a61df0ef3020a49",
  "https://cdn.prod.website-files.com/68871ce93a61df0ef3020a7e/",
  "https://cdn.prod.website-files.com/plugins/",
  "https://cdn.jsdelivr.net/gh/sygnaltech/webflow-util@",
  "https://media.licdn.com/dms/image/",
  "https://dms.licdn.com/playlist/vid/",
];

const PREVIEWS: Record<PresentationWebsitePreviewSite, PresentationPreview> = {
  "qualcomm-ces": {
    url: "https://akool.com/resources/bringing-the-next-generation-of-ai-interaction-to-life-at-qualcomms-ces-2026-booth",
    assets: AKOOL_CASE_ASSETS,
  },
  sunfeast: {
    url: "https://akool.com/resources/sunfeast-launches-limited-edition-choco-cookies-with-akools-streaming-avatars",
    assets: AKOOL_CASE_ASSETS,
  },
  "livex-ai": {
    url: "https://akool.com/resources/akool-and-livex-ai-transform-customer-engagement",
    assets: AKOOL_CASE_ASSETS,
  },
  "coca-cola": {
    url: "https://akool.com/resources/coca-cola",
    assets: AKOOL_CASE_ASSETS,
  },
  heybondio: {
    url: "https://heybondio.com/",
    assets: [
      "https://heybondio.com/assets/",
      "https://heybondio.com/early-access/assets/",
      "https://heybondio.com/founder-edition/assets/",
      "https://heybondio.com/preview/landing/assets/",
      "https://ik.imagekit.io/mcbghnkiqd/",
    ],
  },
  "hand-talk": {
    url: "https://www.handtalk.me/en/app/",
    assets: [
      "https://www.handtalk.me/en/wp-content/",
      "https://www.handtalk.me/en/wp-includes/",
    ],
  },
  "w3c-sign-languages": {
    url: "https://www.w3.org/WAI/media/av/sign-languages/",
    assets: [
      "https://www.w3.org/WAI/assets/",
      "https://www.w3.org/WAI/media/",
    ],
  },
};

export function presentationPreviewUrl(site: PresentationWebsitePreviewSite): string {
  return PREVIEWS[site].url;
}

export function isPresentationPreviewAsset(site: PresentationWebsitePreviewSite, url: URL, type: string): boolean {
  if (type === "Stylesheet" && url.origin === "https://fonts.googleapis.com") return true;
  if (type === "Font" && url.origin === "https://fonts.gstatic.com") return true;
  return PREVIEWS[site].assets.some((prefix) => url.href.startsWith(prefix));
}
