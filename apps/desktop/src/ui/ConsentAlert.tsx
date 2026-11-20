import { useEffect, useRef } from "react";

interface Props {
  onAllow(): void;
  onDeny(): void;
}

/** iOS-style alert asking for frame-upload consent before entering vision mode. */
export function ConsentAlert({ onAllow, onDeny }: Props) {
  const deny = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    deny.current?.focus();
  }, []);
  return (
    <div className="alert-layer">
      <div
        className="alert"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="consent-title"
        aria-describedby="consent-body"
      >
        <div className="alert-content">
          <h2 id="consent-title">允许上传摄像头画面？</h2>
          <p id="consent-body">
            视觉模式下，当你的问题需要“看”时，服务器会请求一帧压缩后的摄像头画面，发送给云端视觉模型。画面不会持续上传，也不会被本应用保存。授权仅在本次运行内有效。
          </p>
        </div>
        <div className="alert-actions">
          <button ref={deny} type="button" onClick={onDeny}>
            不允许
          </button>
          <button type="button" className="primary" onClick={onAllow}>
            允许
          </button>
        </div>
      </div>
    </div>
  );
}
