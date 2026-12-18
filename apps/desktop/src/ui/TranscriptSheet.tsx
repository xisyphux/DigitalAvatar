import { ArrowUp } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { TranscriptEntry } from "../lib/transcript.js";
import { Sheet } from "./Sheet.js";

interface Props {
  /** Title of the saved conversation, or `对话记录` for a new one. */
  title: string;
  entries: TranscriptEntry[];
  canSend: boolean;
  onSend(text: string): boolean;
  onClose(): void;
}

export function TranscriptSheet({ title, entries, canSend, onSend, onClose }: Props) {
  const [text, setText] = useState("");
  const endRef = useRef<HTMLDivElement>(null);
  // Block body on purpose: recent Chromium returns a Promise from scrollIntoView, and React would
  // call an effect's non-undefined return value as its cleanup.
  useEffect(() => {
    void endRef.current?.scrollIntoView({ block: "end" });
  }, [entries]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (onSend(text)) setText("");
  };

  return (
    <Sheet
      title={title}
      onClose={onClose}
      className="transcript-sheet"
      footer={
        <form className="composer" onSubmit={submit}>
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={canSend ? "输入文字发送给数字人" : "数字人未连接"}
            disabled={!canSend}
            aria-label="发送文字"
          />
          <button type="submit" disabled={!canSend || !text.trim()} aria-label="发送" title="发送">
            <ArrowUp size={18} strokeWidth={2.6} />
          </button>
        </form>
      }
    >
      <div className="bubbles">
        {entries.length === 0 && <p className="empty">还没有对话。开始通话后，对话会自动保存到左侧列表。</p>}
        {entries.map((entry) => (
          <div key={entry.id} className={`bubble ${entry.speaker}${entry.pending ? " pending" : ""}`}>
            {entry.text}
          </div>
        ))}
        <div ref={endRef} />
      </div>
    </Sheet>
  );
}
