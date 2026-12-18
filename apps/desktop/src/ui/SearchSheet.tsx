import { Search, X } from "lucide-react";
import { useMemo, useState } from "react";
import {
  conversationPreview,
  groupConversations,
  matchSnippet,
  searchConversations,
  type Conversation,
} from "../lib/conversations.js";
import { Sheet } from "./Sheet.js";

interface Props {
  conversations: Conversation[];
  activeId: string | null;
  /** A call is in progress: only its own conversation can be opened. */
  locked: boolean;
  onSelect(id: string): void;
  onClose(): void;
}

/** Marks every case-insensitive occurrence of `query` in `text`. */
function Highlight({ text, query }: { text: string; query: string }) {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return <>{text}</>;
  const lower = text.toLocaleLowerCase();
  const parts: Array<string | { mark: string }> = [];
  let from = 0;
  for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, at + needle.length)) {
    if (at > from) parts.push(text.slice(from, at));
    parts.push({ mark: text.slice(at, at + needle.length) });
    from = at + needle.length;
  }
  if (from < text.length) parts.push(text.slice(from));
  return <>{parts.map((part, i) => (typeof part === "string" ? part : <mark key={i}>{part.mark}</mark>))}</>;
}

/** ChatGPT-style chat search: recent conversations by date, or matches with the text around them. */
export function SearchSheet({ conversations, activeId, locked, onSelect, onClose }: Props) {
  const [query, setQuery] = useState("");
  const searching = query.trim() !== "";
  const groups = useMemo(
    () => (searching
      ? [{ label: "搜索结果", items: searchConversations(conversations, query) }]
      : groupConversations(conversations, Date.now())),
    [conversations, query, searching],
  );
  const results = groups.flatMap((g) => g.items);
  const openable = (c: Conversation) => !locked || c.id === activeId;

  return (
    <Sheet title="搜索对话" onClose={onClose} className="search-sheet">
      <div className="search-field">
        <Search size={16} />
        <input
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            const first = results.find(openable);
            if (first) onSelect(first.id);
          }}
          placeholder="按标题或内容搜索"
          aria-label="搜索对话"
          spellCheck={false}
        />
        {query && (
          <button type="button" onClick={() => setQuery("")} aria-label="清除搜索" title="清除搜索">
            <X size={14} />
          </button>
        )}
      </div>

      {conversations.length === 0 && <p className="search-empty">还没有保存的对话。开始通话后，对话会自动保存。</p>}
      {searching && results.length === 0 && <p className="search-empty">没有匹配「{query.trim()}」的对话</p>}

      {groups.map((group) => group.items.length > 0 && (
        <section key={group.label} className="search-group" aria-label={group.label}>
          <h3 className="search-group-title">{group.label}</h3>
          <ul>
            {group.items.map((c) => {
              const snippet = searching ? matchSnippet(c, query) : conversationPreview(c);
              return (
                <li key={c.id}>
                  <button
                    type="button"
                    className={`search-item${c.id === activeId ? " active" : ""}`}
                    disabled={!openable(c)}
                    title={openable(c) ? c.title : "通话中不能切换对话，先结束通话"}
                    onClick={() => onSelect(c.id)}
                  >
                    <span className="search-item-title"><Highlight text={c.title} query={searching ? query : ""} /></span>
                    {snippet && (
                      <span className="search-item-snippet"><Highlight text={snippet} query={searching ? query : ""} /></span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </Sheet>
  );
}
