import {
  Clock,
  Flame,
  History,
  MessageSquare,
  Plus,
  ShieldAlert,
  Star,
  Store,
  Utensils,
} from 'lucide-react';
import { FoodCategoryArtwork } from '../../components/brand/FoodCategoryArtwork';
import { Button } from '../../components/ui/Button';
import { DietaryBadge } from '../../components/ui/Display';
import { cn } from '../../components/ui/cn';
import { formatInr, parseMoneyToPaise } from '../../lib/formatting';
import type { RecommendationAction } from '../../types/api';
type CardHandler = (action: RecommendationAction, displayText: string) => void;
import {
  ALLERGEN_OPTIONS,
  type DietType,
  type MenuDishItem,
  type MenuStructuredData,
  type SearchDishItem,
  type SearchRestaurantItem,
  type ToolStructuredData,
} from '../../types/api';

const allergenMap = new Map(ALLERGEN_OPTIONS.map((a) => [a.value, a.label]));

const BLOCKED_LABELS: Record<string, string> = {
  CLOSED_RESTAURANT: 'Closed now',
  DIET_VIOLATION: 'Outside your diet',
  ALLERGEN_VIOLATION: 'Lists excluded ingredient',
  BUDGET_EXCEEDED: 'Above active budget',
  UNAVAILABLE: 'Unavailable',
};

function normalizeDiet(vegType: string): DietType {
  if (vegType === 'egg') return 'eggetarian';
  if (vegType === 'nonveg') return 'nonveg';
  return 'veg';
}

export function PriceDisplay({
  price,
  estimatedTotal,
  quantity = 1,
}: {
  price: string;
  estimatedTotal?: string;
  quantity?: number;
}) {
  const showTotal = estimatedTotal && quantity > 1 && estimatedTotal !== price;
  return (
    <div className="shrink-0 text-right tabular-nums">
      <p className="text-[15.5px] font-bold whitespace-nowrap text-ink">{formatInr(price)}</p>
      {showTotal ? (
        <p className="text-[11px] font-medium whitespace-nowrap text-ink-muted">
          {quantity}× est. {formatInr(estimatedTotal)}
        </p>
      ) : (
        <p className="text-[11px] whitespace-nowrap text-ink-muted">All-inclusive</p>
      )}
    </div>
  );
}

export function SpiceIndicator({ level }: { level: number }) {
  if (level <= 0) {
    return (
      <span className="inline-flex items-center gap-1 rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] font-medium text-ink-muted">
        Mild (0)
      </span>
    );
  }
  return (
    <span
      aria-label={`Spice level ${level} out of 5`}
      className="inline-flex items-center gap-0.5 rounded-full bg-brand-50 px-2 py-0.5 text-[11px] font-semibold text-brand-800"
    >
      <Flame className="h-3 w-3 text-brand-600" aria-hidden="true" />
      <span>{level}/5</span>
    </span>
  );
}

export function DeliveryEstimate({ etaMinutes }: { etaMinutes: number | null }) {
  if (etaMinutes === null) {
    return <span className="text-[12px] text-ink-muted">ETA unavailable</span>;
  }
  return (
    <span className="inline-flex items-center gap-1 text-[12px] font-medium text-ink-secondary tabular-nums">
      <Clock className="h-3.5 w-3.5 text-ink-muted" aria-hidden="true" />
      <span>~{etaMinutes} min</span>
    </span>
  );
}

export function AllergenInformation({ allergens }: { allergens: string[] }) {
  if (!allergens || allergens.length === 0) {
    return <span className="text-[11.5px] text-ink-muted">No listed allergens</span>;
  }
  const labels = allergens.map((code) => allergenMap.get(code as never) ?? code).join(', ');
  return (
    <span className="inline-flex items-center gap-1 text-[11.5px] font-medium text-warning">
      <ShieldAlert className="h-3 w-3 shrink-0" aria-hidden="true" />
      <span>Contains: {labels}</span>
    </span>
  );
}

export interface DishHighlight {
  kind: 'fastest' | 'top_rated' | 'lowest_price';
  label: string;
}

