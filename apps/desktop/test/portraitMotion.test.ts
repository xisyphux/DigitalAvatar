import { describe, expect, it } from "vitest";
import { paintingPose, PortraitMotionPlanner, portraitGesture } from "../src/lib/portraitMotion.js";

describe("painting motion cues", () => {
  it.each([
    ["好的，我来解释。", "nod"],
    ["不是的，这是另一张画。", "shake"],
    ["你是指她的披纱吗？", "tilt"],
    ["Could you clarify what you mean?", "tilt"],
    ["No problem.", "nod"],
    ["No painted figure appears here.", null],
    ["这幅画创作于十六世纪。", null],
    ["当然可以从两方面理解。", null],
  ])("uses the meaning of %s", (text, gesture) => {
    expect(portraitGesture(text, true)).toBe(gesture);
  });

  it("waits for a complete opening and plans only one motion per reply", () => {
    const planner = new PortraitMotionPlanner();
    expect(planner.update("one", "好", false, false, 100)).toBeNull();
    expect(planner.update("one", "的", false, false, 110)).toBeUndefined();
    expect(planner.update("one", "，我们开始", false, false, 120)).toEqual({
      id: 1, gesture: "nod", createdAtMs: 120,
    });
    expect(planner.update("one", "。", false, true, 130)).toBeUndefined();
    expect(planner.update("two", "这是油画。", false, true, 150)).toBeNull();
    expect(planner.update("one", "好的。", true, true, 160)).toBeUndefined();
  });

  it("discards later chunks of an interrupted reply and returns to neutral after each gesture", () => {
    const planner = new PortraitMotionPlanner();
    planner.update("interrupted", "我", false, false, 0);
    planner.cancel();
    expect(planner.update("interrupted", "不确定", false, true, 100)).toBeUndefined();
    expect(planner.update("next", "谢谢。", true, true, 200)).toMatchObject({ gesture: "nod" });
    for (const gesture of ["nod", "tilt", "shake"] as const) {
      expect(paintingPose(gesture, 0)?.map(Math.abs)).toEqual([0, 0, 0]);
      expect(paintingPose(gesture, 300)?.some(Boolean)).toBe(true);
      expect(paintingPose(gesture, 1100)).toBeNull();
    }
  });
});
