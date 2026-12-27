import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Clock, Search } from 'lucide-react';
import { apiRequest } from '../../lib/api/client';
import { formatInr } from '../../lib/formatting';
import type { SearchRestaurantItem } from '../../types/api';

const examples = {
  English: 'Find 2 veg dosa under ₹400 without peanuts',
  Hinglish: '2 veg dosa dikhao, ₹400 se kam, peanuts ke bina',
  Tanglish: '2 veg dosa kaattu, ₹400 kulla, peanuts illama',
} as const;

type Language = keyof typeof examples;
interface DiscoveryResult {
  period: string | null;
  search: { restaurants: SearchRestaurantItem[]; city: string; quantity: number };
}

export function DiscoveryPanel({ token, userId }: { token: string; userId: string }) {
  const [language, setLanguage] = useState<Language>('English');
  const [draft, setDraft] = useState<string>(examples.English);
  const [request, setRequest] = useState<{ craving: string | null; sequence: number } | null>(null);
  const next = useRef(0);
  const result = useQuery({
    queryKey: ['meal-discovery', userId, request],
    queryFn: ({ signal }) =>
      apiRequest<DiscoveryResult>('/api/discovery', {
        method: 'POST',
        token,
        signal,
        body: { craving: request?.craving ?? null },
      }),
    enabled: request !== null,
    retry: false,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
  const data = request ? result.data : undefined;
  const dishes = data?.search.restaurants
    .flatMap((shop) => shop.matching_dishes.map((dish) => ({ shop, dish })))
    .slice(0, 4);
  function run(craving: string | null) {
    next.current += 1;
    setRequest({ craving, sequence: next.current });
  }

  return (
    <section
      aria-label="Meal discovery"
      className="mt-4 w-full rounded-[16px] border border-border bg-surface px-3 py-3 text-left sm:px-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-ink">Discover meals</h2>
        <button
          type="button"
          onClick={() => run(null)}
          className="inline-flex min-h-10 items-center gap-1.5 rounded-xl bg-brand-50 px-3 text-xs font-semibold text-brand-800 hover:bg-brand-100"
        >
          <Clock size={15} aria-hidden="true" /> Suggestions for now · IST
        </button>
      </div>
      <form
        className="mt-2 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (draft.trim()) run(draft.trim());
        }}
      >
        <label className="grid gap-1 text-xs font-medium text-ink-secondary">
          Example language
          <select
            value={language}
            onChange={(event) => {
              const selected = event.target.value as Language;
              setLanguage(selected);
              setDraft(examples[selected]);
            }}
            className="min-h-10 rounded-lg border border-border bg-surface px-2 text-sm text-ink"
          >
            {Object.keys(examples).map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        <label className="grid min-w-[min(100%,13rem)] flex-1 gap-1 text-xs font-medium text-ink-secondary">
          Find a dish
          <input
            type="search"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={200}
            className="min-h-10 min-w-0 rounded-lg border border-border bg-surface px-2 text-sm text-ink"
          />
        </label>
        <button
          type="submit"
          disabled={!draft.trim()}
          className="inline-flex min-h-10 items-center gap-1.5 rounded-lg bg-brand-700 px-3 text-xs font-semibold text-white hover:bg-brand-800 disabled:opacity-50"
        >
          <Search size={15} aria-hidden="true" /> Find matches
        </button>
      </form>
      <div aria-live="polite" className="text-xs text-ink-secondary">
        {request && result.isFetching && <p className="mt-2">Checking the catalogue…</p>}
        {request && result.isError && <p className="mt-2">{result.error.message}</p>}
        {data && dishes && (
          <div className="mt-3">
            <p className="font-medium capitalize">
              {data.period ?? 'Search results'} in {data.search.city}
            </p>
            {dishes.length === 0 ? (
              <p className="mt-1">No open matches within your filters.</p>
            ) : (
              <ul className="mt-2 grid gap-2 sm:grid-cols-2">
                {dishes.map(({ shop, dish }) => (
                  <li
                    key={dish.id}
                    className="rounded-xl border border-border bg-surface-subtle p-2.5"
                  >
                    <p className="break-words font-semibold text-ink">{dish.name}</p>
                    <p className="break-words">{shop.name}</p>
                    <p className="mt-1 tabular-nums">
                      {formatInr(dish.estimated_total)} · {data.search.quantity}{' '}
                      {data.search.quantity === 1 ? 'portion' : 'portions'} · {dish.eta_minutes} min
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
