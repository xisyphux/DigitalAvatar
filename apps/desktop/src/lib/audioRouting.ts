export interface WebexAudioDevices {
  inputDeviceId: string;
  outputDeviceId: string;
}

/** Default/communications entries can silently change devices while a call is running. */
export function explicitAudioDevices(devices: readonly MediaDeviceInfo[], kind: MediaDeviceKind): MediaDeviceInfo[] {
  return devices.filter((device) => device.kind === kind && device.label.trim() &&
    device.deviceId && device.deviceId !== "default" && device.deviceId !== "communications");
}

export function validateWebexAudioDevices(devices: readonly MediaDeviceInfo[], { inputDeviceId, outputDeviceId }: WebexAudioDevices): void {
  const input = explicitAudioDevices(devices, "audioinput").find((device) => device.deviceId === inputDeviceId);
  const output = explicitAudioDevices(devices, "audiooutput").find((device) => device.deviceId === outputDeviceId);
  if (!input || !output) throw new Error("请选择可用的 Webex 提问输入和数字人回答输出。");
  if (input.deviceId === output.deviceId || (input.groupId && input.groupId === output.groupId) ||
      input.label.trim().toLowerCase() === output.label.trim().toLowerCase()) {
    throw new Error("Webex 提问输入和数字人回答输出必须使用不同的音频设备。");
  }
}

/** Use the already-selected sink. A failed route must leave the element stopped. */
export async function selectAudioOutput(media: HTMLMediaElement, deviceId: string): Promise<void> {
  if (typeof media.setSinkId !== "function") throw new Error("当前客户端不支持选择音频输出设备。");
  try {
    await media.setSinkId(deviceId);
  } catch {
    throw new Error("无法连接数字人回答输出。请检查所选音频设备后重新开始会话。");
  }
}
