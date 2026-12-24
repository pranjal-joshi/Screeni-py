"""Walk-forward event study of the momentum setups.

    uv run python tools/backtest_momentum.py --universe "Nifty 500" --years 5

Every fifth session, each detector sees only the bars available on that day. Reported:
  excess20   mean 20-session return from the next open, minus the universe average that day
  trade      mean % per simulated trade: enter at the setup's level within 5 sessions (or next
             open if triggered), exit at the stop or after 20 sessions, less 0.3% costs
  t          t-statistic of excess20 over signal dates (not signals, which overlap)

Limits: today's index members are used for past dates, so survivorship inflates every absolute
number, including the baseline. Comparisons between rows are more meaningful than levels.
"""
import argparse
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from momentum.data import download_bars, fetch_universe  # noqa: E402
from momentum.indicators import enrich, rs_raw  # noqa: E402
from momentum.patterns import DETECTORS, trend_template  # noqa: E402
from momentum.paths import cache_dir  # noqa: E402

HOLD, FILL_WINDOW, COST, STEP = 20, 5, 0.3, 5


def simulate(bars, i, setup):
    """Percent result of one trade, or None if the entry was never reached."""
    o, h, l, c = (bars[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    fill = None
    if setup.status == "Triggered":
        fill, price = i + 1, o[i + 1]
    else:
        for j in range(i + 1, i + 1 + FILL_WINDOW):
            if h[j] >= setup.entry:
                fill, price = j, max(o[j], setup.entry)
                break
    if fill is None or price <= setup.stop:
        return None
    for j in range(fill, fill + HOLD):
        # On the fill day the low may precede the entry; assume the worst and count it.
        if l[j] <= setup.stop:
            out = setup.stop if j == fill else min(o[j], setup.stop)
            return (out / price - 1) * 100 - COST
    return (c[fill + HOLD - 1] / price - 1) * 100 - COST


def legacy_detector(source):
    sys.path.insert(0, source)
    import classes.Screener as Screener
    tool = Screener.tools(None)

    def detect(bars):
        view = bars[["Open", "High", "Low", "Close", "Volume"]].iloc[-202:][::-1].copy()
        view.index.name = "Date"
        return tool.validateVCP(view, {}, {})
    return detect


def study(job):
    symbol, bars, rs, dates, legacy_source = job
    bars = enrich(bars)
    detect_legacy = legacy_detector(legacy_source) if legacy_source else None
    positions = {d: i for i, d in enumerate(bars.index)}
    opens, closes = bars["Open"].to_numpy(), bars["Close"].to_numpy()
    rows, last_seen = [], {}
    for date in dates:
        i = positions.get(date)
        if i is None or i < 260 or i + HOLD + FILL_WINDOW + 1 >= len(bars):
            continue
        forward = (closes[i + HOLD] / opens[i + 1] - 1) * 100
        rows.append((date, symbol, "Universe", forward, np.nan))
        view = bars.iloc[:i + 1]
        leader = all(trend_template(view).values()) and rs.get(date, 0) >= 70
        if leader:
            rows.append((date, symbol, "Leaders (trend + RS≥70)", forward, np.nan))
        names = []
        for name, detect in DETECTORS.items():
            setup = detect(view)
            if setup is not None and 0.5 <= setup.risk_pct <= 10:
                names.append((name + " + leader" if leader else name + " only", simulate(bars, i, setup)))
        if detect_legacy and detect_legacy(view):
            names.append(("Old VCP", None))
        for name, trade in names:
            if i - last_seen.get(name, -99) >= 10:
                last_seen[name] = i
                rows.append((date, symbol, name, forward, np.nan if trade is None else trade))
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--universe", default="Nifty 500")
    parser.add_argument("--years", type=int, default=5)
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--legacy-src", help="src/ of an older checkout, to compare its VCP rule")
    args = parser.parse_args()

    started = time.time()
    store = cache_dir() / f"backtest_{args.universe.replace(' ', '_')}_{args.years}y.pkl"
    if store.exists():
        bars = pd.read_pickle(store)
    else:
        bars = download_bars(fetch_universe(args.universe)["Symbol"], period=f"{args.years}y")
        pd.to_pickle(bars, store)
    print(f"{len(bars)} symbols, {time.time() - started:.0f}s")

    calendar = pd.Series({d: 1 for b in bars.values() for d in b.index}).sort_index().index
    dates = list(calendar[260:-(HOLD + FILL_WINDOW + 1):STEP])
    raw = pd.DataFrame({s: rs_raw(b["Close"]) for s, b in bars.items()}).reindex(dates)
    ranks = raw.rank(axis=1, pct=True) * 99
    jobs = [(s, b, ranks[s].dropna().to_dict(), dates, args.legacy_src) for s, b in bars.items()]
    with ProcessPoolExecutor(args.workers) as pool:
        rows = [r for part in pool.map(study, jobs, chunksize=4) for r in part]
    table = pd.DataFrame(rows, columns=["Date", "Symbol", "Setup", "Forward", "Trade"])
    table["Excess"] = table["Forward"] - table["Date"].map(table[table.Setup == "Universe"].groupby("Date")["Forward"].mean())

    index = enrich(download_bars(["^CRSLDX"], period=f"{args.years}y", suffix="")["^CRSLDX"])
    healthy = ((index["Close"] > index["SMA50"]) & (index["SMA50"] > index["SMA200"])).reindex(calendar).ffill()
    up = table["Date"].map(healthy).fillna(False).astype(bool)

    middle = dates[len(dates) // 2]
    for label, part in (("ALL", table), (f"before {middle:%b %Y}", table[table.Date < middle]),
                        (f"from {middle:%b %Y}", table[table.Date >= middle]),
                        ("Nifty 500 in uptrend (close > 50 > 200 SMA)", table[up]), ("Nifty 500 not in uptrend", table[~up]),
                        (f"uptrend, from {middle:%b %Y}", table[up & (table.Date >= middle)]),
                        (f"not in uptrend, from {middle:%b %Y}", table[~up & (table.Date >= middle)])):
        out = part.groupby("Setup").agg(n=("Forward", "size"), fwd20=("Forward", "mean"), excess20=("Excess", "mean"),
                                        trades=("Trade", "count"), trade=("Trade", "mean"),
                                        win=("Trade", lambda x: (x.dropna() > 0).mean() * 100))
        daily = part.groupby(["Setup", "Date"])["Excess"].mean().groupby("Setup")
        out["t"] = daily.mean() / daily.std() * np.sqrt(daily.count())
        out.loc["Universe", "t"] = np.nan  # zero by construction
        print(f"\n== {label}\n{out.round(2).to_string()}")
    print(f"\n{time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
