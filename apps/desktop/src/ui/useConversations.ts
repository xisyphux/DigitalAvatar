import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import {
  conversationChanges,
  conversationsReducer,
  EMPTY_CONVERSATIONS,
  type Conversation,
  type ConversationMessage,
  type ConversationRepository,
} from "../lib/conversations.js";
import { newId } from "../lib/ids.js";

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export interface ConversationsApi {
  loaded: boolean;
  list: Conversation[];
  activeId: string | null;
  active: Conversation | null;
  error: string | null;
  clearError(): void;
  /** Adds or updates turns of the active conversation, creating it on the first message. */
  record(messages: ConversationMessage[]): void;
  select(id: string | null): void;
  rename(id: string, title: string): void;
  setPinned(id: string, pinned: boolean): void;
  remove(id: string): void;
  removeAll(): void;
}

/** Saved conversations: pure reducer state, written to the repository as a diff after every change. */
export function useConversations(repository: ConversationRepository | null): ConversationsApi {
  const [state, dispatch] = useReducer(conversationsReducer, EMPTY_CONVERSATIONS);
  const [error, setError] = useState<string | null>(null);
  // What storage holds (by object identity); `null` until the first load answered.
  const stored = useRef<Conversation[] | null>(null);
  const writes = useRef<Promise<void>>(Promise.resolve());

  const enqueue = useCallback((write: () => Promise<void>) => {
    writes.current = writes.current.then(write).catch((err: unknown) => setError(`保存对话失败：${message(err)}`));
  }, []);

  useEffect(() => {
    if (!repository) {
      stored.current = [];
      dispatch({ type: "loaded", list: [] });
      return;
    }
    let cancelled = false;
    repository.list().then(
      (list) => {
        if (cancelled) return;
        stored.current = list;
        dispatch({ type: "loaded", list });
      },
      (err: unknown) => {
        if (cancelled) return;
        setError(`读取已保存的对话失败：${message(err)}`);
        stored.current = [];
        dispatch({ type: "loaded", list: [] });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [repository]);

  useEffect(() => {
    if (!state.loaded || stored.current === null || !repository) return;
    const changes = conversationChanges(stored.current, state.list);
    stored.current = state.list;
    if (changes.put.length || changes.remove.length) enqueue(() => repository.apply(changes));
  }, [enqueue, repository, state.list, state.loaded]);

  const record = useCallback((messages: ConversationMessage[]) => {
    if (messages.length) dispatch({ type: "record", messages, newId: newId(), nowMs: Date.now() });
  }, []);
  const select = useCallback((id: string | null) => dispatch({ type: "select", id }), []);
  const rename = useCallback((id: string, title: string) => dispatch({ type: "rename", id, title }), []);
  const setPinned = useCallback((id: string, pinned: boolean) => dispatch({ type: "pin", id, pinned }), []);
  const remove = useCallback((id: string) => dispatch({ type: "remove", id }), []);
  const removeAll = useCallback(() => {
    dispatch({ type: "clear" });
    // Also drops records this version could not read.
    if (repository) enqueue(() => repository.clear());
  }, [enqueue, repository]);

  const active = useMemo(() => state.list.find((c) => c.id === state.activeId) ?? null, [state.activeId, state.list]);
  return {
    loaded: state.loaded, list: state.list, activeId: state.activeId, active, error,
    clearError: useCallback(() => setError(null), []),
    record, select, rename, setPinned, remove, removeAll,
  };
}
