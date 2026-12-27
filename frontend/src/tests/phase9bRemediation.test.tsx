import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { RecommendationList } from '../features/chat/FoodRecommendations';
import { presentError } from '../lib/errors/errorPresentation';
import type { SearchStructuredData } from '../types/api';

function makeSearchResult(restId: string, restName: string, dishId: string): SearchStructuredData {
  return {
    kind: 'search_results',
    city: 'Bengaluru',
    used_city_fallback: false,
    effective_budget: '300.00',
    quantity: 1,
    total: 1,
    has_more: false,
    summary_text: `Found 1 option at ${restName}.`,
    restaurants: [
      {
        id: restId,
        name: restName,
        city: 'Bengaluru',
        cuisine: 'South Indian',
        rating: '4.4',
        is_open: true,
        eta_minutes: 22,
        delivery_fee: '0.00',
        matching_dish_count: 1,
        matching_dishes: [
          {
            id: dishId,
            name: `${restName} Special`,
            price: '240.00',
            rating: '4.5',
            veg_type: 'veg',
            jain_friendly: false,
            spice_level: 4,
            allergens: [],
            prep_minutes: 10,
            eta_minutes: 22,
            estimated_total: '240.00',
          },
        ],
      },
    ],
  };
}

describe('Phase 9B error presentation & recommendation deduplication', () => {
  it('renders specific ADDRESS_REQUIRED guidance instead of generic server error', () => {
    const view = presentError({
      code: 'ADDRESS_REQUIRED',
      message: 'Provide a delivery address or save one in your profile before checkout.',
      isHistorical: false,
      retryable: false,
      hasActiveCart: true,
    });
    expect(view.title).toBe('Delivery address needed');
    expect(view.summary).toContain('delivery address');
    expect(view.summary).not.toContain('Something went wrong on our side');
    expect(view.actions.some((a) => a.label === 'Add address')).toBe(true);
  });

  it('renders ambiguity guidance for TOOL_STEP_LIMIT_EXCEEDED', () => {
    const view = presentError({
      code: 'TOOL_STEP_LIMIT_EXCEEDED',
      message: 'Reached maximum tool steps',
      isHistorical: false,
      retryable: false,
      hasActiveCart: false,
    });
    expect(view.summary).toContain('ambiguous');
    expect(view.summary).not.toContain('Something went wrong on our side');
  });

  it('renders only the latest search_results block when multiple exist in one message', () => {
    render(
      <RecommendationList
        dataList={[
          makeSearchResult('R001', 'Old Kitchen', 'D0001'),
          makeSearchResult('R002', 'Latest Kitchen', 'D0002'),
        ]}
        onSendMessage={vi.fn()}
      />,
    );
    expect(screen.queryByText('Old Kitchen')).not.toBeInTheDocument();
    expect(screen.getByText('Latest Kitchen')).toBeInTheDocument();
  });
});
