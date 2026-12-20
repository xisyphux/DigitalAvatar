import { describe, expect, it, vi } from "vitest";
import { explicitAudioDevices, selectAudioOutput, validateWebexAudioDevices } from "../src/lib/audioRouting.js";
import { loadSettings, saveWebexAudio } from "../src/lib/settings.js";

const audioDevice = (kind: MediaDeviceKind, deviceId: string, label: string, groupId = ""): MediaDeviceInfo => ({
  kind, deviceId, label, groupId, toJSON: () => ({ kind, deviceId, label, groupId }),
});

describe("Webex audio devices", () => {
  const route = { inputDeviceId: "answer-in", outputDeviceId: "answer-out" };
  const input = audioDevice("audioinput", route.inputDeviceId, "BlackHole 2ch", "receive");
  const output = audioDevice("audiooutput", route.outputDeviceId, "BlackHole 16ch", "send");

  it("requires explicitly identified, distinct receive and send devices", () => {
    expect(() => validateWebexAudioDevices([input, output], route)).not.toThrow();
    expect(() => validateWebexAudioDevices([input], route)).toThrow("请选择可用的");
    expect(() => validateWebexAudioDevices([input, { ...output, groupId: input.groupId }], route)).toThrow("不同的音频设备");
    expect(() => validateWebexAudioDevices([{ ...input, groupId: "" }, { ...output, label: "blackhole 2CH " }], route))
      .toThrow("不同的音频设备");
  });

  it("excludes moving default endpoints and devices hidden by permission", () => {
    expect(explicitAudioDevices([
      { ...output, deviceId: "default" },
      { ...output, deviceId: "communications" },
      { ...output, label: "" },
      input, output,
    ], "audiooutput")).toEqual([output]);
  });

  it("persists both IDs locally and keeps damaged settings in need of repair", () => {
    const items = new Map<string, string>();
    const store = {
      getItem: (key: string) => items.get(key) ?? null,
      setItem: (key: string, value: string) => { items.set(key, value); },
      removeItem: (key: string) => { items.delete(key); },
    };
    expect(loadSettings(store).webexAudio).toBeUndefined();
    saveWebexAudio(store, route);
    expect(loadSettings(store).webexAudio).toEqual(route);
    store.setItem("da.desktop.webexAudio", "{");
    expect(loadSettings(store).webexAudio).toEqual({ inputDeviceId: "", outputDeviceId: "" });
    saveWebexAudio(store);
    expect(loadSettings(store).webexAudio).toBeUndefined();
  });

  it("awaits the exact output and reports denied selection without selecting the default", async () => {
    const setSinkId = vi.fn<() => Promise<void>>().mockRejectedValueOnce(new Error("denied")).mockResolvedValueOnce();
    const media = { setSinkId } as unknown as HTMLMediaElement;
    await expect(selectAudioOutput(media, route.outputDeviceId)).rejects.toThrow("无法连接数字人回答输出");
    await expect(selectAudioOutput(media, route.outputDeviceId)).resolves.toBeUndefined();
    expect(setSinkId.mock.calls).toEqual([[route.outputDeviceId], [route.outputDeviceId]]);
  });
});
