import { useId, useState } from 'react';
import { CheckCircle2, ChevronDown, ChevronRight, Loader2, Wrench, XCircle } from 'lucide-react';
import { cn } from '../../components/ui/cn';

export interface ToolActivityItem {
  toolCallId: string;
  toolName: string;
  status: 'running' | 'success' | 'error';
  latencyMs?: number;
  sanitizedArgs?: Record<string, unknown>;
  sanitizedSummary?: Record<string, unknown>;
  errorCode?: string;
  errorMessage?: string;
  errorDetails?: Record<string, unknown> | null;
  truncated?: boolean;
}

const TOOL_LABELS: Record<string, string> = {
  search_restaurants: 'Finding restaurants',
  get_menu: 'Checking the menu',
  add_to_cart: 'Updating your cart',
  view_cart: 'Checking your cart',
  preview_order: 'Reviewing your order',
  place_order: 'Placing your order',
  track_order: 'Checking delivery status',
  cancel_order: 'Cancelling your order',
};

const FRIENDLY_ERROR_COPY: Record<string, string> = {
  BUDGET_EXCEEDED: 'Over your active budget',
  DIET_VIOLATION: 'Outside your dietary preference',
  ALLERGEN_VIOLATION: 'Lists an ingredient you avoid',
  CLOSED_RESTAURANT: 'Kitchen is currently closed',
  CROSS_RESTAURANT_CART: 'Cart holds items from another kitchen',
  ETA_EXCEEDED: 'Outside your delivery window',
  CART_MODIFIED: 'Your cart changed — please refresh',
  PREVIEW_ONLY_TURN_GUARD: 'Review only — cart was not changed',
  READ_ONLY_TURN_GUARD: 'Read-only request — cart was not changed',
  CANCELLATION_NOT_ELIGIBLE: 'This order can no longer be cancelled',
};

function getReadableToolLabel(toolName: string): string {
  return TOOL_LABELS[toolName] ?? 'Checking order details';
}

function buildCollapsedHeadline(items: ToolActivityItem[]): {
  label: string;
  mobileLabel: string;
  latency: string | null;
} {
  const running = items.find((i) => i.status === 'running');
  if (running) {
    const lbl = `${getReadableToolLabel(running.toolName)}…`;
    return { label: lbl, mobileLabel: lbl, latency: null };
  }

  const totalLatencyMs = items.reduce((acc, i) => acc + (i.latencyMs ?? 0), 0);
  const latency = totalLatencyMs > 0 ? `${totalLatencyMs} ms` : null;

  if (items.length === 1) {
    const only = items[0]!;
    if (only.status === 'error') {
      const lbl =
        (only.errorCode && FRIENDLY_ERROR_COPY[only.errorCode]) ||
        getReadableToolLabel(only.toolName);
      return {
        label: lbl,
        mobileLabel: only.errorCode === 'BUDGET_EXCEEDED' ? 'Over budget' : lbl,
        latency,
      };
    }
    const s = only.sanitizedSummary ?? {};
    if (only.toolName === 'search_restaurants' && typeof s.restaurants_count === 'number') {
      const n = s.restaurants_count;
      return {
        label: `Found ${n} matching kitchen${n === 1 ? '' : 's'}`,
        mobileLabel: `${n} match${n === 1 ? '' : 'es'} found`,
        latency,
      };
    }
    if (only.toolName === 'get_menu' && typeof s.items_count === 'number') {
      const n = s.items_count;
      return {
        label: `Loaded ${n} menu item${n === 1 ? '' : 's'}`,
        mobileLabel: `${n} item${n === 1 ? '' : 's'} loaded`,
        latency,
      };
    }
    if (only.toolName === 'add_to_cart') {
      return { label: 'Updated your cart', mobileLabel: 'Cart updated', latency };
    }
    if (only.toolName === 'view_cart') {
      const empty = s.is_empty === true;
      return {
        label: empty ? 'Checked empty cart' : 'Checked your cart',
        mobileLabel: empty ? 'Cart empty' : 'Cart checked',
        latency,
      };
    }
    if (only.toolName === 'preview_order') {
      return { label: 'Order preview ready', mobileLabel: 'Preview ready', latency };
    }
    const lbl = getReadableToolLabel(only.toolName);
    return { label: lbl, mobileLabel: lbl, latency };
  }

  const failed = items.filter((i) => i.status === 'error').length;
  if (failed > 0) {
    const lbl = `${items.length} steps · ${failed} issue${failed === 1 ? '' : 's'}`;
    return {
      label: lbl,
      mobileLabel: lbl,
      latency,
    };
  }
  const lbl = `Checked ${items.length} steps`;
  return { label: lbl, mobileLabel: `${items.length} steps`, latency };
}