function parseRatingScaled(raw: string): number | null {
  const num = Number(raw);
  return Number.isFinite(num) ? Math.round(num * 100) : null;
}

function computeEvidenceBadges(
  dishes: { id: string; etaMinutes: number | null; rating: string; price: string }[],
  { isBounded }: { isBounded: boolean },
): Map<string, DishHighlight[]> {
  const map = new Map<string, DishHighlight[]>();
  if (dishes.length < 2) return map;

  const pushBadge = (id: string, badge: DishHighlight) => {
    const existing = map.get(id) ?? [];
    // Cap at 2 badges per dish so metadata stays calm and readable.
    if (existing.length < 2) {
      existing.push(badge);
      map.set(id, existing);
    }
  };

  const suffix = isBounded ? ' here' : '';

  // Fastest delivery (minimum etaMinutes)
  const withEta = dishes.filter(
    (d) => typeof d.etaMinutes === 'number' && Number.isFinite(d.etaMinutes),
  );
  if (withEta.length >= 2) {
    const minEta = Math.min(...withEta.map((d) => d.etaMinutes!));
    const tied = withEta.filter((d) => d.etaMinutes === minEta);
    if (tied.length < withEta.length && tied.length <= 2) {
      for (const d of tied) {
        pushBadge(d.id, {
          kind: 'fastest',
          label: tied.length === 1 ? `Fastest delivery${suffix}` : `Tied fastest${suffix}`,
        });
      }
    }
  }

  // Highest dish rating (exact scaled decimal comparison)
  const withRating = dishes
    .map((d) => ({ id: d.id, score: parseRatingScaled(d.rating) }))
    .filter((d): d is { id: string; score: number } => d.score !== null);
  if (withRating.length >= 2) {
    const maxScore = Math.max(...withRating.map((d) => d.score));
    const tied = withRating.filter((d) => d.score === maxScore);
    if (tied.length < withRating.length && tied.length <= 2) {
      for (const d of tied) {
        pushBadge(d.id, {
          kind: 'top_rated',
          label: tied.length === 1 ? `Highest dish rating${suffix}` : `Tied top rated${suffix}`,
        });
      }
    }
  }

  // Lowest price (exact integer paise comparison)
  const withPrice = dishes
    .map((d) => ({ id: d.id, paise: parseMoneyToPaise(d.price) }))
    .filter((d): d is { id: string; paise: bigint } => d.paise !== null);
  if (withPrice.length >= 2) {
    let minPaise = withPrice[0]!.paise;
    for (const row of withPrice) {
      if (row.paise < minPaise) minPaise = row.paise;
    }
    const tied = withPrice.filter((d) => d.paise === minPaise);
    if (tied.length < withPrice.length && tied.length <= 2) {
      for (const d of tied) {
        pushBadge(d.id, {
          kind: 'lowest_price',
          label: tied.length === 1 ? `Lowest price${suffix}` : `Tied lowest${suffix}`,
        });
      }
    }
  }

  return map;
}

function HighlightBadgeList({ badges }: { badges?: DishHighlight[] }) {
  if (!badges || badges.length === 0) return null;
  return (
    <div className="mb-1.5 flex flex-wrap gap-1.5">
      {badges.map((badge) => (
        <span
          key={badge.kind}
          className={cn(
            'inline-flex items-center rounded-full border px-2 py-0.5 text-[10.5px] font-semibold',
            badge.kind === 'fastest'
              ? 'border-brand-200 bg-brand-50 text-brand-800'
              : badge.kind === 'top_rated'
                ? 'border-amber-200 bg-warning-soft text-warning'
                : 'border-emerald-200 bg-success-soft text-success',
          )}
        >
          {badge.label}
        </span>
      ))}
    </div>
  );
}

