import { describe, expect, it } from "vitest";
import { fitAlbumPhoto, portraitFaceMask } from "../src/lib/portraitLayout.js";

describe("album photo layout", () => {
  it("keeps a small photo at its native pixel size on a Retina display", () => {
    expect(fitAlbumPhoto({ width: 1280, height: 820 }, { width: 500, height: 740 }, 2)).toEqual({
      x: 515, y: 225, width: 250, height: 370,
    });
  });

  it("fits the whole landscape or portrait into a smaller stage", () => {
    const stage = { width: 700, height: 500 };
    expect(fitAlbumPhoto(stage, { width: 1400, height: 600 }, 1)).toEqual({
      x: 0, y: 100, width: 700, height: 300,
    });
    expect(fitAlbumPhoto(stage, { width: 600, height: 1500 }, 1)).toEqual({
      x: 250, y: 0, width: 200, height: 500,
    });
  });

  it("feathers only the detected face in the model crop", () => {
    expect(portraitFaceMask({ x: 0.25, y: 0.2, width: 0.5, height: 0.4 }))
      .toBe("radial-gradient(ellipse 25% 20% at 50% 40%, #000 70%, transparent 100%)");
  });
});
