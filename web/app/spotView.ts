export type SpotQuote = {
  event_ms: number;
  fx_event_ms: number;
  bid_cents: number;
  ask_cents: number | null;
};

type SpotView = {
  as_of_ms: number;
  positions: Record<string, unknown>;
  quotes: Record<string, SpotQuote>;
};

export function quoteFresh(q: SpotQuote | undefined, now: number): boolean {
  return !!q && now > 0 && q.event_ms <= now && q.fx_event_ms <= now &&
    now - q.event_ms <= 5000 && now - q.fx_event_ms <= 5000;
}

export function snapshotFresh(data: SpotView | undefined, now: number): boolean {
  return !!data && now > 0 && data.as_of_ms <= now && now - data.as_of_ms <= 5000;
}

export function spotFresh(data: SpotView | undefined, now: number): boolean {
  return !!data && snapshotFresh(data, now) &&
    Object.keys(data.positions).every((symbol) => quoteFresh(data.quotes[symbol], now));
}

export function spotFeed(data: SpotView | undefined, now: number): string {
  if (!data) return "Unavailable";
  if (now < data.as_of_ms || now - data.as_of_ms > 5000) return "Unknown";
  const quotes = Object.values(data.quotes);
  if (!quotes.length) return "No fresh quotes";
  const fresh = quotes.filter((q) => quoteFresh(q, now));
  if (!fresh.length) return "Stale";
  if (fresh.length !== quotes.length ||
      Object.keys(data.positions).some((symbol) => !quoteFresh(data.quotes[symbol], now))) return "Partial";
  return "Fresh quotes";
}