function DishRowContent({
  dishId,
  name,
  price,
  estimatedTotal,
  quantity = 1,
  rating,
  restaurantId,
  restaurantName,
  restaurantCuisine,
  restaurantRating,
  isOpen = true,
  showRestaurantHeader = false,
  vegType,
  jainFriendly,
  spiceLevel,
  allergens,
  etaMinutes,
  isAvailable = true,
  blockedReasons = [],
  badges,
  onSendMessage,
  disabled = false,
}: {
  dishId: string;
  name: string;
  price: string;
  estimatedTotal?: string;
  quantity?: number;
  rating: string;
  restaurantId: string;
  restaurantName: string;
  restaurantCuisine?: string | null;
  restaurantRating?: string;
  isOpen?: boolean;
  showRestaurantHeader?: boolean;
  vegType: string;
  jainFriendly: boolean;
  spiceLevel: number;
  allergens: string[];
  etaMinutes: number | null;
  isAvailable?: boolean;
  blockedReasons?: string[];
  badges?: DishHighlight[];
  onSendMessage: CardHandler;
  disabled?: boolean;
}) {
  const blockedText =
    blockedReasons.length > 0
      ? blockedReasons.map((r) => BLOCKED_LABELS[r] ?? 'Unavailable').join(', ')
      : !isAvailable
        ? 'Unavailable'
        : null;
  const canAdd = isAvailable && blockedReasons.length === 0;

  return (
    <div data-dish-id={dishId} className="space-y-2.5">
      <HighlightBadgeList badges={badges} />
      <div className="flex gap-3 sm:gap-3.5">
        <FoodCategoryArtwork
          dishName={name}
          cuisine={restaurantCuisine}
          className="h-[68px] w-[68px] sm:h-[76px] sm:w-[76px]"
        />
        <div className="min-w-0 flex-1">
          {/* Top line: dish name + exact price */}
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <h4 className="text-[14.5px] font-semibold leading-snug text-ink break-words">
                {name}
              </h4>
              {showRestaurantHeader && (
                <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[12px] text-ink-secondary">
                  <Store className="h-3 w-3 shrink-0 text-brand-500" aria-hidden="true" />
                  <span className="font-medium text-ink">{restaurantName}</span>
                  {restaurantCuisine && (
                    <>
                      <span aria-hidden="true">·</span>
                      <span>{restaurantCuisine}</span>
                    </>
                  )}
                  {!isOpen && (
                    <span className="rounded-full bg-danger-soft px-1.5 py-0.5 text-[10.5px] font-semibold text-danger">
                      Closed
                    </span>
                  )}
                </p>
              )}
            </div>
            <PriceDisplay price={price} estimatedTotal={estimatedTotal} quantity={quantity} />
          </div>

          {/* Attributes: dietary badge, spice, separated dish vs restaurant rating, ETA */}
          <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[11.5px]">
            <DietaryBadge diet={normalizeDiet(vegType)} compact />
            {jainFriendly && <DietaryBadge diet="jain" compact />}
            <SpiceIndicator level={spiceLevel} />
            <DeliveryEstimate etaMinutes={etaMinutes} />
            <span
              className="inline-flex items-center gap-1 font-medium text-ink-secondary tabular-nums"
              title="Dish rating"
            >
              <Star className="h-3 w-3 fill-amber-400 text-amber-500" aria-hidden="true" />
              <span>{rating} dish</span>
            </span>
            {showRestaurantHeader && restaurantRating && (
              <span
                className="inline-flex items-center gap-1 text-ink-muted tabular-nums"
                title="Kitchen rating"
              >
                <span>· {restaurantRating} kitchen</span>
              </span>
            )}
          </div>

          {/* Allergens */}
          <div className="mt-1">
            <AllergenInformation allergens={allergens} />
          </div>
        </div>
      </div>

      {/* Full-width action row on mobile (aligned with content on sm+) so all controls stay compact */}
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1 sm:pl-[90px]">
        <Button
          size="sm"
          disabled={disabled || !canAdd}
          leftIcon={<Plus className="h-3.5 w-3.5" aria-hidden="true" />}
          onClick={() =>
            onSendMessage(
              { operation: 'add_one', dish_id: dishId, restaurant_id: restaurantId },
              `Add ${name} from ${restaurantName}`,
            )
          }
          title={!canAdd && blockedText ? blockedText : undefined}
        >
          {canAdd ? 'Add' : (blockedText ?? 'Unavailable')}
        </Button>
        <div className="flex items-center gap-0.5 text-[12px]">
          {showRestaurantHeader && (
            <button
              type="button"
              disabled={disabled}
              onClick={() =>
                onSendMessage(
                  { operation: 'menu', restaurant_id: restaurantId },
                  `Show the menu for ${restaurantName}`,
                )
              }
              className="inline-flex h-8 cursor-pointer items-center gap-1 whitespace-nowrap rounded-[9px] px-2 font-medium text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
            >
              <Utensils className="h-3 w-3" aria-hidden="true" />
              Menu
            </button>
          )}
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              onSendMessage(
                { operation: 'details', dish_id: dishId, restaurant_id: restaurantId },
                `Tell me about ${name} from ${restaurantName}`,
              )
            }
            className="inline-flex h-8 cursor-pointer items-center gap-1 whitespace-nowrap rounded-[9px] px-2 font-medium text-ink-secondary transition-colors hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
          >
            <MessageSquare className="h-3 w-3" aria-hidden="true" />
            Ask
          </button>
          <button
            type="button"
            disabled={disabled}
            onClick={() =>
              onSendMessage(
                { operation: 'alternatives', dish_id: dishId, restaurant_id: restaurantId },
                `Show compatible alternatives to ${name}`,
              )
            }
            className="inline-flex h-8 cursor-pointer items-center whitespace-nowrap rounded-[9px] px-2 font-medium text-ink-muted transition-colors hover:bg-surface-subtle hover:text-ink disabled:opacity-50"
          >
            Alternatives
          </button>
        </div>
      </div>
    </div>
  );
}

