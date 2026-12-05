import { useEffect, useState } from "react";
import { api, type HarnessStatus } from "../lib/api";

/** The MCP harness state (all requests, or one book's), polled while `enabled`. */
export function useHarness(enabled: boolean, bookId?: number, intervalMs = 2500) {
  const [status, setStatus] = useState<HarnessStatus | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let current = true;
    const load = () =>
      api
        .getHarness(bookId)
        .then((s) => current && setStatus(s))
        .catch(() => current && setStatus(null));
    load();
    const timer = setInterval(load, intervalMs);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [enabled, bookId, intervalMs]);

  return enabled ? status : null;
}
