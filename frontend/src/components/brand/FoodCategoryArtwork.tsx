/**
 * Original representative food-category SVG artwork.
 * Uses generic dish/cuisine keyword matching only — never hardcoded dataset IDs.
 * Always clearly labeled as representative artwork, never real restaurant photography.
 */
export type FoodVisualCategory =
  | 'dosa'
  | 'paneer'
  | 'biryani'
  | 'chole'
  | 'south_indian'
  | 'north_indian'
  | 'pizza'
  | 'dessert'
  | 'default';

function classifyFoodCategory(
  dishName?: string | null,
  cuisine?: string | null,
): FoodVisualCategory {
  const text = `${dishName ?? ''} ${cuisine ?? ''}`.toLowerCase();
  if (/\b(?:dosa|uttapam|idli|vada|appam|pongal|sambar)\b/.test(text)) {
    return /\b(?:dosa|uttapam)\b/.test(text) ? 'dosa' : 'south_indian';
  }
  if (/\b(?:biryani|pulao|pulav|khichdi|fried rice)\b/.test(text)) return 'biryani';
  if (/\b(?:chole|chana|bhature|rajma|kulcha)\b/.test(text)) return 'chole';
  if (/\b(?:paneer|tikka|kadai|makhani|palak|masala|curry)\b/.test(text)) {
    return /\b(?:paneer)\b/.test(text) ? 'paneer' : 'north_indian';
  }
  if (/\b(?:pizza|margherita|calzone|flatbread|italian)\b/.test(text)) return 'pizza';
  if (
    /\b(?:gulab|jamun|halwa|kheer|cake|brownie|ice cream|dessert|sweet|payasam|laddu)\b/.test(text)
  ) {
    return 'dessert';
  }
  if (/south indian|tamil|kerala|andhra|udupi|chettinad/.test(text)) return 'south_indian';
  if (/north indian|punjabi|mughlai|tandoor/.test(text)) return 'north_indian';
  return 'default';
}

const CATEGORY_META: Record<
  FoodVisualCategory,
  { label: string; bg: string; accent: string; ring: string }
> = {
  dosa: { label: 'Dosa', bg: '#FFF4E8', accent: '#C2360C', ring: '#F4CEAD' },
  paneer: { label: 'Paneer dish', bg: '#FFF0E6', accent: '#B4440E', ring: '#F3C7AE' },
  biryani: { label: 'Biryani & rice', bg: '#FEF6E3', accent: '#A14B06', ring: '#EED6A0' },
  chole: { label: 'Chole & breads', bg: '#FBF1E6', accent: '#9A3412', ring: '#E8C5A2' },
  south_indian: { label: 'South Indian', bg: '#EEF8F1', accent: '#15803D', ring: '#BFE2C9' },
  north_indian: { label: 'North Indian', bg: '#FFF2EB', accent: '#C2360C', ring: '#F3C4AE' },
  pizza: { label: 'Pizza', bg: '#FDF2F0', accent: '#B91C1C', ring: '#EFC2BD' },
  dessert: { label: 'Dessert', bg: '#FDF5F0', accent: '#9A2C0C', ring: '#ECC7B4' },
  default: { label: 'Kitchen dish', bg: '#F7F3EC', accent: '#78716C', ring: '#E4DCCE' },
};

