"use client";
import { useEffect, useState } from "react";
import Icon from "./Icon";
import { spotFresh as isSpotFresh, spotFeed, quoteFresh, snapshotFresh, SpotQuote } from "./spotView";
import Chart, { Point } from "./Chart";
import "./dashboard.css";

type Quote = {
  symbol: string;
  price?: number;
  event_ms?: number;
  daily?: Point[];
  status: string;
};
type Stocks = { rows: Quote[]; regular_session: boolean; as_of_ms: number };
type Feed = { latest: { ts: number; errors: string[] }; interval: number };
type Entry = {
  ts: number;
  order_id: string;
  kind: string;
  symbol: string;
  reason: string;
  micros: number;
};
type Portfolio = {
  cash: number;
  realized: number;
  fees: number;
  equity: number | null;
  positions: Record<string, [number, number]>;
  points: Point[];
  history: Entry[];
  risk: {
    block: string;
    exits: Record<string, [string, number]>;
    limits: {
      daily_stop: boolean;
      locked: boolean;
      resume_ms: number;
      losses: number;
    };
    pending: [string, number, number];
  };
};
type Spot = {
  trial: string;
  as_of_ms: number;
  last_event_ms: number | null;
  cash: number;
  equity: number | null;
  realized: number;
  fees: number;
  positions: Record<string, { qty: number; basis: number; exit_at: number | null }>;
  quotes: Record<string, SpotQuote>;
  risk: { block: string | null; pending: Record<string, [string, number, number]>; limits: { daily_stop: boolean; locked: boolean; losses: number; resume_ms: number } };
  history: { seq: number; kind: string; at_ms: number; symbol: string | null; accepted: boolean; reason: string | null }[];
};
type Report = {
  trial: string;
  trials: string[];
  portfolios: Record<string, Portfolio>;
};
const markets = {
  A: "US Stocks",
  B: "Crypto Spot",
  C: "Solana Memes",
  D: "S&P 500",
};
const companies = {
  AAPL: "Apple",
  MSFT: "Microsoft",
  NVDA: "NVIDIA",
  AMZN: "Amazon",
  GOOGL: "Alphabet",
  META: "Meta Platforms",
  AMD: "AMD",
  TSLA: "Tesla",
  SPY: "SPDR S&P 500 ETF",
};
const colors = [
  "#e8eef7",
  "#58bbff",
  "#94cd53",
  "#ffb356",
  "#6fa7ff",
  "#548cff",
  "#f69384",
  "#ff697c",
  "#aa95ff",
];
const money = (n?: number) =>
  n == null
    ? "—"
    : n.toLocaleString("en-US", { style: "currency", currency: "USD" });
const ledger = (n?: number) => (n == null ? "—" : money(n / 1e10));
const timestamp = (ms: number) =>
  ms ? new Date(ms).toISOString().slice(0, 19).replace("T", " ") + " UTC" : "—";
function useApi<T>(
  url: string,
  interval: number,
  refresh: number,
): { data?: T; failed?: boolean } {
  const [result, set] = useState<{ data?: T; url: string; failed?: boolean }>();
  useEffect(() => {
    let live = true,
      controller: AbortController, sequence = 0, busy = false;
    async function read() {
      if (busy) return;
      busy = true;
      const current = ++sequence;
      controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 12000);
      try {
        const response = await fetch(url, {
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) throw Error();
        const data = await response.json();
        if (live && current === sequence) set({ data, url });
      } catch {
        if (live && current === sequence) set({ failed: true, url });
      } finally {
        clearTimeout(timeout);
        busy = false;
      }
    }
    read();
    const timer = setInterval(read, interval);
    return () => {
      live = false;
      clearInterval(timer);
      controller.abort();
    };
  }, [url, interval, refresh]);
  return result?.url === url ? result : {};
}
function movement(points: Point[]) {
  const first = points[0]?.[1],
    last = points[points.length - 1]?.[1];
  return points.length < 2 || !first || last == null
    ? null
    : 100 * (last / first - 1);
}
const percent = (v: number) =>
  v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2) + "%";
const tone = (v: number) =>
  v == null || v === 0 ? "" : v > 0 ? "gain" : "loss";
