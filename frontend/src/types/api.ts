/**
 * Verbatim TypeScript mirrors of FastAPI Pydantic schemas documented in
 * docs/FRONTEND_API_CONTRACT.md. Never invent undocumented fields here.
 */

export type CityName = 'Bengaluru' | 'Chennai' | 'Delhi' | 'Hyderabad' | 'Mumbai' | 'Pune';

export const SUPPORTED_CITIES: readonly CityName[] = [
  'Bengaluru',
  'Chennai',
  'Delhi',
  'Hyderabad',
  'Mumbai',
  'Pune',
] as const;

export type DietType = 'veg' | 'jain' | 'eggetarian' | 'nonveg';

export const DIET_OPTIONS: readonly {
  value: DietType;
  label: string;
  description: string;
}[] = [
  { value: 'veg', label: 'Vegetarian', description: 'Plant-based and dairy dishes' },
  { value: 'jain', label: 'Jain', description: 'Explicitly Jain-friendly dishes only' },
  { value: 'eggetarian', label: 'Eggetarian', description: 'Vegetarian dishes plus egg' },
  { value: 'nonveg', label: 'Non-vegetarian', description: 'All dietary categories allowed' },
] as const;

export type AllergenCode = 'dairy' | 'gluten' | 'soy' | 'peanut' | 'tree_nut' | 'egg' | 'shellfish';

export const ALLERGEN_OPTIONS: readonly { value: AllergenCode; label: string }[] = [
  { value: 'dairy', label: 'Dairy' },
  { value: 'gluten', label: 'Gluten' },
  { value: 'soy', label: 'Soy' },
  { value: 'peanut', label: 'Peanut' },
  { value: 'tree_nut', label: 'Tree nut' },
  { value: 'egg', label: 'Egg' },
  { value: 'shellfish', label: 'Shellfish' },
] as const;

export interface SignupRequest {
  email: string;
  password: string;
  city: CityName;
  diet: DietType;
  full_name?: string | null;
  address?: string | null;
  lat?: string | number | null;
  lng?: string | number | null;
  allergens?: AllergenCode[];
  default_budget?: string | number | null;
}

export interface LoginRequest {
  email: string;
  password: string;
}

export interface ProfileUpdateRequest {
  full_name?: string | null;
  address?: string | null;
  city?: CityName;
  lat?: string | number | null;
  lng?: string | number | null;
  diet?: DietType;
  allergens?: AllergenCode[];
  default_budget?: string | number | null;
}

export interface ProfileResponse {
  user_id: string;
  email: string | null;
  is_eval: boolean;
  full_name: string | null;
  address: string | null;
  city: CityName | string;
  lat: string | null;
  lng: string | null;
  effective_lat: number;
  effective_lng: number;
  uses_fallback_coordinates: boolean;
  diet: DietType;
  allergens: AllergenCode[];
  default_budget: string | null;
}

export interface AuthResponse {
  token: string;
  token_type: 'bearer';
  expires_at: string;
  profile: ProfileResponse;
}

export interface LogoutResponse {
  status: 'logged_out';
}

export interface ApiErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    request_id?: string | null;
    details?: Record<string, unknown> | null;
  };
}

export interface CartLine {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: string;
  line_total: string;
  prep_minutes: number;
  veg_type: string;
  jain_friendly: boolean;
  allergens: string[];
  spice_level: number;
  blocked_reasons: string[];
}

export interface OrderConstraints {
  budget: string | null;
  diet: DietType | null;
  exclude_allergens: AllergenCode[];
  max_eta_minutes: number | null;
  preferences: string | null;
}

export interface CartSnapshot {
  cart_id: string | null;
  version: number;
  restaurant_id: string | null;
  restaurant_name: string | null;
  is_open: boolean | null;
  items: CartLine[];
  is_empty: boolean;
  subtotal: string;
  delivery_fee: string;
  platform_fee: string;
  tax: string;
  total: string;
  effective_budget: string | null;
  remaining_budget: string | null;
  eta_minutes: number | null;
  uses_city_fallback: boolean;
  compatible_with_profile: boolean;
  constraint_issues: string[];
  order_constraints: OrderConstraints;
}

export interface CartMutationResult {
  changed: boolean;
  cart: CartSnapshot;
}

export type OrderStatus =
  'PLACED' | 'ACCEPTED' | 'PREPARING' | 'OUT_FOR_DELIVERY' | 'DELIVERED' | 'CANCELLED';

export interface OrderRestaurantSummary {
  id: string;
  name: string;
  city: string;
  cuisine: string;
}

export interface OrderItemPreview {
  dish_name: string;
  quantity: number;
}

export interface OrderSummary {
  order_id: string;
  restaurant: OrderRestaurantSummary;
  status: OrderStatus;
  is_terminal: boolean;
  can_cancel: boolean;
  item_count: number;
  items_preview?: OrderItemPreview[];
  estimated_eta_minutes?: number | null;
  eta_remaining_minutes?: number | null;
  total: string;
  placed_at: string;
  cancelled_at: string | null;
}

