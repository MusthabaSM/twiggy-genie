import { apiRequest } from '../../lib/api/client';

export type GroupSummary = {
  id: string;
  restaurant_name: string;
  is_host: boolean;
  expires_at: string;
  status: 'open' | 'expired' | 'imported';
  invitation_revoked: boolean;
  version: number;
};

export type GroupView = GroupSummary & {
  restaurant_id: string;
  my_slot: number;
  total: string;
  contributions: Array<{
    slot: number;
    subtotal: string;
    items: Array<{ dish_id: string; name: string; quantity: number; subtotal: string }>;
  }>;
};

export type MenuLine = {
  dish_id: string;
  name: string;
  price: string;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
  blocked_reasons: string[];
};

export type Invitation = { group: GroupView; invitation: string };

export function groupRequest<T>(
  token: string,
  suffix = '',
  options: Omit<NonNullable<Parameters<typeof apiRequest<T>>[1]>, 'token'> = {},
) {
  return apiRequest<T>('/api/groups' + suffix, { token, ...options });
}

export function invitationUrl(secret: string) {
  const url = new URL('/groups/join', window.location.origin);
  url.hash = secret;
  return url.toString();
}
