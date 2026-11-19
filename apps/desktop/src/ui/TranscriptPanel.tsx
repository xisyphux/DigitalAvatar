import { useEffect, useRef, useState, type FormEvent } from "react";
import type { TranscriptEntry } from "../lib/transcript.js";

const SPEAKER_LABEL: Record<TranscriptEntry["speaker"], string> = {
  user: "我",
  assistant: "数字人",
  system: "系统",
};

interface Props {
  entries: TranscriptEntry[];
  canSend: boolean;
  onSend(text: string): boolean;
}

export function TranscriptPanel({ entries, canSend, onSend }: Props) {
  const [text, setText] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => endRef.current?.scrollIntoView({ block: "end" }), [entries]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (onSend(text)) setText("");
  };

  return (
    <section className="panel transcript">
      <h2>对话记录</h2>
      <div className="entries">
        {entries.map((entry) => (
          <div key={entry.id} className={`entry ${entry.speaker}${entry.pending ? " pending" : ""}`}>
            {entry.speaker !== "system" && <span className="speaker">{SPEAKER_LABEL[entry.speaker]}</span>}
            <span className="text">{entry.text}</span>
          </div>
        ))}
        <div ref={endRef} />
      </div>
      <form className="composer" onSubmit={submit}>
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={canSend ? "输入文字发送给数字人（测试用）" : "数字人未连接"}
          disabled={!canSend}
        />
        <button type="submit" disabled={!canSend || !text.trim()}>
          发送
        </button>
      </form>
    </section>
  );
}
