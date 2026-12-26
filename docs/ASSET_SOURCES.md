# Twiggy Genie — Asset Sources & Provenance

**Last updated:** 2026-12-25 (Phase 5D.2)  
**Policy:** Zero unverified external hotlinks, zero copied third-party brand assets, and zero imagery falsely presented as verified restaurant photography.

| Asset / Component | Location | Type | Provenance / License | Labeling Note |
|---|---|---|---|---|
| `TwiggyLogoMark` & `TwiggyWordmark` | `frontend/src/components/brand/TwiggyBrand.tsx` | Inline SVG + wordmark | 100% original artwork authored for Twiggy Genie | Brand mark |
| `favicon.svg` | `frontend/public/favicon.svg` | Static SVG | 100% original artwork matching `TwiggyLogoMark` | Browser icon |
| `EmptyCartIllustration` | `frontend/src/components/brand/Illustrations.tsx` | Inline SVG | 100% original artwork authored for Twiggy Genie | Empty state |
| `AuthHeroArtwork` | `frontend/src/components/brand/Illustrations.tsx` | Inline SVG + sample conversation card | 100% original artwork authored for Twiggy Genie | Illustrative conversation preview (clearly marked) |
| `FoodCategoryArtwork` (9 categories: dosa, paneer, biryani, chole, south_indian, north_indian, pizza, dessert, default) | `frontend/src/components/brand/FoodCategoryArtwork.tsx` | Inline SVG | 100% original category artwork authored for Twiggy Genie | Generic keyword mapping only (never dataset IDs); explicitly labeled *"Representative illustrations, not restaurant photos"* in recommendation headers and image tooltips |
| Plus Jakarta Sans (`400, 500, 600, 700`) | `@fontsource/plus-jakarta-sans` (bundled in `dist/assets/`) | Local `.woff2`/`.woff` | SIL Open Font License 1.1 via npm `@fontsource` | No external CDN request |
| Noto Sans Tamil (`400, 600`) | `@fontsource/noto-sans-tamil` (bundled in `dist/assets/`) | Local `.woff2`/`.woff` | SIL Open Font License 1.1 via npm `@fontsource` | Fallback for Tamil & INR glyphs |
| UI Icons | `lucide-react` | Tree-shaken inline SVG | ISC License | Standard interface icons |

No external food photography URLs are fetched at runtime, keeping the production bundle fast, deterministic, offline-safe, and free of third-party attribution risk.
