# Twiggy Genie — Design System (Phase 5D.1)

**Source of Truth:** [`frontend/src/styles/tokens.css`](../frontend/src/styles/tokens.css)  
**Visual Character:** Warm, contemporary, food-focused, calm, and trustworthy — avoiding purple AI gradients, neon accents, excessive glassmorphism, and generic admin-dashboard chrome.

---

## 1. Brand Identity & Original SVG Assets

- **Wordmark:** **Twiggy** (`font-bold`, `#1C1917`) **Genie** (`font-medium`, `#C2360C`).
- **Logo Mark (`TwiggyLogoMark` & `public/favicon.svg`):** Rounded vermilion tile (`#F4511E`) holding an organic culinary leaf silhouette in crisp white with a negative-space four-point genie sparkle (`#C2360C`), legible down to `16px`.
- **Illustrations (100% original inline SVGs, zero third-party stock photos):**
  - `EmptyCartIllustration` — warm ceramic bowl with subtle aroma wisps and fresh basil leaf.
  - `AuthHeroArtwork` — editorial warm dining mat (`#FFF9F2`), arched saffron backdrop, botanical sprigs, spice bowl, and conversation spark bubble.

---

## 2. Colour Tokens & WCAG Contrast

| Token | Hex | Usage | Contrast Note |
|---|---|---|---|
| `--color-brand-500` | `#F4511E` | Logo tile, focus ring, icon accents | Decorative / large UI |
| `--color-brand-600` | `#D94012` | Active selection borders & hover accents | Strong accent |
| `--color-brand-700` | `#C2360C` | Primary button fill, `Genie` wordmark text | **`> 5.3:1` with `#FFFFFF`** (WCAG AA+) |
| `--color-brand-800` | `#9A2C0C` | Primary hover fill, badge text on `--color-brand-50` | High contrast |
| `--color-canvas` | `#FAF9F6` | Warm porcelain page background | Primary ground |
| `--color-surface` | `#FFFFFF` | Cards, sidebar, cart panel, form inputs | Crisp elevation |
| `--color-surface-subtle` | `#F4F1EB` | Hover wash, muted chips, keyboard hints | Warm stone |
| `--color-ink` | `#1C1917` | Primary headings & body copy | `~17.5:1` on canvas |
| `--color-ink-secondary` | `#57534E` | Supporting prose & secondary controls | `~7.3:1` on canvas |
| `--color-border` | `#E7E5E4` | Subtle structural hairlines | Restrained separation |
| `--color-success` | `#15803D` | `Vegetarian` badge & confirmation banners | Paired w/ `#EEF8F1` |
| `--color-jain` | `#0F766E` | `Jain` badge | Paired w/ `#EDF8F6` |
| `--color-warning` | `#A14B06` | `Eggetarian` badge & allergy disclaimer | Paired w/ `#FDF4E7` |
| `--color-danger` | `#B91C1C` | `Non-veg` badge, mandatory exclusions, inline errors | Paired w/ `#FDF0F0` |

---

## 3. Typography & Spacing

- **Primary Font:** `@fontsource/plus-jakarta-sans` (`400`, `500`, `600`, `700`), bundled locally via Vite.
- **Indian-Language / Rupee Fallback:** `@fontsource/noto-sans-tamil` (`400`, `600`), `"Noto Sans"`, `"Segoe UI"`, `system-ui`, `sans-serif`.
- **Scale:** Base `15px / 1.5`; headings tight (`-0.025em` to `-0.03em`); tabular numerals (`tabular-nums`) for INR budgets and item counts.
- **Spacing & Radii:** `4px` / `8px` grid; `12px` controls (`--radius-control`), `16px` cards (`--radius-card`), `20–24px` composer & auth cards; restrained `--shadow-soft` / `--shadow-composer`.
- **Motion:** `150–250ms` opacity/transform transitions (`cubic-bezier(0.22, 1, 0.36, 1)`); honours `prefers-reduced-motion`.

---

## 4. Core Component Inventory

`Button` (`primary` / `secondary` / `ghost` / `danger`, `sm` / `md` / `lg`, `loading`), `IconButton`, `Spinner`, `TextField`, `PasswordField` (show/hide toggle), `SelectField`, `DietaryBadge` (square-dot + text), `PreferenceChip` (`brand` / `danger` toggle), `Avatar`, `ErrorBanner`, `EmptyState`, `BudgetSummary`, `Skeleton`, `Drawer` (`left` / `right` / `bottom` bottom sheet), and `ToastProvider` (positioned top-right on desktop / top-center on mobile to avoid covering composer or cart footer).

---

## 5. Visual Refinement Log

