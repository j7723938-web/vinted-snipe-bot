export interface User {
  id: number;
  username: string;
  is_admin: boolean;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export type Shipping = "any" | "domestic" | "international";
export type Sort = "newest_first" | "price_low_to_high" | "price_high_to_low" | "relevance";

export interface SearchFilter {
  id: number;
  owner_id: number;
  name: string;
  brands: string[];
  categories: string[];
  sizes: string[];
  conditions: string[];
  colors: string[];
  materials: string[];
  keywords: string[];
  excluded_keywords: string[];
  price_min: number | null;
  price_max: number | null;
  country: string;
  language: string;
  shipping: Shipping;
  sort: Sort;
  discord_channel_id: string;
  source_url: string;
  is_active: boolean;
  autobuy_enabled: boolean;
  autobuy_max_price: number | null;
  autobuy_discord_user_id: string;
  created_at: string;
  updated_at: string;
  last_polled_at: string | null;
  last_match_count: number;
  total_matches: number;
  last_error: string | null;
}

export type FilterFormValues = Omit<
  SearchFilter,
  "id" | "owner_id" | "created_at" | "updated_at" | "last_polled_at" | "last_match_count" | "total_matches" | "last_error"
>;

export interface StatusResponse {
  bot_online: boolean;
  bot_uptime_seconds: number;
  backend_uptime_seconds: number;
  cpu_percent: number;
  ram_percent: number;
  ram_used_mb: number;
  ram_total_mb: number;
  temperature_celsius: number | null;
  listings_found_total: number;
  notifications_sent_total: number;
  active_filter_count: number;
  active_poll_tasks: number;
}

export interface LogEntry {
  id: number;
  level: "DEBUG" | "INFO" | "WARNING" | "ERROR";
  module: string;
  message: string;
  created_at: string;
}

export interface DiscordSettings {
  guild_id: string;
  default_channel_id: string;
  webhook_url_set: boolean;
  token_set: boolean;
  bot_online: boolean;
  bot_name: string | null;
  bot_error: string | null;
}

export interface GeneralSettings {
  poll_interval_seconds: number;
  max_concurrent_searches: number;
  language: string;
  timezone: string;
}

export interface FavoriteListing {
  id: number;
  title: string;
  url: string;
  price_amount: number | null;
  price_currency: string;
  brand: string | null;
  image_urls: string[];
  created_at: string;
}

export interface PickupPoint {
  label: string;
  name: string;
  address: string;
}

export interface VintedLinkedAccount {
  discord_user_id: string;
  discord_name: string;
  linked: boolean;
  domain?: string;
  login?: string | null;
  last_refresh_at?: number | null;
  last_error?: string | null;
  pickup_points: Record<string, PickupPoint>;
}

export interface VintedAccountsResponse {
  accounts: VintedLinkedAccount[];
  buy_settings: { allowed_discord_user_ids: string; daily_limit: number };
}

export interface PurchaseAttempt {
  id: number;
  vinted_item_id: string;
  mode: "manual" | "auto";
  status: "pending" | "ready" | "failed";
  price_amount: number | null;
  checkout_url: string | null;
  error: string | null;
  created_at: string | null;
}
