import raw from "../../config/screeners.json";
import watchlists from "../../config/watchlists.json";
import type { ScreenerConfig, ScreenerId } from "../lib/types";

/** Frontend and scheduled collection read this same versioned configuration. */
const allConfigs = raw as ScreenerConfig[];
export const DEFAULT_SCREENER_ID: ScreenerId = "weekly_cash_secured_put";
/** Collected data also covers comparison and tracked tickers, so each screener is limited to its own list. */
const tickersByScreener: Partial<Record<ScreenerId, string[]>> = {
  leaps_deep_itm_call: watchlists.leaps,
  weekly_cash_secured_put: watchlists.weekly_csp,
};
/** Selectable strategies, default first. Set "retired" in the JSON to hide one. */
export const screenerConfigs = allConfigs
  .filter((config) => !config.retired)
  .map((config) => ({ ...config, tickerWhitelist: tickersByScreener[config.id] ?? config.tickerWhitelist }))
  .sort((a, b) => Number(b.id === DEFAULT_SCREENER_ID) - Number(a.id === DEFAULT_SCREENER_ID));
export function getScreenerConfig(id: string): ScreenerConfig {
  const config = allConfigs.find(item => item.id === id);
  if (!config) throw new Error(`Unknown screener config: ${id}`);
  return config;
}