### Phase 5D.1 Playwright Inspection (12 Screenshots)
1. Moved `ToastProvider` to top-right below the `64px` top bar.
2. Switched mobile composer to solid `border-t bg-canvas`, shortened placeholder for `360px`, hid desktop key hints on `< sm`, and tightened mobile welcome padding.
3. Consolidated mobile nav drawer header into one `TwiggyWordmark` row so `Log out` stays visible inside `390×844`.
4. Anchored mobile login/signup higher (`justify-start pt-10`).
5. Boosted `AuthHeroArtwork` dining-mat contrast and tightened desktop cart footer copy.

### Phase 5D.2 Copy & Playwright Inspection (14 Screenshots)
1. Customer-facing copy cleanup: replaced developer jargon (`"Food ordering demo"`, `"Your food preferences, respected"`, `"Let's personalize your meals"`, `"Your food preferences"`, `"Ingredients to avoid"`, `"Delivery estimates use central <city>."`, `"Your conversations will appear here."`, removed Argon2id signup hint).
2. Auth hero upgraded with an integrated **Example conversation** preview and tighter `py-6` desktop spacing so the full simulation disclosure fits inside `1440×900`.
3. Onboarding preserves signup city & diet in a compact summary card with an `Edit` toggle, prioritizing delivery address, ingredients to avoid, and budget.
4. Added 9 original representative food-category SVGs (`FoodCategoryArtwork`), `ToolActivityDisclosure`, `FoodRecommendations`, `ChatWorkspace`, and live `CartPanel`.
5. Added `whitespace-nowrap` on `PriceDisplay` (`All-inclusive` single line at `390px`), solid `bg-canvas` sticky composer tray with raised `Jump to latest` pill (`bottom-[112px]` / `sm:bottom-[120px]`), and single-line cart footer.

### Phase 5D.2.1 Product Quality & UX Remediation (10 Screenshots, 7 Viewports)
1. Flattened single-dish recommendation cards (eliminated nested borders), grouped multi-dish kitchens with hairlines, hid raw IDs from ordinary UI, enlarged original representative SVGs, and placed `+ Add · Menu · Ask · Alternatives` across the full mobile card width.
2. Consolidated loading states into one calm status spinner inside `ToolActivityDisclosure` with non-truncating latency display.
3. Replaced `peanut-free` → `No peanuts listed`, inclusive budget chips `Under ₹300` → `Up to ₹300`, and removed all `Phase 5D.3` labels (`Simulated ordering · Prices include all charges`).
4. Added `ErrorPresentationCard` (17 typed error classes) with contextual actions and expandable sanitized technical details.
5. Positioned `ToastProvider` top-center below the header (`3.2s` auto-dismiss, dedup, route clear), moved `Jump to latest` into the sticky bottom tray above the composer with `scroll-mb-40`, and restored historical recommendation cards with a `Saved result` badge.

### Phase 5D.3 Cart, Checkout Preview & Dual-Approval UI (14 Screenshots, 7 Viewports)
1. Added interactive stepper (`-` / qty / `+`, trash icon at qty `1`), inline two-step `Clear cart` bar, and subtle accessible `role="progressbar"` budget utilization meter (handles no cap, `₹0` cap, exact limit, under budget, over budget, and profile vs order cap distinction).
2. Removed inner `CartPanel` scroll trap so error cards, items, totals, and budget bars never clip inside the desktop sidebar; restricted inline cart error actions to non-redundant wired controls.
3. Added responsive `CheckoutSheet` (`Order preview` → `One more confirmation` above `₹2,000` → `Simulated order placed`, plus `Preview expired`, `Preview needs an update`, and `Checking order status` recovery screens).
4. Added evidence-based recommendation badges (honest ties & `"here"` subset labels without reordering), concise mobile tool summaries (`4 matches found`), natural-language budget error explanations, and clean friendly labels for synthetic `[action:*]` history markers.

### Phase 5D.3.1 Part A & Phase 5D.4 Orders Workspace (21 Screenshots, 7 Viewports)
1. Upgraded `Drawer` with optional `bodyClassName` so checkout and cancellation sheets dock primary/secondary actions cleanly below the scroll container with zero overlap at `360×800` and `390×844`; surfaced dietary + allergen transparency disclosures above the fold in Stage 2 high-value sheets.
2. Added `/orders` (`OrdersPage`) and `/orders/:orderId` (`OrderDetailPage`) with warm status badges, reached-only vertical progress timeline (crossed-out `Not reached` steps on cancellation), immutable receipt card, responsive `CancelOrderDialog` (reason counter `0/250`, simulated-order disclosure), and `Auto-refresh every 5s` status indicator that disappears automatically on terminal orders.
3. Tightened desktop `OrderDetailPage` vertical padding so the full status banner, ETA, timeline, receipt, and simulated disclaimer fit inside `1440×900`; removed literal `**` markdown markers and added friendly status labels on chat **Track order** cards; eliminated duplicate order-placed placeholder prose behind the success drawer.