export function FoodCategoryArtwork({
  dishName,
  cuisine,
  className = 'h-16 w-16',
}: {
  dishName?: string | null;
  cuisine?: string | null;
  className?: string;
}) {
  const category = classifyFoodCategory(dishName, cuisine);
  const meta = CATEGORY_META[category];

  return (
    <div
      title={`Representative ${meta.label.toLowerCase()} illustration`}
      aria-hidden="true"
      className={`relative shrink-0 overflow-hidden rounded-[12px] border ${className}`}
      style={{ backgroundColor: meta.bg, borderColor: meta.ring }}
    >
      <svg viewBox="0 0 64 64" fill="none" className="h-full w-full">
        {category === 'dosa' && (
          <>
            <ellipse
              cx="32"
              cy="40"
              rx="22"
              ry="12"
              fill="#FFFFFF"
              stroke={meta.ring}
              strokeWidth="2"
            />
            <path
              d="M16 40 44 21c3-2 7 2 5 5L24 46c-4 2-10-3-8-6Z"
              fill="#E8A95A"
              stroke="#9A3412"
              strokeWidth="1.6"
            />
            <circle cx="19" cy="31" r="4.5" fill="#FFFFFF" stroke="#15803D" strokeWidth="1.4" />
            <circle cx="43" cy="42" r="4" fill="#FFE4D6" stroke="#C2360C" strokeWidth="1.4" />
          </>
        )}
        {category === 'paneer' && (
          <>
            <path
              d="M12 31h40c0 12-8.5 20-20 20S12 43 12 31Z"
              fill="#E47A3C"
              stroke="#9A2C0C"
              strokeWidth="1.8"
            />
            <ellipse
              cx="32"
              cy="31"
              rx="20"
              ry="7"
              fill="#D95724"
              stroke="#9A2C0C"
              strokeWidth="1.6"
            />
            <rect x="22" y="27" width="7" height="6" rx="1.5" fill="#FFFDF8" />
            <rect x="33" y="26" width="7" height="6" rx="1.5" fill="#FFFDF8" />
            <rect x="28" y="31" width="6" height="5" rx="1.2" fill="#FFF7EB" />
            <path d="M36 23c3-4 7-4 9-2-2 4-5 5-9 2Z" fill="#15803D" />
          </>
        )}
        {category === 'biryani' && (
          <>
            <path
              d="M13 33h38c0 11-8 18-19 18s-19-7-19-18Z"
              fill="#FFFFFF"
              stroke="#A14B06"
              strokeWidth="1.8"
            />
            <path d="M17 32c2-9 28-9 30 0H17Z" fill="#F6C868" stroke="#A14B06" strokeWidth="1.4" />
            <path
              d="M24 27h4M32 25h5M39 29h3M22 30h3"
              stroke="#C2360C"
              strokeWidth="1.8"
              strokeLinecap="round"
            />
            <path
              d="M27 16c0 3 2 4 2 6M34 15c0 3 2 4 2 6"
              stroke="#D97706"
              strokeWidth="1.6"
              strokeLinecap="round"
            />
          </>
        )}
        {category === 'chole' && (
          <>
            <ellipse
              cx="26"
              cy="34"
              rx="14"
              ry="11"
              fill="#F6D198"
              stroke="#9A3412"
              strokeWidth="1.6"
            />
            <circle cx="43" cy="39" r="9.5" fill="#A4431D" stroke="#7C2D12" strokeWidth="1.5" />
            <circle cx="40" cy="38" r="1.8" fill="#EAB308" />
            <circle cx="45" cy="36" r="1.8" fill="#EAB308" />
            <circle cx="44" cy="42" r="1.8" fill="#EAB308" />
          </>
        )}
        {category === 'south_indian' && (
          <>
            <ellipse
              cx="32"
              cy="35"
              rx="22"
              ry="15"
              fill="#FFFFFF"
              stroke="#15803D"
              strokeWidth="1.8"
            />
            <circle cx="24" cy="34" r="6" fill="#FAF9F6" stroke="#A8A29E" strokeWidth="1.4" />
            <circle cx="38" cy="32" r="6" fill="#FAF9F6" stroke="#A8A29E" strokeWidth="1.4" />
            <circle cx="34" cy="42" r="4.5" fill="#FDE68A" stroke="#A14B06" strokeWidth="1.3" />
            <circle cx="45" cy="40" r="3.5" fill="#FFE4D6" stroke="#C2360C" strokeWidth="1.3" />
          </>
        )}
        {category === 'north_indian' && (
          <>
            <path
              d="M12 31h40c0 12-8.5 20-20 20S12 43 12 31Z"
              fill="#FFFFFF"
              stroke="#C2360C"
              strokeWidth="1.8"
            />
            <ellipse
              cx="32"
              cy="31"
              rx="20"
              ry="6.5"
              fill="#E06D37"
              stroke="#9A2C0C"
              strokeWidth="1.5"
            />
            <path
              d="M24 31c4-2 12-2 16 0"
              stroke="#FFF4E8"
              strokeWidth="1.6"
              strokeLinecap="round"
            />
            <path
              d="M30 16c0 3 2 4 2 6M37 17c0 2.5 2 3.5 2 5"
              stroke="#F4511E"
              strokeWidth="1.6"
              strokeLinecap="round"
            />
          </>
        )}
        {category === 'pizza' && (
          <>
            <circle cx="32" cy="32" r="19" fill="#F7C97E" stroke="#9A3412" strokeWidth="1.8" />
            <circle cx="32" cy="32" r="14.5" fill="#E05237" />
            <circle cx="27" cy="27" r="3" fill="#FFFDF8" />
            <circle cx="38" cy="30" r="2.8" fill="#FFFDF8" />
            <circle cx="30" cy="38" r="2.8" fill="#FFFDF8" />
            <path d="M36 37c2-2 4-2 5 0-2 2-4 2-5 0Z" fill="#15803D" />
          </>
        )}
        {category === 'dessert' && (
          <>
            <path
              d="M15 35h34c-1 10-7.5 16-17 16s-16-6-17-16Z"
              fill="#FFFFFF"
              stroke="#9A2C0C"
              strokeWidth="1.8"
            />
            <circle cx="26" cy="32" r="6" fill="#A14B06" />
            <circle cx="38" cy="32" r="6" fill="#8C3D05" />
            <circle cx="32" cy="25" r="5.5" fill="#B45309" />
            <path
              d="M29 22c1.5-1 3-1 4 0"
              stroke="#FDE68A"
              strokeWidth="1.4"
              strokeLinecap="round"
            />
          </>
        )}
        {category === 'default' && (
          <>
            <ellipse cx="32" cy="48" rx="18" ry="4" fill="#E7E0D4" />
            <path
              d="M13 31h38c0 10-7 17-19 17S13 41 13 31Z"
              fill="#FFFFFF"
              stroke="#57534E"
              strokeWidth="1.8"
            />
            <rect
              x="11"
              y="28"
              width="42"
              height="5"
              rx="2.5"
              fill="#FAF9F6"
              stroke="#57534E"
              strokeWidth="1.6"
            />
            <path
              d="M26 22c0-3 2-4 2-6M34 21c0-3 2-4 2-6"
              stroke="#F4511E"
              strokeWidth="1.6"
              strokeLinecap="round"
            />
          </>
        )}
      </svg>
    </div>
  );
}