/**
 * Single-dish restaurants flatten into ONE clean card (zero nested borders);
 * multi-dish restaurants group dishes neatly inside a single kitchen card with hairlines.
 */
export function RestaurantCard({
  restaurant,
  quantity = 1,
  badgesByDish,
  onSendMessage,
  disabled = false,
}: {
  restaurant: SearchRestaurantItem;
  quantity?: number;
  badgesByDish?: Map<string, DishHighlight[]>;
  onSendMessage: CardHandler;
  disabled?: boolean;
}) {
  if (restaurant.matching_dishes.length === 1) {
    const dish = restaurant.matching_dishes[0]!;
    return (
      <article
        data-restaurant-id={restaurant.id}
        className={cn(
          'rounded-[16px] border bg-surface p-3.5 transition-colors sm:p-4',
          restaurant.is_open ? 'border-border hover:border-brand-200' : 'border-border opacity-85',
        )}
      >
        <DishRowContent
          dishId={dish.id}
          name={dish.name}
          price={dish.price}
          estimatedTotal={dish.estimated_total}
          quantity={quantity}
          rating={dish.rating}
          restaurantId={restaurant.id}
          restaurantName={restaurant.name}
          restaurantCuisine={restaurant.cuisine}
          restaurantRating={restaurant.rating}
          isOpen={restaurant.is_open}
          showRestaurantHeader
          vegType={dish.veg_type}
          jainFriendly={dish.jain_friendly}
          spiceLevel={dish.spice_level}
          allergens={dish.allergens}
          etaMinutes={dish.eta_minutes}
          isAvailable={restaurant.is_open}
          blockedReasons={restaurant.is_open ? [] : ['CLOSED_RESTAURANT']}
          badges={badgesByDish?.get(dish.id)}
          onSendMessage={onSendMessage}
          disabled={disabled}
        />
      </article>
    );
  }

  return (
    <section
      data-restaurant-id={restaurant.id}
      className="rounded-[16px] border border-border bg-surface p-3.5 sm:p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border/70 pb-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="flex items-center gap-1.5 text-[15px] font-bold text-ink">
              <Store className="h-4 w-4 shrink-0 text-brand-500" aria-hidden="true" />
              <span className="break-words">{restaurant.name}</span>
            </h3>
            <span
              className={cn(
                'rounded-full px-2 py-0.5 text-[11px] font-semibold',
                restaurant.is_open ? 'bg-success-soft text-success' : 'bg-danger-soft text-danger',
              )}
            >
              {restaurant.is_open ? 'Open' : 'Closed'}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-ink-secondary">
            <span>{restaurant.cuisine}</span>
            <span aria-hidden="true">·</span>
            <span
              className="inline-flex items-center gap-1 font-medium tabular-nums"
              title="Kitchen rating"
            >
              <Star className="h-3 w-3 fill-amber-400 text-amber-500" aria-hidden="true" />
              <span>{restaurant.rating} kitchen</span>
            </span>
            <span aria-hidden="true">·</span>
            <DeliveryEstimate etaMinutes={restaurant.eta_minutes} />
          </div>
        </div>
        <Button
          size="sm"
          variant="secondary"
          disabled={disabled}
          leftIcon={<Utensils className="h-3.5 w-3.5" aria-hidden="true" />}
          onClick={() =>
            onSendMessage(
              { operation: 'menu', restaurant_id: restaurant.id },
              `Show the menu for ${restaurant.name}`,
            )
          }
        >
          View menu
        </Button>
      </div>

      <div className="mt-3 divide-y divide-border/70">
        {restaurant.matching_dishes.map((dish: SearchDishItem, idx) => (
          <div key={dish.id} className={cn(idx > 0 ? 'pt-3' : '', 'pb-3 last:pb-0')}>
            <DishRowContent
              dishId={dish.id}
              name={dish.name}
              price={dish.price}
              estimatedTotal={dish.estimated_total}
              quantity={quantity}
              rating={dish.rating}
              restaurantId={restaurant.id}
              restaurantName={restaurant.name}
              restaurantCuisine={restaurant.cuisine}
              isOpen={restaurant.is_open}
              vegType={dish.veg_type}
              jainFriendly={dish.jain_friendly}
              spiceLevel={dish.spice_level}
              allergens={dish.allergens}
              etaMinutes={dish.eta_minutes}
              isAvailable={restaurant.is_open}
              blockedReasons={restaurant.is_open ? [] : ['CLOSED_RESTAURANT']}
              badges={badgesByDish?.get(dish.id)}
              onSendMessage={onSendMessage}
              disabled={disabled}
            />
          </div>
        ))}
      </div>
    </section>
  );
}