export interface OrderListResponse {
  orders: OrderSummary[];
  total: number;
}

export interface OrderItemSnapshot {
  dish_id: string;
  restaurant_id: string;
  dish_name: string;
  unit_price: string;
  quantity: number;
  line_total: string;
}

export interface OrderStatusEvent {
  status: OrderStatus;
  occurred_at: string;
  reason: string | null;
}

export interface OrderEstimateInfo {
  estimated_eta_minutes: number | null;
  eta_remaining_minutes: number;
  estimated_delivery_at: string | null;
  uses_city_fallback: boolean;
  note: string | null;
}

export interface TrackOrderResult {
  order_id: string;
  restaurant: OrderRestaurantSummary;
  status: OrderStatus;
  is_terminal: boolean;
  can_cancel: boolean;
  delivery_address: string;
  delivery_lat: string | null;
  delivery_lng: string | null;
  delivery_uses_fallback: boolean | null;
  special_instructions: string | null;
  preferences_snapshot: string | null;
  items: OrderItemSnapshot[];
  subtotal: string;
  delivery_fee: string;
  platform_fee: string;
  tax: string;
  total: string;
  extra_approval_confirmed: boolean;
  placed_at: string;
  cancelled_at: string | null;
  estimate: OrderEstimateInfo;
  timeline: OrderStatusEvent[];
}

export interface CancelOrderResult {
  order_id: string;
  status: 'CANCELLED';
  cancelled_at: string;
  already_cancelled: boolean;
  reason: string | null;
  refund_note: string;
}

export interface SearchDishItem {
  id: string;
  name: string;
  price: string;
  rating: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
  eta_minutes: number;
  estimated_total: string;
}

export interface SearchRestaurantItem {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: string;
  is_open: boolean;
  eta_minutes: number;
  delivery_fee: string;
  matching_dish_count: number;
  matching_dishes: SearchDishItem[];
}

export interface SearchStructuredData {
  kind: 'search_results';
  city: string;
  used_city_fallback: boolean;
  effective_budget: string | null;
  quantity: number;
  total: number;
  has_more: boolean;
  restaurants: SearchRestaurantItem[];
  summary_text?: string;
}

export interface MenuDishItem {
  dish_id: string;
  name: string;
  price: string;
  rating: string;
  veg_type: string;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  prep_minutes: number;
  eta_minutes: number | null;
  compatible_with_profile: boolean;
  blocked_reasons: string[];
}

export interface MenuRestaurantInfo {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: string;
  is_open: boolean;
  open_hours: string;
  eta_minutes: number | null;
  blocked_reasons: string[];
}

export interface MenuStructuredData {
  kind: 'menu_results';
  restaurant: MenuRestaurantInfo;
  items: MenuDishItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  effective_budget: string | null;
  uses_city_fallback: boolean;
  summary_text?: string;
}

export type ToolStructuredData = SearchStructuredData | MenuStructuredData;

export type ConversationState =
  | 'IDLE'
  | 'DISCOVERING'
  | 'AWAITING_CLARIFICATION'
  | 'AWAITING_SELECTION'
  | 'CART_ACTIVE'
  | 'AWAITING_CONFIRMATION'
  | 'AWAITING_EXTRA_APPROVAL'
  | 'ORDER_PLACED'
  | 'TRACKING';

export type ApprovalActionType = 'confirm_order' | 'confirm_high_value' | 'reject_preview';

export type RecommendationAction =
  | { operation: 'menu'; restaurant_id: string }
  | { operation: 'details' | 'alternatives' | 'add_one'; restaurant_id: string; dish_id: string };

export interface ChatStreamRequest {
  recommendation_action?: RecommendationAction;
  conversation_id?: string | null;
  message?: string | null;
  display_text?: string | null;
  approval_action?: { type: ApprovalActionType; preview_ref: string } | null;
  client_request_id?: string | null;
}

export interface ChatSessionSummary {
  conversation_id: string;
  title: string | null;
  state: ConversationState;
  active_order_id: string | null;
  last_cart_version: number | null;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
}

