import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const closed: string[] = [];
const failGpu = new Set<string>();
let analyseError: Error | null = null;

function fakeTask(name: string) {
  return {
    createFromOptions: vi.fn(async (_fileset: unknown, options: { baseOptions: { delegate: string } }) => {
      if (options.baseOptions.delegate === "GPU" && failGpu.has(name)) throw new Error(`${name}: kGpuService unavailable`);
      const analyse = () => {
        if (analyseError) throw analyseError;
        return { landmarks: [], handedness: [], gestures: [], faceLandmarks: [], facialTransformationMatrixes: [] };
      };
      return {
        name,
        delegate: options.baseOptions.delegate,
        close: () => closed.push(`${name}:${options.baseOptions.delegate}`),
        recognizeForVideo: analyse,
        detectForVideo: analyse,
      };
    }),
  };
}

vi.mock("@mediapipe/tasks-vision", () => ({
  FilesetResolver: { forVisionTasks: vi.fn(async () => ({})) },
  GestureRecognizer: fakeTask("gesture"),
  FaceLandmarker: fakeTask("face"),
  PoseLandmarker: fakeTask("pose"),
}));

const { MediaPipePerception } = await import("../src/mediapipe.js");

describe("MediaPipePerception.create", () => {
  beforeEach(() => {
    closed.length = 0;
    failGpu.clear();
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
  });

  it("uses the GPU delegate when it starts", async () => {
    const perception = await MediaPipePerception.create();
    expect(perception.delegate).toBe("GPU");
    expect(closed).toEqual([]);
  });

  it("falls back to CPU and releases the graphs that did start on GPU", async () => {
    failGpu.add("face");
    const perception = await MediaPipePerception.create();
    expect(perception.delegate).toBe("CPU");
    expect(closed.sort()).toEqual(["gesture:GPU", "pose:GPU"]);
  });

  it("does not retry when CPU was requested", async () => {
    failGpu.add("face");
    const { FaceLandmarker } = await import("@mediapipe/tasks-vision");
    vi.mocked(FaceLandmarker.createFromOptions).mockRejectedValueOnce(new Error("model 404"));
    await expect(MediaPipePerception.create({ delegate: "CPU" })).rejects.toThrow("model 404");
    expect(closed.sort()).toEqual(["gesture:CPU", "pose:CPU"]);
  });
});

describe("MediaPipePerception.start", () => {
  afterEach(() => {
    analyseError = null;
    vi.useRealTimers();
  });

  it("stops and reports instead of dying silently when MediaPipe throws", async () => {
    vi.useFakeTimers();
    const perception = await MediaPipePerception.create({ fps: 10 });
    const video = { readyState: 4, videoWidth: 640, currentTime: 0 } as unknown as HTMLVideoElement;
    const frames: unknown[] = [];
    const errors: unknown[] = [];
    perception.start(video, (frame) => frames.push(frame), (error) => errors.push(error));

    await vi.advanceTimersByTimeAsync(0);
    expect(frames).toHaveLength(1);
    expect(perception.running).toBe(true);

    analyseError = new Error("WebGL context lost");
    (video as { currentTime: number }).currentTime = 1;
    await vi.advanceTimersByTimeAsync(500);
    expect(errors).toEqual([analyseError]);
    expect(perception.running).toBe(false);
  });
});
