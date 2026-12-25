import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { StatusResponse } from "../types";

/** Polls /api/status every `intervalMs`. Used both by the sidebar's
 * online/offline dot and the dashboard's stat cards, so they always agree. */
export function useStatus(intervalMs = 8000): StatusResponse | null {
  const [status, setStatus] = useState<StatusResponse | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function poll() {
      try {
        const res = await api.get<StatusResponse>("/status");
        if (!cancelled) setStatus(res.data);
      } catch {
        // Transient network hiccup - keep showing the last known status
        // rather than flashing an error state.
      }
    }

    poll();
    const id = setInterval(poll, intervalMs);
    return () => {
      cancelled = true;
      clearInterval(id);
    };
  }, [intervalMs]);

  return status;
}