function SearchResultsView({
  data,
  onSendMessage,
  disabled,
  isHistorical,
}: {
  data: ToolStructuredData & { kind: 'search_results' };
  onSendMessage: CardHandler;
  disabled?: boolean;
  isHistorical?: boolean;
}) {
  if (data.restaurants.length === 0) {
    return (
      <div className="rounded-[14px] border border-dashed border-border-strong bg-surface-subtle/50 px-4 py-3.5 text-[13.5px] text-ink-secondary">
        No matching dishes found for your current filters. Try adjusting your budget, spice level,
        or delivery window.
      </div>
    );
  }
  const allVisibleDishes = data.restaurants.flatMap((r) =>
    r.matching_dishes.map((d) => ({
      id: d.id,
      etaMinutes: d.eta_minutes,
      rating: d.rating,
      price: d.price,
    })),
  );
  const isBounded =
    data.has_more ||
    data.restaurants.length < data.total ||
    data.restaurants.some((r) => r.matching_dish_count > r.matching_dishes.length);
  const badgesByDish = computeEvidenceBadges(allVisibleDishes, { isBounded });

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11.5px] text-ink-muted">
        <span className="flex flex-wrap items-center gap-1.5">
          {isHistorical && (
            <span className="inline-flex items-center gap-1 rounded-full bg-surface-subtle px-2 py-0.5 font-medium text-ink-secondary">
              <History className="h-3 w-3" aria-hidden="true" />
              Saved result
            </span>
          )}
          <span>
            {data.restaurants.length} of {data.total} kitchen{data.total === 1 ? '' : 's'}
            {data.effective_budget ? ` · Budget up to ${formatInr(data.effective_budget)}` : ''}
          </span>
        </span>
        <span>
          {isHistorical
            ? 'Prices re-checked when you add'
            : 'Representative illustrations, not kitchen photos'}
        </span>
      </div>
      {data.restaurants.map((restaurant) => (
        <RestaurantCard
          key={restaurant.id}
          restaurant={restaurant}
          quantity={data.quantity}
          badgesByDish={badgesByDish}
          onSendMessage={onSendMessage}
          disabled={disabled}
        />
      ))}
    </div>
  );
}

