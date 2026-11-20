import type { TranscriptEntry } from "./transcript.js";

export interface Caption {
  key: string;
  speaker: "user" | "assistant";
  text: string;
  pending: boolean;
}

/** The latest spoken line (user ASR or assistant reply); system notes never become captions. */
export function currentCaption(entries: readonly TranscriptEntry[], maxChars = 80): Caption | null {
  for (let i = entries.length - 1; i >= 0; i--) {
    const entry = entries[i]!;
    if (entry.speaker === "system") continue;
    const text = captionText(entry.text, maxChars);
    if (!text) return null;
    return { key: entry.id, speaker: entry.speaker, text, pending: entry.pending };
  }
  return null;
}

/** Keeps the tail of long lines, preferably starting after a sentence break. */
export function captionText(text: string, maxChars: number): string {
  const clean = text.replace(/\s+/g, " ").trim();
  if (clean.length <= maxChars) return clean;
  const tail = clean.slice(-maxChars);
  const breakAt = tail.search(/[。！？；.!?;]\s*\S/);
  const start = breakAt >= 0 && breakAt < maxChars / 2 ? breakAt + 1 : 0;
  return `…${tail.slice(start).trimStart()}`;
}
