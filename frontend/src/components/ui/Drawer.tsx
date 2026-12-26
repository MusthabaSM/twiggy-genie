import { useEffect, useRef } from 'react';
import { createPortal } from 'react-dom';
import { AnimatePresence, m } from 'motion/react';
import { X } from 'lucide-react';
import { IconButton } from './Button';
import { cn } from './cn';

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'textarea:not([disabled])',
  'input:not([disabled])',
  'select:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

let openInertDrawers = 0;
let prevRootInert = false;
let prevRootAriaHidden: string | null = null;

function setBackgroundInert(active: boolean) {
  const root = document.getElementById('root');
  if (!root) return;
  if (active) {
    if (openInertDrawers === 0) {
      prevRootInert = Boolean(root.inert);
      prevRootAriaHidden = root.getAttribute('aria-hidden');
      root.inert = true;
      root.toggleAttribute('inert', true);
      root.setAttribute('aria-hidden', 'true');
    }
    openInertDrawers += 1;
    return;
  }
  openInertDrawers = Math.max(0, openInertDrawers - 1);
  if (openInertDrawers === 0) {
    root.inert = prevRootInert;
    root.toggleAttribute('inert', prevRootInert);
    if (prevRootAriaHidden === null) {
      root.removeAttribute('aria-hidden');
    } else {
      root.setAttribute('aria-hidden', prevRootAriaHidden);
    }
  }
}

interface OverlayProps {
  open: boolean;
  onClose: () => void;
  title: string;
  headerContent?: React.ReactNode;
  children: React.ReactNode;
  side?: 'left' | 'right' | 'bottom';
  className?: string;
  bodyClassName?: string;
}

/**
 * Accessible slide-over drawer / mobile bottom sheet supporting Escape-to-close,
 * focus containment, inert background content, focus return, and reduced motion.
 */
export function Drawer({
  open,
  onClose,
  title,
  headerContent,
  children,
  side = 'left',
  className,
  bodyClassName = 'flex-1 overflow-y-auto',
}: OverlayProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const triggerRef = useRef<Element | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return;
    triggerRef.current = document.activeElement;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    setBackgroundInert(true);
    const focusTimer = window.setTimeout(() => closeRef.current?.focus(), 40);

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (event.key === 'Tab') {
        const panel = panelRef.current;
        if (!panel) return;
        const focusables = Array.from(
          panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
        ).filter((el) => !el.hasAttribute('disabled') && el.getAttribute('aria-hidden') !== 'true');
        if (focusables.length === 0) {
          event.preventDefault();
          panel.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (!first || !last) return;
        const active = document.activeElement;
        if (event.shiftKey) {
          if (!panel.contains(active) || active === first) {
            event.preventDefault();
            last.focus();
          }
        } else if (!panel.contains(active) || active === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);

    return () => {
      window.clearTimeout(focusTimer);
      window.removeEventListener('keydown', onKeyDown);
      document.body.style.overflow = prevOverflow;
      setBackgroundInert(false);
      if (triggerRef.current instanceof HTMLElement) {
        triggerRef.current.focus();
      }
    };
  }, [open]);

  const panelVariants =
    side === 'bottom'
      ? {
          initial: { y: '100%' },
          animate: { y: 0 },
          exit: { y: '100%' },
          positionClass:
            'inset-x-0 bottom-0 max-h-[85dvh] rounded-t-[24px] border-t border-border safe-area-bottom',
        }
      : side === 'right'
        ? {
            initial: { x: '100%' },
            animate: { x: 0 },
            exit: { x: '100%' },
            positionClass: 'inset-y-0 right-0 w-[min(360px,92vw)] border-l border-border',
          }
        : {
            initial: { x: '-100%' },
            animate: { x: 0 },
            exit: { x: '-100%' },
            positionClass: 'inset-y-0 left-0 w-[min(290px,86vw)] border-r border-border',
          };

  const overlay = (
    <AnimatePresence>
      {open && (
        <div className="fixed inset-0 z-50" role="dialog" aria-modal="true" aria-label={title}>
          <m.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.18 }}
            onClick={onClose}
            className="absolute inset-0 bg-ink/30 backdrop-blur-[2px]"
          />
          <m.div
            ref={panelRef}
            tabIndex={-1}
            initial={panelVariants.initial}
            animate={panelVariants.animate}
            exit={panelVariants.exit}
            transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
            className={cn(
              'fixed flex flex-col bg-surface shadow-[var(--shadow-drawer)] focus:outline-none',
              panelVariants.positionClass,
              className,
            )}
          >
            {side === 'bottom' && (
              <div className="flex justify-center pt-2.5 pb-1" aria-hidden="true">
                <span className="h-1 w-10 rounded-full bg-border-strong" />
              </div>
            )}
            <div className="flex items-center justify-between gap-2 border-b border-border px-4 py-3">
              {headerContent ?? <h2 className="text-[15.5px] font-semibold text-ink">{title}</h2>}
              <IconButton ref={closeRef} label={`Close ${title}`} size="sm" onClick={onClose}>
                <X className="h-4.5 w-4.5" aria-hidden="true" />
              </IconButton>
            </div>
            <div className={bodyClassName}>{children}</div>
          </m.div>
        </div>
      )}
    </AnimatePresence>
  );

  return typeof document !== 'undefined' ? createPortal(overlay, document.body) : overlay;
}