function MenuResultsView({
  data,
  onSendMessage,
  disabled,
  isHistorical,
}: {
  data: MenuStructuredData;
  onSendMessage: CardHandler;
  disabled?: boolean;
  isHistorical?: boolean;
}) {
  const { restaurant } = data;
  return (
    <section
      data-restaurant-id={restaurant.id}
      className="space-y-3 rounded-[16px] border border-border bg-surface p-3.5 sm:p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/70 pb-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[15px] font-bold text-ink">{restaurant.name} menu</h3>
            <span
              className={cn(
                'rounded-full px-2 py-0.5 text-[11px] font-semibold',
                restaurant.is_open ? 'bg-success-soft text-success' : 'bg-danger-soft text-danger',
              )}
            >
              {restaurant.is_open ? 'Open' : 'Closed'}
            </span>
            {isHistorical && (
              <span className="inline-flex items-center gap-1 rounded-full bg-surface-subtle px-2 py-0.5 text-[10.5px] font-medium text-ink-secondary">
                <History className="h-3 w-3" aria-hidden="true" />
                Saved result
              </span>
            )}
          </div>
          <p className="mt-0.5 text-[12px] text-ink-secondary">
            {restaurant.cuisine} · {restaurant.rating} kitchen rating · {restaurant.open_hours}
          </p>
        </div>
        <span className="text-[11px] text-ink-muted">Representative illustrations</span>
      </div>

      <div className="divide-y divide-border/70">
        {data.items.map((item: MenuDishItem, idx) => (
          <div key={item.dish_id} className={cn(idx > 0 ? 'pt-3' : '', 'pb-3 last:pb-0')}>
            <DishRowContent
              dishId={item.dish_id}
              name={item.name}
              price={item.price}
              rating={item.rating}
              restaurantId={restaurant.id}
              restaurantName={restaurant.name}
              restaurantCuisine={restaurant.cuisine}
              isOpen={restaurant.is_open}
              vegType={item.veg_type}
              jainFriendly={item.jain_friendly}
              spiceLevel={item.spice_level}
              allergens={item.allergens}
              etaMinutes={item.eta_minutes}
              isAvailable={restaurant.is_open && item.compatible_with_profile}
              blockedReasons={item.blocked_reasons}
              onSendMessage={onSendMessage}
              disabled={disabled}
            />
          </div>
        ))}
      </div>
    </section>
  );
}

export function RecommendationList({
  dataList,
  onSendMessage,
  disabled = false,
  isHistorical = false,
}: {
  dataList: ToolStructuredData[];
  onSendMessage: CardHandler;
  disabled?: boolean;
  isHistorical?: boolean;
}) {
  if (dataList.length === 0) return null;
  let lastSearchIdx = -1;
  for (let i = 0; i < dataList.length; i += 1) {
    if (dataList[i]?.kind === 'search_results') lastSearchIdx = i;
  }
  const visibleEntries = dataList.filter(
    (entry, idx) => entry.kind !== 'search_results' || idx === lastSearchIdx,
  );
  return (
    <div className="mt-2.5 space-y-3">
      {visibleEntries.map((entry, idx) =>
        entry.kind === 'search_results' ? (
          <SearchResultsView
            key={`search-${idx}-${entry.city}`}
            data={entry}
            onSendMessage={onSendMessage}
            disabled={disabled}
            isHistorical={isHistorical}
          />
        ) : (
          <MenuResultsView
            key={`menu-${idx}-${entry.restaurant.id}`}
            data={entry}
            onSendMessage={onSendMessage}
            disabled={disabled}
            isHistorical={isHistorical}
          />
        ),
      )}
    </div>
  );
}
