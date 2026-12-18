import { useEffect, useId, useRef, type ReactNode } from "react";

interface Props {
  title?: string;
  description?: string;
  allowLabel?: string;
  denyLabel?: string;
  /** The allow action deletes something: shown in red. */
  destructive?: boolean;
  children?: ReactNode;
  onAllow(): void;
  onDeny(): void;
}

/** Consent prompt for uploading camera frames or a selected album portrait; also used to confirm deletions. */
export function ConsentAlert({
  title = "允许上传摄像头画面？",
  description = "视觉模式下，当你的问题需要“看”时，服务器会请求一帧压缩后的摄像头画面，发送给云端视觉模型。画面不会持续上传，也不会被本应用保存。授权仅在本次运行内有效。",
  allowLabel = "允许",
  denyLabel = "不允许",
  destructive = false,
  children,
  onAllow,
  onDeny,
}: Props) {
  const deny = useRef<HTMLButtonElement>(null);
  const allow = useRef<HTMLButtonElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const descriptionId = useId();
  useEffect(() => {
    const previous = document.activeElement;
    deny.current?.focus();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);
  return (
    <div className="alert-layer">
      <div
        className="alert"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descriptionId}
        onKeyDown={(event) => {
          if (event.key !== "Tab") return;
          const first = content.current?.querySelector<HTMLInputElement>('input[type="radio"]:checked') ?? deny.current;
          const last = allow.current;
          const boundary = event.shiftKey ? first : last;
          if (document.activeElement !== boundary) return;
          event.preventDefault();
          (event.shiftKey ? last : first)?.focus();
        }}
      >
        <div className="alert-content" ref={content}>
          <h2 id={titleId}>{title}</h2>
          <p id={descriptionId}>{description}</p>
          {children}
        </div>
        <div className="alert-actions">
          <button ref={deny} type="button" onClick={onDeny}>
            {denyLabel}
          </button>
          <button ref={allow} type="button" className={destructive ? "primary danger" : "primary"} onClick={onAllow}>
            {allowLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
