import type { DesktopApi } from "../../electron/api.js";
import { modeSpec, type ModeId } from "../lib/modes.js";
import type { Preferences } from "../lib/preferences.js";
import type { SessionState } from "../lib/sessionController.js";
import type { Settings, TokenStore } from "../lib/settings.js";
import { diagnosticsRows } from "../lib/status.js";
import { Group, Row, Sheet, Toggle } from "./Sheet.js";
import { WebexAudioSettings } from "./WebexAudioSettings.js";

interface Props {
  state: SessionState;
  settings: Settings;
  onSettings(patch: Partial<Settings>): void;
  formError: string | null;
  tokenKind: TokenStore["kind"];
  tokenNote: string | null;
  preferences: Preferences;
  onPreferences(patch: Partial<Preferences>): void;
  mode: ModeId;
  onMicrophone(enabled: boolean): void;
  appVersion: string;
  desktop: DesktopApi | null;
  conversationCount: number;
  /** Asks for confirmation, then deletes every saved conversation. */
  onDeleteAllConversations(): void;
  onClose(): void;
}

export function SettingsSheet({
  state,
  settings,
  onSettings,
  formError,
  tokenKind,
  tokenNote,
  preferences,
  onPreferences,
  mode,
  onMicrophone,
  appVersion,
  desktop,
  conversationCount,
  onDeleteAllConversations,
  onClose,
}: Props) {
  const locked = state.phase === "starting" || state.phase === "running" || state.phase === "ending";
  const storage =
    tokenKind === "keychain" ? "令牌由系统钥匙串加密保存（macOS 钥匙串 / Windows DPAPI）。" : "浏览器开发模式：令牌以明文保存在 localStorage，仅用于开发。";
  const serverUpload = state.serverConsent?.camera_upload;
  return (
    <Sheet title="设置" onClose={onClose} className="settings-sheet">
      <Group
        title="服务器"
        footer={
          <>
            {locked ? "会话进行中不可修改连接设置。" : storage}
            {tokenNote && <span className="warn-text"> {tokenNote}</span>}
          </>
        }
      >
        <Row label="地址" htmlFor="da-base-url">
          <input
            id="da-base-url"
            className="row-input"
            value={settings.baseUrl}
            onChange={(e) => onSettings({ baseUrl: e.target.value })}
            placeholder="http://127.0.0.1:8100"
            spellCheck={false}
            autoComplete="off"
            disabled={locked}
          />
        </Row>
        <Row label="访问令牌" htmlFor="da-token">
          <input
            id="da-token"
            className="row-input"
            type="password"
            value={settings.clientToken}
            onChange={(e) => onSettings({ clientToken: e.target.value })}
            placeholder="由服务管理员提供"
            autoComplete="off"
            disabled={locked}
          />
        </Row>
        <Toggle
          label="记住令牌"
          checked={settings.rememberToken}
          disabled={locked}
          onChange={(rememberToken) => onSettings({ rememberToken })}
        />
      </Group>
      {formError && <p className="form-error">{formError}</p>}

      {desktop && <WebexAudioSettings desktop={desktop} value={settings.webexAudio} disabled={locked}
        onChange={(webexAudio) => onSettings({ webexAudio })} />}

      <Group
        title="隐私"
        footer="摄像头预览与手势识别只在本机运行。只有“视觉”模式会在服务器请求时截取单帧画面上传，且每次启动都需重新授权。"
      >
        <Toggle label="麦克风" checked={state.consent.microphone} onChange={onMicrophone} />
        <Row label="当前模式">
          <span className="row-value">{modeSpec(mode).label}</span>
        </Row>
        <Row label="画面上传">
          <span className="row-value">
            {state.consent.camera_upload ? "允许" : "关闭"}
            {serverUpload !== undefined && state.phase === "running"
              ? serverUpload === state.consent.camera_upload
                ? " · 已生效"
                : " · 同步中…"
              : ""}
          </span>
        </Row>
      </Group>

      <Group title="显示">
        <Toggle label="实时字幕" checked={preferences.captions} onChange={(captions) => onPreferences({ captions })} />
        <Toggle label="性能信息" checked={preferences.hud} onChange={(hud) => onPreferences({ hud })} />
        <Toggle label="镜像本地预览" checked={preferences.mirror} onChange={(mirror) => onPreferences({ mirror })} />
      </Group>

      <Group
        title="对话"
        footer="对话只保存在本机。选中一个已保存的对话再开始通话时，它最近的内容（约 16000 字以内）会随新会话发送给服务器，作为大模型的上下文。"
      >
        <Row label="已保存的对话">
          <span className="row-value">{conversationCount} 个</span>
        </Row>
        <div className="row">
          <button
            type="button"
            className="link-button danger"
            disabled={conversationCount === 0 || locked}
            title={locked ? "通话中不能删除对话" : undefined}
            onClick={onDeleteAllConversations}
          >
            删除全部对话…
          </button>
        </div>
      </Group>

      <Group title="诊断">
        <Row label="会话">
          <span className="row-value mono">{state.sessionId ?? "—"}</span>
        </Row>
        {diagnosticsRows(state).map((row) => (
          <Row key={row.label} label={row.label}>
            <span className="row-value">{row.value}</span>
          </Row>
        ))}
      </Group>

      <Group title="关于">
        <Row label="版本">
          <span className="row-value">DigitalAvatar {appVersion}</span>
        </Row>
        <Row label="运行环境">
          <span className="row-value">
            {desktop ? `Electron ${desktop.versions.electron} · Chromium ${desktop.versions.chrome}` : "浏览器（开发模式）"}
          </span>
        </Row>
      </Group>
    </Sheet>
  );
}
