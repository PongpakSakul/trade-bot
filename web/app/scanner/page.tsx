"use client";
import "./style.css";
import { useState, useEffect } from "react";
type Row = {
  symbol: string;
  mint: string;
  pair: string;
  price: string | null;
  change: number | null;
  liquidity: number | null;
  volume: number | null;
  cap: number | null;
  buys: number | null;
  sells: number | null;
  state: string;
  baseline: boolean;
  age: number | null;
};
type Feed = {
  latest: { ts: number; rows: Row[]; errors: string[] } | null;
  interval: number;
  history: { ts: number; count: number }[];
};
const usd = (x: number | null) =>
  x == null
    ? "—"
    : "$" +
      x.toLocaleString("en-US", {
        notation: "compact",
        maximumFractionDigits: 2,
      });
export default function Scanner() {
  const [feed, set] = useState<Feed>(),
    [offline, fail] = useState(false),
    [query, search] = useState(""),
    [filter, choose] = useState("All"),
    [now, tick] = useState(0);
  useEffect(() => {
    async function update() {
      try {
        const r = await fetch("/api/scans", {
          cache: "no-store",
          signal: AbortSignal.timeout(4500),
        });
        if (!r.ok) throw Error();
        set(await r.json());
        fail(false);
      } catch {
        fail(true);
      }
      tick(Date.now());
    }
    update();
    const id = setInterval(update, 5000);
    return () => clearInterval(id);
  }, []);
  const scan = feed?.latest,
    rows = scan?.rows || [],
    hist = feed?.history || [];
  const status = offline
    ? "Offline"
    : !scan
      ? "Connecting"
      : now - scan.ts > 1000 * (feed!.interval + 30)
        ? "Stale"
        : scan.errors.length
          ? "Degraded"
          : "Live";
  const visible = rows.filter(
    (r) =>
      (filter === "All" ||
        (filter === "Baseline"
          ? r.baseline
          : r.state === filter.toUpperCase())) &&
      (r.symbol + " " + r.mint)
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <>
      <header>
        <b>
          <a href="/">‹ Sentinel</a>
        </b>
        <span>Paper trading</span>
        <small>Solana / Raydium</small>
      </header>
      <main>
        <section>
          <div>
            <label>MARKET DATA　 /　 01</label>
            <h1>Market scanner</h1>
          </div>
          <div className="right">
            <strong className={status === "Live" ? "up" : "warn"}>
              ● {status}
            </strong>
            <p>
              {scan ? new Date(scan.ts).toLocaleTimeString() : "—"} ·{" "}
              {feed?.interval || 30}s interval
            </p>
          </div>
        </section>
        {scan?.errors.length ? (
          <p className="warn">{scan.errors.join(" · ")}</p>
        ) : null}
        <article>
          {[
            ["Tokens scanned", rows.length],
            ["Baseline", rows.filter((r) => r.baseline).length],
            ["Momentum", rows.filter((r) => r.state === "MOMENTUM").length],
            ["Needs review", rows.filter((r) => r.state === "VERIFY").length],
          ].map(([k, v]) => (
            <div key={k}>
              <small>{k}</small>
              <h2>{scan ? v : "—"}</h2>
            </div>
          ))}
          <div className="chart">
            <small>Tokens per scan · last {hist.length}</small>
            <aside>
              {hist
                .slice()
                .reverse()
                .map((h) => (
                  <em
                    key={h.ts}
                    title={
                      new Date(h.ts).toLocaleTimeString() + " · " + h.count
                    }
                    style={{
                      height: Math.max(
                        2,
                        (h.count / Math.max(1, ...hist.map((x) => x.count))) *
                          44,
                      ),
                    }}
                  />
                ))}
            </aside>
          </div>
        </article>
        <section className="tools">
          <nav>
            {["All", "Baseline", "Momentum", "Verify"].map((f) => (
              <button
                key={f}
                aria-pressed={filter === f}
                onClick={() => choose(f)}
              >
                {f}
              </button>
            ))}
          </nav>
          <input
            aria-label="Search tokens"
            placeholder="Search symbol or mint"
            value={query}
            onChange={(e) => search(e.target.value)}
          />
        </section>
        <div className="grid">
          <table>
            <thead>
              <tr>
                {[
                  "Token ↗",
                  "Age",
                  "Price",
                  "5m %",
                  "Volume 5m ↓",
                  "Buys / Sells",
                  "Liquidity",
                  "Market cap",
                  "Screen",
                ].map((k) => (
                  <th key={k}>{k}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {visible.map((r) => (
                <tr key={r.mint}>
                  <td>
                    <a
                      href={
                        "https://dexscreener.com/solana/" +
                        encodeURIComponent(r.pair)
                      }
                      target="_blank"
                      rel="noreferrer"
                      title={r.mint}
                    >
                      {r.symbol}
                      <small>
                        {r.mint.slice(0, 5)}…{r.mint.slice(-5)}
                      </small>
                    </a>
                  </td>
                  <td>
                    {r.age == null || r.age < 0
                      ? "—"
                      : r.age < 60
                        ? Math.floor(r.age) + "m"
                        : r.age < 1440
                          ? Math.floor(r.age / 60) + "h"
                          : Math.floor(r.age / 1440) + "d"}
                  </td>
                  <td>{r.price ? "$" + r.price : "—"}</td>
                  <td
                    className={
                      r.change == null ? "" : r.change < 0 ? "down" : "up"
                    }
                  >
                    {r.change == null ? "—" : r.change + "%"}
                  </td>
                  <td>{usd(r.volume)}</td>
                  <td>
                    {r.buys ?? "—"} / {r.sells ?? "—"}
                  </td>
                  <td>{usd(r.liquidity)}</td>
                  <td>{usd(r.cap)}</td>
                  <td>
                    <span className={r.state}>{r.state}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!visible.length && (
            <center>{scan ? "No matching tokens" : status}</center>
          )}
        </div>
        <p>Market filters only · No orders · Sources: Raydium & DEX Screener</p>
      </main>
    </>
  );
}
