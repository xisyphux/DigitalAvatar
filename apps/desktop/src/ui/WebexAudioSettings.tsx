import { useCallback, useEffect, useState } from "react";
import type { DesktopApi } from "../../electron/api.js";
import { explicitAudioDevices, validateWebexAudioDevices, type WebexAudioDevices } from "../lib/audioRouting.js";
import { Group, Row, Toggle } from "./Sheet.js";

interface Props {
  desktop: DesktopApi;
  value?: WebexAudioDevices;
  disabled: boolean;
  onChange(value?: WebexAudioDevices): void;
}

export function WebexAudioSettings({ desktop, value, disabled, onChange }: Props) {
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const enabled = value !== undefined;
  const refresh = useCallback(async () => {
    try {
      const list = await navigator.mediaDevices.enumerateDevices();
      setDevices(list);
      setLoadError(null);
    } catch {
      setDevices([]);
      setLoadError("无法读取可用的音频设备。");
    }
  }, []);

  useEffect(() => {
    if (!enabled || !navigator.mediaDevices) return;
    const media = navigator.mediaDevices;
    const changed = () => void refresh();
    changed();
    media.addEventListener("devicechange", changed);
    return () => media.removeEventListener("devicechange", changed);
  }, [enabled, refresh]);

  const authorize = async () => {
    setLoading(true);
    try {
      if (!(await desktop.authorizeAudioDevices())) {
        setLoadError("请在 macOS 隐私与安全性设置中允许 DigitalAvatar 访问麦克风。");
        return;
      }
      await refresh();
    } catch {
      setLoadError("无法取得音频设备权限。");
    } finally {
      setLoading(false);
    }
  };

  const inputs = explicitAudioDevices(devices, "audioinput");
  const outputs = explicitAudioDevices(devices, "audiooutput");
  let routeError: string | null = null;
  if (value?.inputDeviceId && value.outputDeviceId) {
    try {
      validateWebexAudioDevices(devices, value);
    } catch (error) {
      routeError = (error as Error).message;
    }
  }

  return (
    <Group title="Webex 会议音频" footer={
      <>
        为会议提问和数字人回答选择两个不同的 BlackHole 设备。会话开始后锁定音频路由。
        自动续讲需要更新编排器和数字人后端。
        {(loadError || routeError) && <span className="warn-text" role="status"> {loadError || routeError}</span>}
      </>
    }>
      <Toggle label="启用 Webex 会议音频" checked={enabled} disabled={disabled}
        onChange={(on) => onChange(on ? { inputDeviceId: "", outputDeviceId: "" } : undefined)} />
      {value && (
        <>
          <Row label="Webex 提问输入" htmlFor="webex-audio-input">
            <select id="webex-audio-input" className="row-input" disabled={disabled}
              value={value.inputDeviceId} onChange={(event) => onChange({ ...value, inputDeviceId: event.target.value })}>
              <option value="">选择设备</option>
              {value.inputDeviceId && !inputs.some((device) => device.deviceId === value.inputDeviceId) &&
                <option value={value.inputDeviceId} disabled>已选设备不可用</option>}
              {inputs.map((device) => <option key={device.deviceId} value={device.deviceId}>{device.label}</option>)}
            </select>
          </Row>
          <Row label="数字人回答输出" htmlFor="webex-audio-output">
            <select id="webex-audio-output" className="row-input" disabled={disabled}
              value={value.outputDeviceId} onChange={(event) => onChange({ ...value, outputDeviceId: event.target.value })}>
              <option value="">选择设备</option>
              {value.outputDeviceId && !outputs.some((device) => device.deviceId === value.outputDeviceId) &&
                <option value={value.outputDeviceId} disabled>已选设备不可用</option>}
              {outputs.map((device) => <option key={device.deviceId} value={device.deviceId}>{device.label}</option>)}
            </select>
          </Row>
          <div className="row">
            <button type="button" className="link-button" disabled={disabled || loading} onClick={() => void authorize()}>
              {loading ? "正在读取设备…" : "授权并刷新音频设备"}
            </button>
          </div>
        </>
      )}
    </Group>
  );
}
