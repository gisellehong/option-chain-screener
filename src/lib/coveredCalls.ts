import type { OptionCandidate } from "./types";

export interface CoveredCallRow {
  id: string; expiration: string; strike: number; dte: number; otmPct: number; delta: number | null; iv: number | null;
  bid: number | null; ask: number | null; spreadPct: number | null; openInterest: number; volume: number;
  premium: number | null; annualizedPct: number | null;
}
export interface CallFilters { dteMin: number; dteMax: number; deltaMin: number; deltaMax: number; otmMin: number; otmMax: number }
export const DEFAULT_CALL_FILTERS: CallFilters = { dteMin: 7, dteMax: 45, deltaMin: 0.1, deltaMax: 0.35, otmMin: 0, otmMax: 75 };

const positive = (value: unknown): number | null => typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
export function newYorkClock(at: Date): string {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York", hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(at).map((part) => [part.type, part.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

export function coveredCallRows(options: OptionCandidate[], ticker: string): CoveredCallRow[] {
  return options.filter((row) => row.ticker === ticker && row.optionType === "call" && row.underlyingPrice > 0).map((row) => {
    const bid = positive(row.bid), ask = positive(row.ask);
    return {
      id: row.id, expiration: row.expiration, strike: row.strike, dte: row.dte,
      otmPct: (row.strike / row.underlyingPrice - 1) * 100,
      delta: positive(row.delta), iv: positive(row.iv), bid, ask,
      spreadPct: bid && ask && ask >= bid ? ((ask - bid) / ((ask + bid) / 2)) * 100 : null,
      openInterest: row.openInterest, volume: row.volume,
      premium: bid && bid * 100,
      // What a seller could receive now (Bid), against the current share price.
      annualizedPct: bid && row.dte > 0 ? (bid / row.underlyingPrice) * (365 / row.dte) * 100 : null,
    };
  }).sort((a, b) => a.expiration.localeCompare(b.expiration) || a.strike - b.strike);
}

export function filterCalls(rows: CoveredCallRow[], f: CallFilters): CoveredCallRow[] {
  return rows.filter((row) => row.dte >= f.dteMin && row.dte <= f.dteMax && row.otmPct >= f.otmMin && row.otmPct <= f.otmMax
    && row.delta !== null && row.delta >= f.deltaMin && row.delta <= f.deltaMax);
}

/** True when a newer snapshot should already exist. Exchange holidays are not known here. */
export function snapshotIsStale(snapshotAt: string | null, now: Date = new Date()): boolean {
  if (!snapshotAt || !Number.isFinite(Date.parse(snapshotAt))) return true;
  const age = now.getTime() - Date.parse(snapshotAt);
  // Weekday runs go from 09:00 to 16:00 ET. Find the last moment one was expected, allowing 45 minutes for it to publish.
  for (let back = 0; back < 8 * 96; back += 1) {
    const at = new Date(now.getTime() - 45 * 60_000 - back * 15 * 60_000);
    const [date, time] = newYorkClock(at).split(" ");
    const weekday = new Date(`${date}T00:00:00Z`).getUTCDay();
    if (weekday > 0 && weekday < 6 && time >= "09:15:00" && time < "16:00:00") {
      return age > now.getTime() - at.getTime() + 15 * 60_000;
    }
  }
  return true;
}
