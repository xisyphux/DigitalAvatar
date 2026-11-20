import { useEffect, useState } from "react";

/** Current time, re-rendered every `intervalMs` while `active`. */
export function useNow(active: boolean, intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
  return now;
}

/**
 * Returns `value` until it has stayed unchanged for `holdMs` (by `signature`), then `null`.
 * `sticky` values (e.g. a caption still being streamed) never expire.
 */
export function useTransient<T>(value: T | null, signature: string | null, holdMs: number, sticky = false): T | null {
  const [expired, setExpired] = useState<string | null>(null);
  useEffect(() => {
    if (signature === null || sticky) return;
    const timer = setTimeout(() => setExpired(signature), holdMs);
    return () => clearTimeout(timer);
  }, [signature, holdMs, sticky]);
  return value !== null && signature !== null && (sticky || expired !== signature) ? value : null;
}