function Badge({ symbol }: { symbol: string }) {
  const color = colors[Object.keys(companies).indexOf(symbol)];
  return (
    <span className="badge" style={{ color, background: color + "18" }}>
      {symbol === "META"
        ? "∞"
        : symbol === "SPY"
          ? "S"
          : symbol === "MSFT"
            ? "⊞"
            : symbol === "AMZN"
              ? "a"
              : symbol[0]}
    </span>
  );
}
function status(data: unknown, failed: boolean) {
  return failed ? "Offline" : data ? "Online" : "Loading";
}
function Journal({ account }: { account?: Portfolio }) {
  const [tab, select] = useState("Positions");
  const positions = Object.entries(account?.positions || {});
  const events = (account?.history || []).filter(
    (e) => tab === "History" || ["REJECT", "VERIFY"].includes(e.kind),
  );
  return (
    <section className="panel journal">
      <div className="tabs">
        {["Positions", "History", "Rejections & checks"].map((t) => (
          <button key={t} aria-pressed={t === tab} onClick={() => select(t)}>
            {t}
            {t === "Positions" && account ? " · " + positions.length : ""}
          </button>
        ))}
      </div>
      {!account ? (
        <div className="empty">Awaiting portfolio data</div>
      ) : tab === "Positions" ? (
        positions.length ? (
          <table>
            <thead>
              <tr>
                <th>Asset</th>
                <th>Shares</th>
                <th>Total cost</th>
                <th>Exit</th>
              </tr>
            </thead>
            <tbody>
              {positions.map(([s, [qty, cost]]) => (
                <tr key={s}>
                  <td>{s}</td>
                  <td>{qty / 1e6}</td>
                  <td>{ledger(cost)}</td>
                  <td>{account.risk?.exits[s]?.[0] || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <div className="empty">
            <Icon name="bag" />
            No open positions
          </div>
        )
      ) : events.length ? (
        <div className="events">
          {events.map((e, i) => (
            <div key={i}>
              <strong>
                {e.kind} {e.symbol}
              </strong>
              <span>
                {e.reason}{" "}
                {e.micros
                  ? e.micros === 1e6
                    ? "1 share"
                    : e.micros / 1e6 + " shares"
                  : ""}
              </span>
              <small>
                {timestamp(e.ts)} · {e.order_id}
              </small>
            </div>
          ))}
        </div>
      ) : (
        <div className="empty">
          No {tab === "History" ? "journal events" : "rejections or checks"}
        </div>
      )}
    </section>
  );
}
function Risk({ account, market }: { account?: Portfolio; market: string }) {
  const risk = account?.risk;
  return (
    <section className="panel risk">
      <h3>
        <Icon name="shield" />
        Risk engine <small>v2.0</small>
      </h3>
      {market === "D" ? (
        <p>
          Buy & hold benchmark · SPY
          <br />
          Active limits do not apply.
        </p>
      ) : (
        <>
          <div>
            <span>Per trade risk</span>1%
          </div>
          <div>
            <span>Position / total cap</span>10% / 30%
          </div>
          <div>
            <span>Open positions</span>
            {account ? Object.keys(account.positions).length : "—"} / 3
          </div>
          {risk ? (
            <p className={risk.block ? "warning" : ""}>
              {account.points.length
                ? "Last cycle · " + (risk.block || "No pause")
                : "No cycles recorded"}
              {risk.limits.locked && " · Locked"}
              {risk.limits.daily_stop && " · Daily stop"}
              {risk.block === "loss streak" &&
                " until " + timestamp(risk.limits.resume_ms)}
              {risk.pending && " · Pending " + risk.pending[0]}
            </p>
          ) : (
            <p>
              {account
                ? "Policy only · No active simulation"
                : "Risk status unavailable"}
            </p>
          )}
        </>
      )}
    </section>
  );
}
export default function Dashboard() {
  const [market, select] = useState("A"),
    [trial, setTrial] = useState("step3b"),
    [symbol, pick] = useState("AAPL"),
    [range, setRange] = useState(21),
    [equity, showEquity] = useState(false),
    [refresh, reload] = useState(0);
  const stocks = useApi<Stocks>("/api/stocks", 60000, refresh);
  const report = useApi<Report>(
    "/api/portfolio?trial=" + encodeURIComponent(trial),
    15000,
    refresh,
  );
  const spot = useApi<Spot>("/api/spot", 3000, refresh);
  const scans = useApi<Feed>("/api/scans", 15000, refresh);
  const [now, setNow] = useState(0);
  useEffect(() => {
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  const accounts = report.data?.portfolios,
    account = accounts?.[market],
    scan = scans.data?.latest;
  const rows = stocks.data?.rows || [],
    quote = rows.find((r) => r.symbol === symbol);
  const stale = (r?: Quote) =>
    r?.status === "stale" || (!!r?.event_ms && now > r.event_ms + 900000);
  const history = (quote?.daily || []).slice(-range);
  const change = movement(history);
  const last = account?.points.at(-1);
  const spotNow = Date.now();
  const spotFresh = isSpotFresh(spot.data, spotNow);
  const spotSnapshotFresh = snapshotFresh(spot.data, spotNow);
  const health = [
    ["Spot journal", status(spot.data, spot.failed)],
    ["Spot market", spot.failed ? "Unknown" : !spot.data ? "Loading" : spotFeed(spot.data, spotNow)],
    ["Portfolio", status(accounts, report.failed)],
    [
      "Yahoo Finance",
      !stocks.data
        ? status(null, stocks.failed)
        : rows.filter((r) => r.price).length !== 9
          ? "Degraded"
          : rows.some(stale)
            ? "Stale"
            : "Online",
    ],
    [
      "Solana scanner",
      !scans.data
        ? status(null, scans.failed)
        : !scan
          ? "Waiting"
          : now - scan.ts > (scans.data.interval + 30) * 1000
            ? "Stale"
            : scan.errors.length
              ? "Degraded"
              : "Online",
    ],
  ];
  function choose(s: string) {
    pick(s);
    showEquity(false);
  }
  return (
    <div className="desk">
      <header>
        <div className="bar">
          <strong className="brand">
            <svg
              width="30"
              height="32"
              viewBox="0 0 30 32"
              fill="currentColor"
              aria-hidden
            >
              <path d="M15 0 29 7 23 10 15 6 7 10 28 20 28 25 15 32 1 25 7 22 15 26 22 22 2 12 2 7Z" />
            </svg>
            Sentinel
          </strong>
          <span className="paper">PAPER TRADING</span>
          <nav>
            <a href="/" aria-current="page">
              <Icon name="grid" />
              Overview
            </a>
            <a href="/scanner">
              <Icon name="scanner" />
              Solana scanner
            </a>
          </nav>
          <details>
            <summary>
              <i
                className={health.every(([, s]) => s === "Online" || s === "Fresh quotes") ? "ok" : ""}
              />
              API health ▾
            </summary>
            <div className="popover">
              {health.map(([name, s]) => (
                <div key={name}>
                  {name}
                  <span className={s === "Online" || s === "Fresh quotes" ? "gain" : "warning"}>
                    {s}
                  </span>
                </div>
              ))}
            </div>
          </details>
          <button
            className="refresh"
            title="Refresh data"
            aria-label="Refresh data"
            onClick={() => reload((v) => v + 1)}
          >
            <Icon name="refresh" />
          </button>
        </div>
      </header>
      <main>
        <div className="heading">
          <h1>Portfolio overview</h1>
          <label>
            Stock trial{" "}
            <select
              aria-label="Trial"
              value={trial}
              onChange={(e) => setTrial(e.target.value)}
            >
              {(
                report.data?.trials || Array.from(new Set(["step3b", trial]))
              ).map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
          </label>
        </div>
        {report.failed && market !== "B" && (
          <p className="warning" role="alert">
            Portfolio unavailable · Check PostgreSQL and journal reconciliation.
          </p>
        )}
        <div className="cards">
          {Object.entries(markets).map(([key, name]) => (
            <button
              key={key}
              aria-pressed={market === key}
              onClick={() => {
                select(key);
                if (key === "A" || key === "D")
                  choose(key === "A" ? "AAPL" : "SPY");
                else showEquity(true);
              }}
            >
              <span className={"asset " + key}>
                <Icon name={key} />
              </span>
              <span>
                {name}
                <small>Portfolio {key}</small>
              </span>
              <strong>{key === "B" ? ledger(spotFresh ? spot.data?.equity : null) : ledger(accounts?.[key]?.equity)}</strong>
            </button>
          ))}
        </div>
        {market === "B" ? (
          <section className="panel focus">
            <h2>Crypto Spot · Paper trial {spot.data?.trial || "spot-9d"}</h2>
            {spot.failed ? (
              <p className="warning" role="alert">Spot journal unavailable</p>
            ) : !spot.data ? (
              <p>Loading spot journal</p>
            ) : (
              <>
                <p>Replay verified · Last event {timestamp(spot.data.last_event_ms)} · Snapshot {timestamp(spot.data.as_of_ms)}</p>
                {!spotSnapshotFresh && <p className="warning">Snapshot stale</p>}
                {(spot.data.equity == null || !spotFresh) && <p className="warning">Valuation unavailable</p>}
                <div className="stats" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))" }}>
                  {[["Cash", spot.data.cash], ["NAV", spotFresh ? spot.data.equity : null], ["Realized P&L", spot.data.realized], ["Fees", spot.data.fees]].map(([label, value]) => (
                    <div key={label}><small>{label}</small><b>{ledger(typeof value === "number" ? value : null)}</b></div>
                  ))}
                </div>
                <h3>Risk engine · v2.0</h3>
                <p>Per trade risk 1% · Position / total cap 10% / 30% · Maximum 3 positions</p>
                {spotSnapshotFresh ? (
                  <p className={spot.data.risk.block ? "warning" : ""}>
                    {spot.data.risk.block || "No pause recorded"} · Daily stop {spot.data.risk.limits.daily_stop ? "active" : "off"} · Drawdown lock {spot.data.risk.limits.locked ? "active" : "off"} · Loss streak {spot.data.risk.limits.losses} · Resume {timestamp(spot.data.risk.limits.resume_ms)}
                  </p>
                ) : <p>Risk status unknown · snapshot stale</p>}
                <h3>Market · normalized USD</h3>
                {Object.entries(spot.data.quotes).filter(([, q]) => spotSnapshotFresh && quoteFresh(q, spotNow)).length ? (
                  <table>
                    <thead><tr><th>Asset</th><th>Bid</th><th>Ask</th><th>Event</th></tr></thead>
                    <tbody>{Object.entries(spot.data.quotes).filter(([, q]) => spotSnapshotFresh && quoteFresh(q, spotNow)).map(([symbol, q]) => (
                      <tr key={symbol}><td>{symbol}</td><td>{money(q.bid_cents / 100)}</td><td>{money(q.ask_cents == null ? null : q.ask_cents / 100)}</td><td>{timestamp(q.event_ms)}</td></tr>
                    ))}</tbody>
                  </table>
                ) : <p>No fresh market quotes</p>}
                <h3>Positions</h3>
                {Object.entries(spot.data.positions).length ? (
                  <table>
                    <thead><tr><th>Asset</th><th>Coins</th><th>Basis USD</th><th>Exit</th></tr></thead>
                    <tbody>{Object.entries(spot.data.positions).map(([symbol, position]) => (
                      <tr key={symbol}><td>{symbol}</td><td>{position.qty / 1e6}</td><td>{ledger(position.basis)}</td><td>{position.exit_at == null ? "Monitoring" : "Due"}</td></tr>
                    ))}</tbody>
                  </table>
                ) : <p>No open positions</p>}
                <h3>Pending orders</h3>
                {Object.entries(spot.data.risk.pending).length ? (
                  <ul>{Object.entries(spot.data.risk.pending).map(([id, [symbol, qty, at]]) => (
                    <li key={id}>{symbol} · {qty / 1e6} coins · {timestamp(at)} · {id}</li>
                  ))}</ul>
                ) : <p>No pending orders</p>}
                <h3>Recent journal events</h3>
                {spot.data.history.length ? (
                  <ul>{spot.data.history.map((event) => (
                    <li key={event.seq}>{timestamp(event.at_ms)} · {event.kind} {event.symbol || ""} · {event.accepted ? "Accepted" : "Rejected"}{event.reason ? " · " + event.reason : ""}</li>
                  ))}</ul>
                ) : <p>No journal events</p>}
              </>
            )}
          </section>
        ) : <div className="layout">
          <section className="panel focus">
            <div className="toolbar">
              <div className="switch">
                <button
                  aria-pressed={!equity}
                  onClick={() => showEquity(false)}
                >
                  Market
                </button>
                <button aria-pressed={equity} onClick={() => showEquity(true)}>
                  Equity
                </button>
              </div>
              {!equity ? (
                <div className="range">
                  {[
                    [5, "5D"],
                    [21, "1M"],
                    [65, "3M"],
                  ].map(([n, text]) => (
                    <button
                      key={n}
                      aria-pressed={range === n}
                      onClick={() => setRange(Number(n))}
                    >
                      {text}
                    </button>
                  ))}
                </div>
              ) : (
                <small>All cycles</small>
              )}
            </div>
            <div className="instrument">
              {!equity && <Badge symbol={symbol} />}
              <b>{equity ? markets[market] : symbol}</b>
              <span>{equity ? "Portfolio " + market : companies[symbol]}</span>
            </div>
            <div className="price">
              {equity ? ledger(account?.equity) : money(quote?.price)}
              {!equity && (
                <small className={tone(change)}>
                  {percent(change)}{" "}
                  {change != null &&
                    " · " + { 5: "5D", 21: "1M", 65: "3M" }[range]}
                </small>
              )}
              {equity && account?.equity == null && account && (
                <small className="warning">Valuation unavailable</small>
              )}
            </div>
            <Chart
              key={equity ? trial + market : symbol + range}
              points={
                equity
                  ? (account?.points || []).map(([t, v]) => [
                      t,
                      v == null ? null : v / 1e10,
                    ])
                  : history
              }
              equity={equity}
            />
            <div className="source">
              {equity ? (
                account ? (
                  last ? (
                    "Journal · " + timestamp(last[0])
                  ) : (
                    "Opening balance · No cycles recorded"
                  )
                ) : (
                  "Portfolio unavailable"
                )
              ) : (
                <>
                  <span>Yahoo Finance · Daily USD · May be delayed</span>
                  <span className={stale(quote) ? "warning" : ""}>
                    {stale(quote) ? "Stale · " : ""}
                    {quote?.price
                      ? timestamp(quote.event_ms)
                      : stocks.data || stocks.failed
                        ? "Unavailable"
                        : "Loading"}
                  </span>
                </>
              )}
            </div>
            <div className="stats">
              {[
                ["Cash", account?.cash],
                ["Realized P&L", account?.realized],
                ["Fees", account?.fees],
              ].map(([label, value]) => (
                <div key={label}>
                  <small>
                    {label} · {market}
                  </small>
                  <b>{ledger(Number.isFinite(value) ? Number(value) : null)}</b>
                </div>
              ))}
            </div>
          </section>
          <section className="panel watch">
            <h3>
              <Icon name="pulse" />
              US watchlist
              <small>
                {stocks.data
                  ? stocks.data.regular_session
                    ? "Session open"
                    : "Session closed"
                  : stocks.failed
                    ? "Offline"
                    : "Loading"}
              </small>
            </h3>
            <div className="row columns">
              <span>Symbol</span>
              <span>5D</span>
              <span>Price</span>
              <span>5D %</span>
            </div>
            {Object.entries(companies).map(([s, name]) => {
              const r = rows.find((r) => r.symbol === s),
                p = (r?.daily || []).slice(-5),
                v = movement(p);
              return (
                <button
                  className="row"
                  key={s}
                  title={name + " · " + timestamp(r?.event_ms)}
                  aria-pressed={!equity && symbol === s}
                  onClick={() => choose(s)}
                >
                  <strong>
                    <Badge symbol={s} />
                    {s}
                  </strong>
                  <span className={tone(v)}>
                    <Chart points={p} mini />
                  </span>
                  <span>
                    {money(r?.price)}
                    {stale(r) && <small className="warning">Stale</small>}
                  </span>
                  <span className={tone(v)}>{percent(v)}</span>
                </button>
              );
            })}
          </section>
          <Journal account={account} />
          <Risk account={account} market={market} />
        </div>
        }
        <footer>
          Read only · No automatic orders{" "}
          <a href="/scanner">Open Solana scanner ↗</a>
        </footer>
      </main>
    </div>
  );
}
