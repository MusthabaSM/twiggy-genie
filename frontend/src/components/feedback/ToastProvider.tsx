import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useLocation } from 'react-router-dom';
import { AnimatePresence, m } from 'motion/react';
import { AlertCircle, CheckCircle2, Info, X } from 'lucide-react';
import { cn } from '../ui/cn';

type ToastTone = 'success' | 'error' | 'info';

interface ToastItem {
  id: number;
  tone: ToastTone;
  message: string;
}

interface ToastContextValue {
  notify: (message: string, tone?: ToastTone) => void;
  clearAll: () => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const AUTO_DISMISS_MS: Record<ToastTone, number> = {
  success: 3200,
  info: 4000,
  error: 5500,
};

export function ToastRouteWatcher() {
  const location = useLocation();
  const prevPathRef = useRef(location.pathname);
  const ctx = useContext(ToastContext);

  useEffect(() => {
    if (prevPathRef.current !== location.pathname) {
      prevPathRef.current = location.pathname;
      ctx?.clearAll();
    }
  }, [location.pathname, ctx]);

  return null;
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const itemsRef = useRef<ToastItem[]>([]);
  const nextIdRef = useRef(1);
  const timersRef = useRef<Map<number, number>>(new Map());

  const dismiss = useCallback((id: number) => {
    const t = timersRef.current.get(id);
    if (t !== undefined) {
      window.clearTimeout(t);
      timersRef.current.delete(id);
    }
    itemsRef.current = itemsRef.current.filter((item) => item.id !== id);
    setItems(itemsRef.current);
  }, []);

  const clearAll = useCallback(() => {
    for (const timer of timersRef.current.values()) {
      window.clearTimeout(timer);
    }
    timersRef.current.clear();
    itemsRef.current = [];
    setItems([]);
  }, []);

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) {
        window.clearTimeout(timer);
      }
      timers.clear();
    };
  }, []);

  const notify = useCallback(
    (message: string, tone: ToastTone = 'info') => {
      // Deduplicate active identical toasts and schedule timers strictly outside state updaters.
      const existing = itemsRef.current.find((i) => i.message === message && i.tone === tone);
      if (existing) {
        const oldTimer = timersRef.current.get(existing.id);
        if (oldTimer !== undefined) window.clearTimeout(oldTimer);
        timersRef.current.set(
          existing.id,
          window.setTimeout(() => dismiss(existing.id), AUTO_DISMISS_MS[tone]),
        );
        return;
      }

      const id = nextIdRef.current++;
      const dropped = itemsRef.current.slice(0, Math.max(0, itemsRef.current.length - 1));
      for (const item of dropped) {
        const dt = timersRef.current.get(item.id);
        if (dt !== undefined) {
          window.clearTimeout(dt);
          timersRef.current.delete(item.id);
        }
      }
      const next = [...itemsRef.current.slice(-1), { id, tone, message }];
      itemsRef.current = next;
      timersRef.current.set(
        id,
        window.setTimeout(() => dismiss(id), AUTO_DISMISS_MS[tone]),
      );
      setItems(next);
    },
    [dismiss],
  );

  const value = useMemo(() => ({ notify, clearAll }), [notify, clearAll]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      {/* Positioned top-center below header so it never covers the cart panel, sidebar footer, or composer */}
      <div
        aria-live="polite"
        aria-relevant="additions text"
        className="pointer-events-none fixed inset-x-0 top-[72px] z-40 flex flex-col items-center gap-2 px-4"
      >
        <AnimatePresence>
          {items.map((item) => (
            <m.div
              key={item.id}
              initial={{ opacity: 0, y: 8, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: 0.98 }}
              transition={{ duration: 0.16 }}
              role={item.tone === 'error' ? 'alert' : 'status'}
              className={cn(
                'pointer-events-auto flex w-full max-w-[340px] items-center gap-2.5 rounded-[12px] border bg-surface px-3.5 py-2.5 text-sm shadow-[var(--shadow-drawer)]',
                item.tone === 'error'
                  ? 'border-red-200 text-red-900'
                  : item.tone === 'success'
                    ? 'border-emerald-200 text-emerald-950'
                    : 'border-border-strong text-ink',
              )}
            >
              {item.tone === 'success' ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-success" aria-hidden="true" />
              ) : item.tone === 'error' ? (
                <AlertCircle className="h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
              ) : (
                <Info className="h-4 w-4 shrink-0 text-brand-600" aria-hidden="true" />
              )}
              <span className="flex-1 text-[13px] leading-snug">{item.message}</span>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                aria-label="Dismiss notification"
                className="inline-flex h-6 w-6 shrink-0 cursor-pointer items-center justify-center rounded-md text-ink-muted hover:bg-surface-subtle hover:text-ink"
              >
                <X className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </m.div>
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used within ToastProvider.');
  return ctx;
}
