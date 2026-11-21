import { describe, expect, it } from "vitest";
import { fitAlbumPhoto, portraitSceneMask } from "../src/lib/portraitLayout.js";

describe("album photo layout", () => {
  it("enlarges small photos until either the width or the height fills the stage", () => {
    const stage = { width: 1000, height: 650 };
    expect(fitAlbumPhoto(stage, { width: 100, height: 200 })).toEqual({
      x: 337.5, y: 0, width: 325, height: 650,
    });
    expect(fitAlbumPhoto(stage, { width: 240, height: 120 })).toEqual({
      x: 0, y: 75, width: 1000, height: 500,
    });
  });

  it("fits the whole landscape or portrait into a smaller stage", () => {
    const stage = { width: 700, height: 500 };
    expect(fitAlbumPhoto(stage, { width: 1400, height: 600 })).toEqual({
      x: 0, y: 100, width: 700, height: 300,
    });
    expect(fitAlbumPhoto(stage, { width: 600, height: 1500 })).toEqual({
      x: 250, y: 0, width: 200, height: 500,
    });
  });

  it("blends around the confirmed head and neck in whole-photo coordinates", () => {
    expect(portraitSceneMask({ x: 0.25, y: 0.25, width: 0.5, height: 0.5 }))
      .toBe("radial-gradient(ellipse 47.000% 48.000% at 50.000% 53.500%, #000 64%, transparent 100%)");
  });
});
