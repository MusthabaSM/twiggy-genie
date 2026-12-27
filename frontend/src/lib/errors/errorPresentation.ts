import { formatInr, formatQuantityWord } from '../formatting';

export type ErrorActionKind =
  | 'keep_current'
  | 'find_alternatives'
  | 'view_cart'
  | 'review_preferences'
  | 'refresh_cart'
  | 'retry_safely'
  | 'sign_in'
  | 'new_conversation';

export interface ErrorActionDescriptor {
  kind: ErrorActionKind;
  label: string;
}

export interface ErrorMetaInput {
  code?: string | null;
  message?: string | null;
  toolName?: string | null;
  details?: Record<string, unknown> | null;
  retryable?: boolean;
  isHistorical?: boolean;
  hasActiveCart?: boolean;
}

export interface PresentedError {
  category:
    | 'budget_exceeded'
    | 'diet_violation'
    | 'allergen_violation'
    | 'closed_restaurant'
    | 'restaurant_mismatch'
    | 'eta_exceeded'
    | 'unavailable'
    | 'empty_cart'
    | 'invalid_quantity'
    | 'stale_cart'
    | 'expired_approval'
    | 'auth_expired'
    | 'request_conflict'
    | 'rate_limited'
    | 'interrupted_stream'
    | 'uncertain_outcome'
    | 'service_unavailable';
  tone: 'warning' | 'danger' | 'info';
  title: string;
  summary: string;
  detailLine?: string;
  actions: ErrorActionDescriptor[];
  technicalCode: string;
  technicalDetails: [string, string][];
}

