const inrFormatter = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

const inrFixedFormatter = new Intl.NumberFormat('en-IN', {
  style: 'currency',
  currency: 'INR',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/**
 * Parse a server-provided decimal monetary string into exact integer paise (BigInt)
 * so comparisons (e.g. > ₹2,000.00, budget boundary, fee sums) never suffer IEEE-754 drift.
 */
export function parseMoneyToPaise(value: string | number | null | undefined): bigint | null {
  if (value === null || value === undefined || value === '') return null;
  const raw = String(value).trim().replace(/,/g, '');
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(raw);
  if (!match) return null;
  const sign = match[1] === '-' ? -1n : 1n;
  const whole = BigInt(match[2] ?? '0');
  const fracRaw = (match[3] ?? '').padEnd(2, '0');
  // Preserve sub-paise inputs safely by rejecting non-zero digits beyond 2 decimals rather than rounding away ₹0.001.
  if (fracRaw.length > 2 && /[1-9]/.test(fracRaw.slice(2))) {
    return null;
  }
  const paise = whole * 100n + BigInt(fracRaw.slice(0, 2));
  return sign * paise;
}

export function formatPaise(paise: bigint, options?: { forceDecimals?: boolean }): string {
  const negative = paise < 0n;
  const abs = negative ? -paise : paise;
  const whole = abs / 100n;
  const frac = abs % 100n;
  const wholeFormatted = whole.toLocaleString('en-IN');
  const showDecimals = options?.forceDecimals || frac > 0n;
  const suffix = showDecimals ? `.${String(frac).padStart(2, '0')}` : '';
  return `${negative ? '-' : ''}₹${wholeFormatted}${suffix}`;
}

export function compareMoneyExact(
  a: string | number | null | undefined,
  b: string | number | null | undefined,
): number | null {
  const pa = parseMoneyToPaise(a);
  const pb = parseMoneyToPaise(b);
  if (pa === null || pb === null) return null;
  if (pa < pb) return -1;
  if (pa > pb) return 1;
  return 0;
}

export function sumMoneyPaise(values: (string | number | null | undefined)[]): bigint {
  let total = 0n;
  for (const val of values) {
    const p = parseMoneyToPaise(val);
    if (p !== null) total += p;
  }
  return total;
}

export function formatInr(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return 'No limit set';
  }
  const paise = parseMoneyToPaise(value);
  if (paise !== null) {
    return formatPaise(paise);
  }
  const num = typeof value === 'string' ? Number(value) : value;
  if (!Number.isFinite(num)) {
    return '—';
  }
  return inrFormatter.format(num);
}

export function formatInrExact(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const paise = parseMoneyToPaise(value);
  if (paise !== null) {
    return formatPaise(paise, { forceDecimals: true });
  }
  const num = typeof value === 'string' ? Number(value) : value;
  if (!Number.isFinite(num)) return '—';
  return inrFixedFormatter.format(num);
}

export function getTimeGreeting(date: Date = new Date()): string {
  const hour = date.getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

export function getUserInitials(name: string | null | undefined, email: string | null): string {
  const source = (name ?? '').trim();
  if (source.length > 0) {
    const parts = source.split(/\s+/).filter(Boolean);
    const first = parts[0]?.[0] ?? '';
    const last = parts.length > 1 ? (parts[parts.length - 1]?.[0] ?? '') : '';
    return (first + last).toUpperCase() || 'TG';
  }
  if (email && email.trim().length > 0) {
    return email.trim().slice(0, 1).toUpperCase();
  }
  return 'TG';
}

export function getFirstName(fullName: string | null | undefined): string | null {
  const cleaned = (fullName ?? '').trim();
  if (!cleaned) return null;
  return cleaned.split(/\s+/)[0] ?? null;
}

const PORTION_WORDS = [
  'zero',
  'one',
  'two',
  'three',
  'four',
  'five',
  'six',
  'seven',
  'eight',
  'nine',
  'ten',
];

export function formatQuantityWord(count: number, { capitalize = false } = {}): string {
  const raw = count >= 0 && count < PORTION_WORDS.length ? PORTION_WORDS[count]! : String(count);
  return capitalize ? raw.charAt(0).toUpperCase() + raw.slice(1) : raw;
}
