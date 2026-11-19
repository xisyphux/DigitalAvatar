import { useState, type FormEvent } from "react";
import { normalizeBaseUrl, type Settings } from "../lib/settings.js";

interface Props {
  initial: Settings;
  disabled: boolean;
  onStart(settings: Settings): void;
}

export function SettingsPanel({ initial, disabled, onStart }: Props) {
  const [baseUrl, setBaseUrl] = useState(initial.baseUrl);
  const [clientToken, setClientToken] = useState(initial.clientToken);
  const [rememberToken, setRememberToken] = useState(initial.rememberToken);
  const [error, setError] = useState<string | null>(null);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    try {
      const url = normalizeBaseUrl(baseUrl);
      if (!clientToken.trim()) throw new Error("请输入客户端访问令牌");
      setError(null);
      onStart({ baseUrl: url, clientToken: clientToken.trim(), rememberToken });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <form className="panel settings" onSubmit={submit}>
      <h2>连接设置</h2>
      <label>
        Orchestrator 地址
        <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="http://127.0.0.1:8100" />
      </label>
      <label>
        客户端访问令牌
        <input
          type="password"
          value={clientToken}
          onChange={(e) => setClientToken(e.target.value)}
          autoComplete="off"
          placeholder="由服务管理员提供"
        />
      </label>
      <label className="inline">
        <input type="checkbox" checked={rememberToken} onChange={(e) => setRememberToken(e.target.checked)} />
        在本机记住令牌（保存在 localStorage）
      </label>
      {error && <p className="error">{error}</p>}
      <button type="submit" disabled={disabled}>
        开始会话
      </button>
    </form>
  );
}