const BLOCKED_DETAIL_KEYS = new Set([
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

function readStr(details: Record<string, unknown>, key: string): string | null {
  const val = details[key];
  if (typeof val === 'string' && val.trim()) return val.trim();
  if (typeof val === 'number' && Number.isFinite(val)) return String(val);
  return null;
}

function readNum(details: Record<string, unknown>, key: string): number | null {
  const val = details[key];
  if (typeof val === 'number' && Number.isFinite(val)) return val;
  if (typeof val === 'string' && /^-?\d+(?:\.\d+)?$/.test(val.trim())) {
    const parsed = Number(val.trim());
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function stripSensitiveRecursive(value: unknown, depth = 0): unknown {
  if (value === null || value === undefined) return value;
  if (typeof value !== 'object') return value;
  if (depth > 5) return '[REDACTED]';
  if (Array.isArray(value)) {
    return value.slice(0, 12).map((item) => stripSensitiveRecursive(item, depth + 1));
  }
  const clean: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (BLOCKED_DETAIL_KEYS.has(k.toLowerCase())) continue;
    clean[k] = stripSensitiveRecursive(v, depth + 1);
  }
  return clean;
}

function buildSanitizedTechDetails(
  details: Record<string, unknown> | null | undefined,
  toolName?: string | null,
): [string, string][] {
  const rows: [string, string][] = [];
  if (toolName) rows.push(['tool', toolName]);
  if (!details) return rows;
  for (const [k, v] of Object.entries(details)) {
    if (BLOCKED_DETAIL_KEYS.has(k.toLowerCase())) continue;
    if (v === null || v === undefined || v === '') continue;
    const safeVal = stripSensitiveRecursive(v);
    const text =
      typeof safeVal === 'string' || typeof safeVal === 'number' || typeof safeVal === 'boolean'
        ? String(safeVal)
        : Array.isArray(safeVal)
          ? safeVal.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ')
          : JSON.stringify(safeVal);
    rows.push([k, text.length > 140 ? `${text.slice(0, 140)}…` : text]);
    if (rows.length >= 10) break;
  }
  return rows;
}

/**
 * Maps backend/tool/stream error codes to calm, customer-facing explanations and
 * genuinely functional actions. Never auto-raises budgets, weakens dietary rules,
 * or replays uncertain write operations.
 */
export function presentError(input: ErrorMetaInput): PresentedError {
  const code = (input.code ?? 'SERVICE_UNAVAILABLE').trim().toUpperCase();
  const details = input.details ?? {};
  const technicalDetails = buildSanitizedTechDetails(details, input.toolName);
  const actions: ErrorActionDescriptor[] = [];

  if (code === 'BUDGET_EXCEEDED') {
    const projected = readStr(details, 'projected_total');
    const budget = readStr(details, 'budget');
    const requestedBudget = readStr(details, 'requested_budget');
    const strictUnder = details.budget_strict_under === true;
    const overBy = readStr(details, 'over_by');
    const attemptedQty = readNum(details, 'attempted_quantity');
    const dishName = readStr(details, 'dish_name');
    const keptQty = readNum(details, 'preserved_quantity');
    const keptTotal = readStr(details, 'preserved_total');

    const budgetPhrase =
      requestedBudget && strictUnder
        ? `your request to stay under ${formatInr(requestedBudget)}`
        : requestedBudget
          ? `your ${formatInr(requestedBudget)} budget limit`
          : budget
            ? `your active budget of ${formatInr(budget)}`
            : 'your active budget';
    const overByClause =
      overBy && !(requestedBudget && strictUnder) ? ` by ${formatInr(overBy)}` : '';

    let summary = 'That change would put your cart above your active budget.';
    let detailLine: string | undefined;
    if (attemptedQty && projected && budget && keptQty) {
      const portions = attemptedQty === 1 ? 'portion' : 'portions';
      const keptPortions = keptQty === 1 ? 'portion' : 'portions';
      const dishClause = dishName ? ` of ${dishName}` : '';
      summary = `${formatQuantityWord(attemptedQty, { capitalize: true })} ${portions}${dishClause} would cost ${formatInr(projected)}, exceeding ${budgetPhrase}. I've kept ${formatQuantityWord(keptQty)} ${keptPortions} in your cart.`;
      detailLine = keptTotal
        ? `Current cart: ${keptQty} ${keptQty === 1 ? 'item' : 'items'} · ${formatInr(keptTotal)}.`
        : undefined;
    } else if (attemptedQty && dishName && projected && budget) {
      summary = `${formatQuantityWord(attemptedQty, { capitalize: true })} ${attemptedQty === 1 ? 'portion' : 'portions'} of ${dishName} would cost ${formatInr(projected)}, exceeding ${budgetPhrase}${overByClause}.`;
    } else if (projected && budget) {
      summary = `This would bring your total to ${formatInr(projected)}, exceeding ${budgetPhrase}${overByClause}.`;
    }

    if (!detailLine && keptQty && keptTotal) {
      detailLine = `Your cart was kept unchanged: ${keptQty} ${keptQty === 1 ? 'item' : 'items'} · ${formatInr(keptTotal)}.`;
    } else if (!detailLine && input.hasActiveCart) {
      detailLine = 'Your cart was kept unchanged.';
    }

    if (!input.isHistorical) {
      if (keptQty) {
        actions.push({ kind: 'keep_current', label: `Keep ${keptQty}` });
      }
      actions.push({ kind: 'find_alternatives', label: 'Find lower-priced options' });
      actions.push({ kind: 'view_cart', label: 'View cart' });
      actions.push({ kind: 'review_preferences', label: 'Review budget' });
    }
    return {
      category: 'budget_exceeded',
      tone: 'warning',
      title: 'Over your active budget',
      summary,
      detailLine,
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'DIET_VIOLATION') {
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Find matching dishes' });
      actions.push({ kind: 'review_preferences', label: 'Review preferences' });
    }
    return {
      category: 'diet_violation',
      tone: 'warning',
      title: 'Outside your dietary preference',
      summary: 'That dish does not match your saved dietary preference, so it was not added.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'ALLERGEN_VIOLATION') {
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Find options without it' });
      actions.push({ kind: 'review_preferences', label: 'Review preferences' });
    }
    return {
      category: 'allergen_violation',
      tone: 'danger',
      title: 'Lists an ingredient you avoid',
      summary:
        'That dish is tagged with an ingredient you chose to exclude, so your cart was kept unchanged.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'CLOSED_RESTAURANT') {
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Find open kitchens' });
    }
    return {
      category: 'closed_restaurant',
      tone: 'warning',
      title: 'Kitchen is currently closed',
      summary: 'This kitchen is not accepting orders right now, so nothing was added to your cart.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'CROSS_RESTAURANT_CART' || code === 'RESTAURANT_MISMATCH') {
    const curRest = readStr(details, 'restaurant_name');
    if (!input.isHistorical) {
      actions.push({ kind: 'view_cart', label: 'View current cart' });
      actions.push({ kind: 'find_alternatives', label: 'Show more from this kitchen' });
    }
    return {
      category: 'restaurant_mismatch',
      tone: 'warning',
      title: 'Your cart has items from another kitchen',
      summary: curRest
        ? `Orders can include dishes from one kitchen at a time. Your cart currently holds items from ${curRest}.`
        : 'Orders can include dishes from one kitchen at a time. Ask Genie before clearing your current cart to switch kitchens.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'ETA_EXCEEDED') {
    const eta = readNum(details, 'estimated_eta_minutes');
    const maxEta = readNum(details, 'max_eta_minutes');
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Find faster options' });
      actions.push({ kind: 'view_cart', label: 'View cart' });
    }
    return {
      category: 'eta_exceeded',
      tone: 'warning',
      title: 'Outside your delivery window',
      summary:
        eta && maxEta
          ? `Estimated delivery would take about ${eta} min, past your ${maxEta} min window.`
          : 'This change would push estimated delivery past your requested window.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'UNAVAILABLE' || code === 'DISH_UNAVAILABLE' || code === 'NOT_FOUND') {
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Find alternatives' });
    }
    return {
      category: 'unavailable',
      tone: 'warning',
      title: 'Item is unavailable',
      summary: 'That dish could not be ordered right now. Try browsing another option.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'EMPTY_CART') {
    if (!input.isHistorical) {
      actions.push({ kind: 'find_alternatives', label: 'Browse meal ideas' });
    }
    return {
      category: 'empty_cart',
      tone: 'info',
      title: 'Your cart is empty',
      summary: 'Add a dish to your cart before reviewing or placing an order.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'INVALID_QUANTITY') {
    if (!input.isHistorical) {
      actions.push({ kind: 'view_cart', label: 'View cart' });
    }
    return {
      category: 'invalid_quantity',
      tone: 'warning',
      title: 'Quantity not allowed',
      summary: 'Choose a smaller valid quantity to update your cart.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'CART_MODIFIED' || code === 'STALE_CART' || code === 'VERSION_CONFLICT') {
    if (!input.isHistorical) {
      actions.push({ kind: 'refresh_cart', label: 'Refresh cart' });
      actions.push({ kind: 'view_cart', label: 'View cart' });
    }
    return {
      category: 'stale_cart',
      tone: 'warning',
      title: 'Your cart changed',
      summary:
        'Your cart was updated elsewhere. Refresh to see the latest items and total before trying again.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (
    code === 'CONFIRMATION_EXPIRED' ||
    code === 'APPROVAL_EXPIRED' ||
    code === 'PREVIEW_EXPIRED'
  ) {
    if (!input.isHistorical) {
      actions.push({ kind: 'view_cart', label: 'Review cart' });
    }
    return {
      category: 'expired_approval',
      tone: 'warning',
      title: 'Order preview expired',
      summary: 'Your confirmation has expired. Request a fresh preview.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (
    code === 'CONFIRMATION_ALREADY_USED' ||
    code === 'APPROVAL_MISSING' ||
    code === 'APPROVAL_MISMATCH'
  ) {
    if (!input.isHistorical) {
      actions.push({ kind: 'view_cart', label: 'Review cart' });
    }
    return {
      category: 'expired_approval',
      tone: 'warning',
      title: 'Approval no longer active',
      summary:
        code === 'CONFIRMATION_ALREADY_USED'
          ? 'This order confirmation has already been used. Check your cart or orders before continuing.'
          : 'That preview is no longer active. Review your cart to request a fresh preview.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'PLACE_ORDER_AMBIGUOUS') {
    if (!input.isHistorical) {
      actions.push({ kind: 'refresh_cart', label: 'Check latest status' });
    }
    return {
      category: 'uncertain_outcome',
      tone: 'warning',
      title: 'Checking whether your order finished',
      summary:
        'We could not confirm whether your order was placed. Placement is paused to prevent duplicates while we check your cart and orders.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'UNAUTHENTICATED' || code === 'SESSION_EXPIRED') {
    actions.push({ kind: 'sign_in', label: 'Sign in again' });
    return {
      category: 'auth_expired',
      tone: 'danger',
      title: 'Your session ended',
      summary: 'Please sign in again to continue managing your cart and conversations.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (
    code === 'TURN_CONFLICT' ||
    code === 'REQUEST_IN_PROGRESS' ||
    code === 'REQUEST_ID_CONFLICT'
  ) {
    if (!input.isHistorical) {
      actions.push({ kind: 'refresh_cart', label: 'Check latest cart' });
    }
    return {
      category: 'request_conflict',
      tone: 'warning',
      title: 'Another update is in progress',
      summary:
        code === 'REQUEST_ID_CONFLICT'
          ? 'That message could not be matched to an earlier request. Send it as a new message.'
          : 'Your previous message is still finishing. Give it a moment before sending again.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'PROVIDER_RATE_LIMITED' || code === 'RATE_LIMITED' || code === 'QUOTA_EXCEEDED') {
    if (!input.isHistorical && input.retryable) {
      actions.push({ kind: 'retry_safely', label: 'Try again' });
    }
    return {
      category: 'rate_limited',
      tone: 'warning',
      title: 'Genie is momentarily busy',
      summary: 'Too many requests arrived at once. Wait a moment and try again.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (
    code === 'STREAM_INTERRUPTED' ||
    code === 'STREAM_TIMEOUT' ||
    code === 'STREAM_IDLE_TIMEOUT' ||
    code === 'STREAM_TOO_LARGE'
  ) {
    if (!input.isHistorical) {
      actions.push({ kind: 'refresh_cart', label: 'Refresh cart' });
    }
    return {
      category: 'interrupted_stream',
      tone: 'warning',
      title: 'Connection interrupted',
      summary:
        'The live response ended early. Check your cart and conversation before sending again — nothing is retried automatically.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'REQUEST_OUTCOME_UNCERTAIN' || code === 'CART_UPDATE_UNCERTAIN') {
    if (!input.isHistorical) {
      actions.push({ kind: 'refresh_cart', label: 'Refresh cart' });
    }
    return {
      category: 'uncertain_outcome',
      tone: 'warning',
      title: 'Checking whether that finished',
      summary:
        code === 'CART_UPDATE_UNCERTAIN'
          ? "We couldn't confirm whether that cart update finished. Refreshed your latest cart so you can verify before trying again."
          : 'We could not confirm whether your previous update completed. Review your cart before trying again.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'CANCELLATION_NOT_ELIGIBLE') {
    return {
      category: 'service_unavailable',
      tone: 'warning',
      title: 'Order can no longer be cancelled',
      summary: 'This order has already progressed past the cancellation window.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'ALREADY_CANCELLED') {
    return {
      category: 'service_unavailable',
      tone: 'warning',
      title: 'Order already cancelled',
      summary: 'This simulated order was already cancelled. No real payment was charged.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'ORDER_NOT_FOUND' || code === 'INVALID_ORDER_ID') {
    return {
      category: 'service_unavailable',
      tone: 'warning',
      title: 'Order not found',
      summary: "We couldn't find that order in your account. Check My orders to pick one.",
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'ADDRESS_REQUIRED') {
    if (!input.isHistorical) {
      actions.push({ kind: 'review_preferences', label: 'Add address' });
    }
    return {
      category: 'service_unavailable',
      tone: 'warning',
      title: 'Delivery address needed',
      summary:
        'Provide a delivery address or save one in Preferences before previewing your order.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (code === 'TOOL_STEP_LIMIT_EXCEEDED') {
    return {
      category: 'service_unavailable',
      tone: 'warning',
      title: 'Could not finish that step',
      summary:
        'That request was too ambiguous to complete safely. Please clarify whether you want to view, add, or search for a dish.',
      actions,
      technicalCode: code,
      technicalDetails,
    };
  }

  if (!input.isHistorical && input.retryable) {
    actions.push({ kind: 'retry_safely', label: 'Try again' });
  }
  if (!input.isHistorical && input.hasActiveCart) {
    actions.push({ kind: 'refresh_cart', label: 'Check cart' });
  }
  return {
    category: 'service_unavailable',
    tone: 'danger',
    title: 'Could not complete that step',
    summary: 'Something went wrong on our side while handling that request. Please try again.',
    actions,
    technicalCode: code,
    technicalDetails,
  };
}
