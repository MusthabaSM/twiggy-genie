import { useEffect, useRef, type KeyboardEvent } from 'react';
import { ArrowUp, Info, Square } from 'lucide-react';
import { cn } from '../../components/ui/cn';

export const MAX_MESSAGE_LENGTH = 2000;

interface MessageComposerProps {
  value: string;
  onChange: (next: string) => void;
  onSubmit: () => void;
  onStop?: () => void;
  isStreaming?: boolean;
  disabled?: boolean;
  statusNotice?: string | null;
  placeholder?: string;
  voiceControls?: React.ReactNode;
  inputRef?: React.RefObject<HTMLTextAreaElement | null>;
}

export function MessageComposer({
  value,
  onChange,
  onSubmit,
  onStop,
  isStreaming = false,
  disabled = false,
  statusNotice,
  placeholder = 'Ask for spicy veg under ₹300…',
  inputRef,
  voiceControls,
}: MessageComposerProps) {
  const internalRef = useRef<HTMLTextAreaElement | null>(null);
  const textareaRef = inputRef ?? internalRef;

  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const nextHeight = Math.min(el.scrollHeight, 168);
    el.style.height = `${nextHeight}px`;
    el.style.overflowY = el.scrollHeight > 168 ? 'auto' : 'hidden';
  }, [value, textareaRef]);

  const trimmedLength = value.trim().length;
  const isOverLimit = value.length > MAX_MESSAGE_LENGTH;
  const canSend = trimmedLength > 0 && !isOverLimit && !isStreaming && !disabled;

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.nativeEvent.isComposing || event.repeat) return;
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (canSend) {
        onSubmit();
      }
    }
  };

  return (
    <div className="mx-auto w-full max-w-[760px]">
      {statusNotice && (
        <div
          role="status"
          aria-live="polite"
          className="mb-2.5 flex items-start gap-2 rounded-[12px] border border-brand-200 bg-brand-50 px-3.5 py-2.5 text-[13px] text-brand-800"
        >
          <Info className="mt-0.5 h-4 w-4 shrink-0 text-brand-600" aria-hidden="true" />
          <span>{statusNotice}</span>
        </div>
      )}

      <div
        className={cn(
          'rounded-[20px] border bg-surface p-2.5 shadow-[var(--shadow-composer)] transition-colors',
          isOverLimit
            ? 'border-danger focus-within:border-danger'
            : 'border-border-strong focus-within:border-brand-500',
        )}
      >
        <label htmlFor="genie-composer" className="sr-only">
          Describe what you want to eat
        </label>
        <div className="flex items-end gap-2">
          <textarea
            ref={textareaRef}
            id="genie-composer"
            rows={1}
            value={value}
            disabled={disabled}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={placeholder}
            aria-invalid={isOverLimit || undefined}
            aria-describedby={isOverLimit ? 'genie-composer-limit' : undefined}
            className="max-h-[168px] min-h-[44px] flex-1 resize-none overflow-hidden bg-transparent px-2.5 py-2.5 text-[14.5px] leading-snug text-ink placeholder:text-stone-400 focus:outline-none focus-visible:outline-none disabled:opacity-60 sm:text-[15px] sm:leading-relaxed"
          />
          {isStreaming && onStop ? (
            <button
              type="button"
              onClick={onStop}
              aria-label="Stop response"
              title="Stop response (does not cancel an already-sent cart update)"
              className="mb-0.5 flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-[12px] bg-ink text-white transition-colors hover:bg-stone-800 active:scale-95"
            >
              <Square className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              disabled={!canSend}
              onClick={onSubmit}
              aria-label="Send message to Genie"
              title={
                isOverLimit
                  ? `Message must be ${MAX_MESSAGE_LENGTH.toLocaleString('en-IN')} characters or fewer`
                  : canSend
                    ? 'Send message'
                    : 'Type a craving first'
              }
              className={cn(
                'mb-0.5 flex h-10 w-10 shrink-0 cursor-pointer items-center justify-center rounded-[12px] transition-all duration-150 disabled:cursor-not-allowed',
                canSend
                  ? 'bg-brand-700 text-white hover:bg-brand-800 active:scale-95'
                  : 'bg-surface-subtle text-stone-400',
              )}
            >
              <ArrowUp className="h-4.5 w-4.5" strokeWidth={2.4} aria-hidden="true" />
            </button>
          )}
        </div>

        {voiceControls}

        {isOverLimit && (
          <p
            id="genie-composer-limit"
            role="alert"
            className="px-2.5 pt-1 text-[12px] font-medium text-danger"
          >
            Keep your message within {MAX_MESSAGE_LENGTH.toLocaleString('en-IN')} characters (
            {value.length.toLocaleString('en-IN')}/{MAX_MESSAGE_LENGTH.toLocaleString('en-IN')}).
          </p>
        )}

        <div className="mt-1 flex flex-wrap items-center justify-between gap-2 border-t border-border/70 px-2.5 pt-2 text-[11.5px] text-ink-muted">
          <span className="hidden sm:inline">
            Press{' '}
            <kbd className="rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-sans text-[11px] font-medium text-ink-secondary">
              Enter
            </kbd>{' '}
            to send ·{' '}
            <kbd className="rounded border border-border bg-surface-subtle px-1.5 py-0.5 font-sans text-[11px] font-medium text-ink-secondary">
              Shift + Enter
            </kbd>{' '}
            for new line
          </span>
          <span>
            {isStreaming
              ? 'Stopping ends live display only — check your cart if updating items.'
              : 'Food ordering demo · Prices are all-inclusive'}
          </span>
        </div>
      </div>
    </div>
  );
}