export interface ChatSessionListResponse {
  sessions: ChatSessionSummary[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface OrderPreviewLineItem {
  dish_id: string;
  restaurant_id?: string;
  dish_name: string;
  unit_price: string;
  quantity: number;
  line_total: string;
}

export interface PendingPreviewSummary {
  preview_ref: string;
  cart_version: number;
  total: string;
  restaurant_id: string;
  restaurant_name?: string;
  delivery_address: string;
  requires_extra_approval: boolean;
  stage: 'initial' | 'high_value';
  expires_at: string;
  threshold?: string;
  items?: OrderPreviewLineItem[];
  subtotal?: string;
  delivery_fee?: string;
  platform_fee?: string;
  tax?: string;
  city?: string | null;
  uses_city_fallback?: boolean | null;
  estimated_eta_minutes?: number | null;
  effective_budget?: string | null;
  remaining_budget?: string | null;
  effective_diet?: string | null;
  excluded_allergens?: string[] | null;
  order_constraints?: Record<string, unknown> | null;
  special_instructions?: string | null;
  approval_instructions?: string | null;
}

export interface ChatMessageItem {
  seq: number;
  role: 'user' | 'assistant' | 'system_notice';
  content: string;
  structured_payload: Record<string, unknown> | null;
  created_at: string;
}

export interface ChatMessagePageResponse {
  conversation_id: string;
  messages: ChatMessageItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface ChatSessionDetailResponse {
  conversation_id: string;
  title: string | null;
  state: ConversationState;
  version: number;
  active_order_id: string | null;
  last_cart_version: number | null;
  constraints: Record<string, unknown>;
  display_context: Record<string, unknown>;
  pending_clarification: Record<string, unknown> | null;
  pending_preview: PendingPreviewSummary | null;
  created_at: string;
  updated_at: string;
  expires_at: string | null;
  messages: ChatMessageItem[];
  messages_total: number;
  messages_has_more: boolean;
}

export interface BaseAgentEvent {
  conversation_id: string;
  turn_id: string;
  seq: number;
  timestamp: string;
}

export type ClarificationReason =
  | 'missing_selection'
  | 'ambiguous_dish_name'
  | 'cross_restaurant_conflict'
  | 'no_match'
  | 'delivery_address'
  | 'other';

export type AgentEvent =
  | (BaseAgentEvent & {
      type: 'message_start';
      state: ConversationState;
      is_new_conversation: boolean;
    })
  | (BaseAgentEvent & { type: 'text_delta'; text: string })
  | (BaseAgentEvent & {
      type: 'tool_call_start';
      tool_call_id: string;
      tool_name: string;
      sanitized_args: Record<string, unknown>;
    })
  | (BaseAgentEvent & {
      type: 'tool_call_result';
      tool_call_id: string;
      tool_name: string;
      latency_ms: number;
      sanitized_summary: Record<string, unknown>;
      truncated: boolean;
      structured_data?: ToolStructuredData | null;
    })
  | (BaseAgentEvent & {
      type: 'tool_call_error';
      tool_call_id: string;
      tool_name: string;
      latency_ms: number;
      error_code: string;
      message: string;
      retryable: boolean;
      details?: Record<string, unknown> | null;
    })
  | (BaseAgentEvent & { type: 'cart_updated'; cart: CartSnapshot })
  | (BaseAgentEvent & {
      type: 'clarification_required';
      clarification: { question: string; reason: ClarificationReason; candidate_ids: string[] };
    })
  | (BaseAgentEvent & {
      type: 'order_preview';
      preview: PendingPreviewSummary & { restaurant_name: string; threshold: string };
      restaurant_id: string;
      restaurant_name: string;
      items: OrderPreviewLineItem[];
      subtotal: string;
      delivery_fee: string;
      platform_fee: string;
      tax: string;
      total: string;
      delivery_address: string;
      city?: string | null;
      uses_city_fallback?: boolean | null;
      estimated_eta_minutes: number;
      effective_budget?: string | null;
      remaining_budget?: string | null;
      effective_diet?: string | null;
      excluded_allergens?: string[] | null;
      order_constraints?: Record<string, unknown> | null;
      special_instructions?: string | null;
      approval_instructions: string;
    })
  | (BaseAgentEvent & {
      type: 'approval_required';
      preview_ref: string;
      total: string;
      expires_at: string;
      prompt: string;
    })
  | (BaseAgentEvent & {
      type: 'extra_approval_required';
      preview_ref: string;
      total: string;
      threshold: string;
      expires_at: string;
      prompt: string;
    })
  | (BaseAgentEvent & {
      type: 'order_placed';
      order_id: string;
      status: 'PLACED';
      restaurant_name: string;
      total: string;
      estimated_eta_minutes: number;
      delivery_address: string;
      extra_approval_confirmed: boolean;
      placed_at: string;
    })
  | (BaseAgentEvent & {
      type: 'usage';
      usage: {
        provider: string;
        model_id: string;
        input_tokens: number | null;
        output_tokens: number | null;
        total_tokens: number | null;
        cost_usd: string | null;
        cost_known: boolean;
      };
      model_latency_ms: number;
      tool_latency_ms: number;
      tool_calls_succeeded: number;
      tool_calls_failed: number;
    })
  | (BaseAgentEvent & { type: 'error'; code: string; message: string; retryable: boolean })
  | (BaseAgentEvent & {
      type: 'done';
      state: ConversationState;
      total_latency_ms: number;
      tool_calls_count: number;
    });

export interface CheckoutStatusResponse {
  status: 'confirmed' | 'high_value_required' | 'not_placed' | 'uncertain';
  correlation_source: 'idempotency_event' | 'confirmation_digest' | 'idempotency_status' | 'none';
  conversation_id: string | null;
  order: OrderSummary | null;
  pending_preview: PendingPreviewSummary | null;
  error_code: string | null;
}