function summarizeFriendlyResult(item: ToolActivityItem): string {
  if (item.status === 'running') return 'Working…';
  if (item.status === 'error') {
    return (item.errorCode && FRIENDLY_ERROR_COPY[item.errorCode]) || 'Step could not be completed';
  }
  const s = item.sanitizedSummary ?? {};
  const parts: string[] = [];
  if (typeof s.restaurants_count === 'number') {
    parts.push(`${s.restaurants_count} kitchen${s.restaurants_count === 1 ? '' : 's'}`);
  }
  if (typeof s.items_count === 'number') {
    parts.push(`${s.items_count} item${s.items_count === 1 ? '' : 's'}`);
  }
  if (typeof s.total === 'string' && item.toolName !== 'search_restaurants') {
    parts.push(`₹${s.total}`);
  } else if (typeof s.total === 'number' && item.toolName === 'search_restaurants') {
    parts.push(`${s.total} total match${s.total === 1 ? '' : 'es'}`);
  }
  if (typeof s.eta_minutes === 'number') {
    parts.push(`~${s.eta_minutes} min`);
  } else if (typeof s.estimated_eta_minutes === 'number') {
    parts.push(`~${s.estimated_eta_minutes} min`);
  }
  if (s.is_empty === true && item.toolName === 'view_cart') {
    parts.push('Cart is empty');
  }
  if (typeof s.status === 'string') {
    parts.push(s.status.replace(/_/g, ' ').toLowerCase());
  }
  return parts.length > 0 ? parts.join(' · ') : 'Completed';
}

function stripNestedBlocked(value: unknown, blocked: Set<string>, depth = 0): unknown {
  if (value === null || value === undefined) return value;
  if (typeof value !== 'object') return value;
  if (depth > 5) return '[REDACTED]';
  if (Array.isArray(value)) {
    return value.slice(0, 12).map((item) => stripNestedBlocked(item, blocked, depth + 1));
  }
  const clean: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (blocked.has(k.toLowerCase())) continue;
    clean[k] = stripNestedBlocked(v, blocked, depth + 1);
  }
  return clean;
}

function formatSafePairs(obj?: Record<string, unknown>): [string, string][] {
  if (!obj) return [];
  const blocked = new Set([
    'token',
    'bearer',
    'authorization',
    'confirmation_id',
    'extra_approval_token',
    'password',
    'secret',
    'api_key',
    'thought_signature',
    'reasoning',
  ]);
  const out: [string, string][] = [];
  for (const [k, v] of Object.entries(obj)) {
    if (blocked.has(k.toLowerCase())) continue;
    if (v === null || v === undefined || v === '') continue;
    const safeVal = stripNestedBlocked(v, blocked);
    const text =
      typeof safeVal === 'string' || typeof safeVal === 'number' || typeof safeVal === 'boolean'
        ? String(safeVal)
        : Array.isArray(safeVal)
          ? safeVal.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ')
          : JSON.stringify(safeVal);
    out.push([k, text.length > 120 ? `${text.slice(0, 120)}…` : text]);
    if (out.length >= 10) break;
  }
  return out;
}

/**
 * Consolidated single-line status disclosure driven purely by real SSE tool events.
 * Collapsed by default (including while running so only ONE spinner appears on screen);
 * expands on demand to show step summaries, MCP tool names, sanitized inputs, and latency.
 */
