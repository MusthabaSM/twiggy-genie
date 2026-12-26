import { useState } from 'react';
import { AlertCircle, AlertTriangle, ChevronDown, ChevronRight, Info } from 'lucide-react';
import { cn } from '../ui/cn';
import type { ErrorActionKind, PresentedError } from '../../lib/errors/errorPresentation';

export function ErrorPresentationCard({
  presented,
  onAction,
  disabled = false,
}: {
  presented: PresentedError;
  onAction?: (kind: ErrorActionKind) => void;
  disabled?: boolean;
}) {
  const [techOpen, setTechOpen] = useState(false);

  const toneStyles =
    presented.tone === 'danger'
      ? {
          wrap: 'border-red-200 bg-danger-soft/80 text-red-950',
          icon: <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />,
          detail: 'text-red-900/90',
        }
      : presented.tone === 'warning'
        ? {
            wrap: 'border-amber-200 bg-warning-soft/90 text-amber-950',
            icon: (
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
            ),
            detail: 'text-amber-950/85',
          }
        : {
            wrap: 'border-border-strong bg-surface-subtle text-ink',
            icon: <Info className="mt-0.5 h-4 w-4 shrink-0 text-brand-600" aria-hidden="true" />,
            detail: 'text-ink-secondary',
          };

  return (
    <div
      role={presented.tone === 'danger' ? 'alert' : 'status'}
      className={cn('rounded-[14px] border px-3.5 py-3 text-[13.5px]', toneStyles.wrap)}
    >
      <div className="flex items-start gap-2.5">
        {toneStyles.icon}
        <div className="min-w-0 flex-1 space-y-1">
          <p className="font-semibold leading-snug">{presented.title}</p>
          <p className={cn('text-[13px] leading-relaxed break-words', toneStyles.detail)}>
            {presented.summary}
          </p>
          {presented.detailLine && (
            <p className="text-[12.5px] font-medium leading-snug text-ink">
              {presented.detailLine}
            </p>
          )}

          {presented.actions.length > 0 && onAction && (
            <div className="flex flex-wrap items-center gap-1.5 pt-1.5">
              {presented.actions.map((act, idx) => (
                <button
                  key={act.kind}
                  type="button"
                  disabled={disabled}
                  onClick={() => onAction(act.kind)}
                  className={cn(
                    'inline-flex h-8 cursor-pointer items-center rounded-[9px] px-2.5 text-[12px] font-semibold transition-colors disabled:cursor-not-allowed disabled:opacity-50',
                    idx === 0
                      ? 'border border-stone-300 bg-surface text-ink hover:bg-surface-subtle'
                      : 'text-brand-800 hover:bg-surface/70',
                  )}
                >
                  {act.label}
                </button>
              ))}
            </div>
          )}

          <div className="pt-1">
            <button
              type="button"
              aria-expanded={techOpen}
              onClick={() => setTechOpen((v) => !v)}
              className="inline-flex cursor-pointer items-center gap-1 text-[11.5px] font-medium text-ink-muted hover:text-ink"
            >
              {techOpen ? (
                <ChevronDown className="h-3 w-3" aria-hidden="true" />
              ) : (
                <ChevronRight className="h-3 w-3" aria-hidden="true" />
              )}
              <span>{techOpen ? 'Hide technical details' : 'Technical details'}</span>
            </button>
            {techOpen && (
              <div className="mt-1.5 rounded-[10px] border border-border bg-surface px-2.5 py-2 font-mono text-[11px] text-ink-secondary">
                <p>code: {presented.technicalCode}</p>
                {presented.technicalDetails.map(([k, v]) => (
                  <p key={k} className="break-all">
                    {k}: {v}
                  </p>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
