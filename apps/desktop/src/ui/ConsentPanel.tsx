import type { SessionState } from "../lib/sessionController.js";

interface Props {
  state: SessionState;
  onChange(patch: Partial<SessionState["consent"]>): void;
}

export function ConsentPanel({ state, onChange }: Props) {
  const server = state.serverConsent;
  const pending =
    state.phase === "running" &&
    server !== null &&
    (server.camera_upload !== state.consent.camera_upload || server.microphone !== state.consent.microphone);
  return (
    <section className="panel consent">
      <h2>隐私授权</h2>
      <label className="inline">
        <input
          type="checkbox"
          checked={state.consent.camera_upload}
          onChange={(e) => onChange({ camera_upload: e.target.checked })}
        />
        允许在需要时上传摄像头画面给视觉模型（仅在服务器请求时截取单帧）
      </label>
      <label className="inline">
        <input
          type="checkbox"
          checked={state.consent.microphone}
          onChange={(e) => onChange({ microphone: e.target.checked })}
        />
        使用麦克风与数字人语音对话
      </label>
      <p className="hint">
        摄像头预览与手势识别只在本机运行。
        {server && (
          <>
            服务器当前状态：画面上传 {server.camera_upload ? "开" : "关"}，麦克风 {server.microphone ? "开" : "关"}
            {pending ? "（同步中…）" : ""}
          </>
        )}
      </p>
      <p className="hint">
        已上传画面 {state.framesSent} 帧，跳过 {state.framesSkipped} 次请求。
      </p>
    </section>
  );
}
