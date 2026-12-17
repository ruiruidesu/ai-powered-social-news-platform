"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { DEMO } from "./demo";

/** Load data now and again every `ms` while the tab is visible. */
export function usePoll<T>(load: () => Promise<T>, ms = 15_000, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const loadRef = useRef(load);
  loadRef.current = load;

  const reload = useCallback(async () => {
    try {
      setData(await loadRef.current());
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    reload();
    // The demo replays in the browser, so polling is free; poll often so its short waits feel live.
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") reload();
    }, DEMO ? Math.min(ms, 1_000) : ms);
    return () => clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, reload, ...deps]);

  return { data, error, reload, setData };
}
