import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError } from '../../lib/api/client';

const BASE_INTERVAL_MS = 5_000;
const MAX_BACKOFF_MS = 30_000;

export interface UseOrderPollingOptions {
  enabled: boolean;
  isTerminal: boolean;
  resetKey: string;
  fetcher: (signal: AbortSignal) => Promise<void>;
  baseIntervalMs?: number;
}

export interface UseOrderPollingState {
  isRefreshing: boolean;
  isPausedHidden: boolean;
  lastCheckedAt: Date | null;
  pollError: string | null;
  manualRefresh: () => Promise<void>;
}

/**
 * Single-resource automatic status refresh hook.
 * - Never overlaps in-flight requests.
 * - Pauses when document is hidden and refreshes immediately on visibility return.
 * - Stops polling once the resource reaches a terminal state (DELIVERED/CANCELLED).
 * - Aborts in-flight requests on route change, resetKey change, logout, or unmount.
 * - Applies bounded exponential backoff on transient failures (5s -> 10s -> 20s -> 30s).
 */
export function useOrderPolling({
  enabled,
  isTerminal,
  resetKey,
  fetcher,
  baseIntervalMs = BASE_INTERVAL_MS,
}: UseOrderPollingOptions): UseOrderPollingState {
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isPausedHidden, setIsPausedHidden] = useState(() =>
    typeof document !== 'undefined' ? document.hidden : false,
  );
  const [lastCheckedAt, setLastCheckedAt] = useState<Date | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);

  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const terminalRef = useRef(isTerminal);
  terminalRef.current = isTerminal;

  const timerRef = useRef<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef(false);
  const failuresRef = useRef(0);
  const fatalStopRef = useRef(false);
  const epochRef = useRef(0);

  const clearScheduled = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const stopAll = useCallback(() => {
    epochRef.current += 1;
    clearScheduled();
    abortRef.current?.abort();
    abortRef.current = null;
    inFlightRef.current = false;
    setIsRefreshing(false);
  }, [clearScheduled]);

  const scheduleNextRef = useRef<() => void>(() => {});

  const runFetch = useCallback(
    async (isManual: boolean) => {
      if (!enabledRef.current || (!isManual && terminalRef.current) || inFlightRef.current) {
        return;
      }
      if (!isManual && typeof document !== 'undefined' && document.hidden) {
        return;
      }
      clearScheduled();
      inFlightRef.current = true;
      const myEpoch = epochRef.current;
      const controller = new AbortController();
      abortRef.current = controller;
      setIsRefreshing(true);

      try {
        await fetcherRef.current(controller.signal);
        if (controller.signal.aborted || myEpoch !== epochRef.current) return;
        failuresRef.current = 0;
        setPollError(null);
        setLastCheckedAt(new Date());
      } catch (err) {
        if (controller.signal.aborted || myEpoch !== epochRef.current) return;
        if (err instanceof ApiError && err.code === 'REQUEST_CANCELLED') return;
        if (err instanceof ApiError && (err.isAuthExpired || err.status === 404)) {
          // Stop automatic polling on auth expiry or missing order.
          failuresRef.current = 0;
          fatalStopRef.current = true;
          setPollError(err.message);
          return;
        }
        failuresRef.current += 1;
        setPollError(
          err instanceof ApiError
            ? err.message
            : 'Status refresh paused briefly. Retrying automatically.',
        );
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          inFlightRef.current = false;
          if (myEpoch === epochRef.current) {
            setIsRefreshing(false);
            if (
              enabledRef.current &&
              !terminalRef.current &&
              !fatalStopRef.current &&
              !(typeof document !== 'undefined' && document.hidden)
            ) {
              scheduleNextRef.current();
            }
          }
        }
      }
    },
    [clearScheduled],
  );

  scheduleNextRef.current = () => {
    clearScheduled();
    if (!enabledRef.current || terminalRef.current || fatalStopRef.current) return;
    if (typeof document !== 'undefined' && document.hidden) return;
    const delay =
      failuresRef.current === 0
        ? baseIntervalMs
        : Math.min(MAX_BACKOFF_MS, baseIntervalMs * 2 ** Math.min(failuresRef.current, 4));
    timerRef.current = window.setTimeout(() => {
      void runFetch(false);
    }, delay);
  };

  useEffect(() => {
    failuresRef.current = 0;
    fatalStopRef.current = false;
    setPollError(null);
    setLastCheckedAt(null);
    if (!enabled || isTerminal) {
      stopAll();
      return stopAll;
    }
    scheduleNextRef.current();

    const onVisibility = () => {
      const hidden = document.hidden;
      setIsPausedHidden(hidden);
      if (hidden) {
        clearScheduled();
        abortRef.current?.abort();
        abortRef.current = null;
        inFlightRef.current = false;
        setIsRefreshing(false);
      } else if (enabledRef.current && !terminalRef.current && !fatalStopRef.current) {
        void runFetch(false);
      }
    };
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      stopAll();
    };
  }, [clearScheduled, enabled, isTerminal, resetKey, runFetch, stopAll]);

  const manualRefresh = useCallback(async () => {
    failuresRef.current = 0;
    fatalStopRef.current = false;
    await runFetch(true);
  }, [runFetch]);

  return {
    isRefreshing,
    isPausedHidden,
    lastCheckedAt,
    pollError,
    manualRefresh,
  };
}