export function ToolActivityDisclosure({
  items,
  rawTranscript,
  isHistorical = false,
}: {
  items: ToolActivityItem[];
  rawTranscript?: string | null;
  isHistorical?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const [openTechIds, setOpenTechIds] = useState<Record<string, boolean>>({});
  const panelId = useId();

  if (items.length === 0) return null;

  const isRunning = items.some((i) => i.status === 'running');
  const hasError = items.some((i) => i.status === 'error');
  const headline = buildCollapsedHeadline(items);

  return (
    <div className="mb-2 rounded-[12px] border border-border/80 bg-surface-subtle/60 text-[12.5px]">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={panelId}
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full cursor-pointer items-center justify-between gap-2 rounded-[12px] px-3 py-2 text-left transition-colors hover:bg-surface-subtle"
      >
        <span className="flex min-w-0 items-center gap-2">
          {isRunning ? (
            <Loader2
              className="h-3.5 w-3.5 shrink-0 animate-spin text-brand-600"
              aria-hidden="true"
            />
          ) : hasError ? (
            <XCircle className="h-3.5 w-3.5 shrink-0 text-warning" aria-hidden="true" />
          ) : (
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-success" aria-hidden="true" />
          )}
          <span className="truncate font-medium text-ink-secondary sm:hidden">
            {headline.mobileLabel}
          </span>
          <span className="hidden truncate font-medium text-ink-secondary sm:inline">
            {headline.label}
          </span>
          {headline.latency && (
            <span className="shrink-0 text-[11.5px] font-medium whitespace-nowrap text-ink-muted tabular-nums">
              · {headline.latency}
            </span>
          )}
          {isHistorical && !isRunning && (
            <span className="hidden shrink-0 rounded-full bg-surface px-1.5 py-0.5 text-[10px] font-medium text-ink-muted sm:inline">
              Saved
            </span>
          )}
        </span>
        <span className="flex shrink-0 items-center gap-1 text-[11.5px] font-medium text-ink-muted">
          <span>{expanded ? 'Hide details' : 'Details'}</span>
          {expanded ? (
            <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
          )}
        </span>
      </button>

      {expanded && (
        <div id={panelId} className="border-t border-border/70 px-3 py-1">
          <ul className="divide-y divide-border/70">
            {items.map((item) => {
              const summary = summarizeFriendlyResult(item);
              const showTech = Boolean(openTechIds[item.toolCallId]);
              const argPairs = formatSafePairs(item.sanitizedArgs);
              const summaryPairs = formatSafePairs(item.sanitizedSummary);
              return (
                <li key={item.toolCallId} className="py-2">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 items-start gap-2">
                      {item.status === 'running' ? (
                        <Loader2
                          className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin text-brand-600"
                          aria-hidden="true"
                        />
                      ) : item.status === 'error' ? (
                        <XCircle
                          className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning"
                          aria-hidden="true"
                        />
                      ) : (
                        <CheckCircle2
                          className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success"
                          aria-hidden="true"
                        />
                      )}
                      <div className="min-w-0">
                        <p className="font-semibold text-ink">
                          {getReadableToolLabel(item.toolName)}
                        </p>
                        <p
                          className={cn(
                            'text-[12px] leading-snug break-words',
                            item.status === 'error' ? 'text-warning' : 'text-ink-secondary',
                          )}
                        >
                          {summary}
                        </p>
                      </div>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      {typeof item.latencyMs === 'number' && (
                        <span className="text-[11px] font-medium text-ink-muted tabular-nums">
                          {item.latencyMs} ms
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={() =>
                          setOpenTechIds((prev) => ({
                            ...prev,
                            [item.toolCallId]: !prev[item.toolCallId],
                          }))
                        }
                        aria-expanded={showTech}
                        className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-border bg-surface px-1.5 py-0.5 text-[11px] text-ink-muted hover:text-ink"
                      >
                        <Wrench className="h-3 w-3" aria-hidden="true" />
                        <span>{showTech ? 'Hide' : 'Tech'}</span>
                      </button>
                    </div>
                  </div>

                  {showTech && (
                    <div className="mt-2 space-y-1.5 rounded-[10px] border border-border bg-surface p-2.5 text-[11.5px]">
                      <p className="text-ink-secondary">
                        Tool:{' '}
                        <code className="rounded bg-surface-subtle px-1 py-0.5 font-mono text-[11px] text-ink">
                          {item.toolName}
                        </code>
                      </p>
                      {item.errorCode && (
                        <p className="text-ink-secondary">
                          Code:{' '}
                          <code className="rounded bg-surface-subtle px-1 py-0.5 font-mono text-[11px] text-ink">
                            {item.errorCode}
                          </code>
                        </p>
                      )}
                      {argPairs.length > 0 && (
                        <div className="space-y-0.5">
                          <p className="font-medium text-ink-muted">Inputs</p>
                          <p className="font-mono text-[11px] text-ink-secondary break-all">
                            {argPairs.map(([k, v]) => `${k}=${v}`).join(' · ')}
                          </p>
                        </div>
                      )}
                      {summaryPairs.length > 0 && (
                        <div className="space-y-0.5">
                          <p className="font-medium text-ink-muted">Summary</p>
                          <p className="font-mono text-[11px] text-ink-secondary break-all">
                            {summaryPairs.map(([k, v]) => `${k}=${v}`).join(' · ')}
                          </p>
                        </div>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          {rawTranscript && (
            <details className="border-t border-border/70 py-2 text-[11.5px] text-ink-muted">
              <summary className="cursor-pointer font-medium hover:text-ink">
                Verification record (includes IDs)
              </summary>
              <pre className="mt-1.5 overflow-x-auto rounded-[10px] border border-border bg-surface p-2.5 font-mono text-[10.5px] leading-relaxed whitespace-pre-wrap text-ink-secondary">
                {rawTranscript}
              </pre>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
