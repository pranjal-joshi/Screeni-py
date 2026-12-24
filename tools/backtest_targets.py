"""Compare ways of choosing a profit target on the same past trades.

    uv run python tools/backtest_targets.py --universe "Nifty 500" --years 8

Trades: what the terminal shows by default (leaders with a setup, best setup per stock), entered the
way it orders: a stop-limit above the market or a limit at the last close, good for 5 sessions. The
stop is the setup's. Every method exits the SAME trades, so rows differ only by the target.

  R        mean result per trade in units of the planned risk, after 0.3% costs
  vs 2R    difference from the current rule on the same trades; t is over months, not trades
  hit      % of trades that reached the target before the stop
  chance   % a coin-flip market would give for targets that far away: risk / (risk + reward)
  R/20d    result per 20 sessions of money tied up
  own      % of trades where the method found a level itself; the others use 2R

Pessimistic where daily bars are ambiguous: stop before target on the same day, no target on the
entry day. Trades still open after 60 sessions are closed. Today's index members are used for past
dates, so survivorship inflates every absolute number. Compare rows; do not trust levels.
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
from momentum.indicators import enrich, rs_raw, volume_profile  # noqa: E402
from momentum.paths import cache_dir  # noqa: E402
from momentum.patterns import DETECTORS, trend_template  # noqa: E402
from momentum.risk import LIMIT_BUFFER  # noqa: E402
from momentum.scan import MIN_TURNOVER, score  # noqa: E402

HOLD, FILL_WINDOW, COST, GAP = 60, 5, 0.003, 10
MIN_RISK, MAX_RISK = 0.5, 10.0


def levels(bars, setup, limit):
    """Price-action levels above the entry, from bars up to the signal day only. None if there is none."""
    year, last = bars.iloc[-252:], bars.iloc[-1]
    high, low, atr = year["High"].to_numpy(), year["Low"].to_numpy(), float(last["ATR"])
    floor, found = limit + 0.5 * atr, {}
    # Swing highs, each confirmed by five lower bars on both sides
    pivots = [high[k] for k in range(5, len(high) - 5) if high[k] == high[k - 5:k + 6].max() and high[k] > floor]
    found["Resistance"] = min(pivots) - 0.25 * atr if pivots else None
    shape = volume_profile(year, bins=40)
    middle, volume = (shape.edges[:-1] + shape.edges[1:]) / 2, shape.volume
    nodes = [middle[k] for k in range(1, len(middle) - 1) if middle[k] > floor
             and volume[k] >= volume.mean() and volume[k] >= volume[k - 1] and volume[k] >= volume[k + 1]]
    found["Volume node"] = min(nodes) if nodes else None
    if setup.contractions:
        height = setup.contractions[0].peak - setup.contractions[0].low
    else:
        height = float(high[-30:].max() - low[-30:].min())
    found["Measured move"] = setup.entry + height
    # The last rally, repeated from the low that followed it
    top = len(high) - 60 + int(high[-60:].argmax())
    start = float(low[max(0, top - 60):top + 1].min())
    found["Prior swing"] = float(low[top:].min()) + high[top] - start
    found["52-week high"] = float(high.max()) - 0.25 * atr if high.max() > floor else None
    return {name: value if value is not None and value > floor else None for name, value in found.items()}


def targets(bars, setup, limit):
    risk, atr = limit - setup.stop, float(bars["ATR"].iloc[-1])
    found = levels(bars, setup, limit)
    out = {f"{r:g}R": limit + r * risk for r in (1, 1.5, 2, 3, 4)}
    out.update({f"{n} ATR": limit + n * atr for n in (3, 5, 8)})
    out.update(found)
    # Where most levels agree within one ATR, no further than eight ATR; the nearest wins a tie
    near = sorted(v for v in found.values() if v is not None and v <= limit + 8 * atr)
    votes = [sum(abs(v - w) <= atr for w in near) for v in near]
    out["Cluster"] = near[int(np.argmax(votes))] if near else None
    out["Cluster, 2+ agree"] = out["Cluster"] if votes and max(votes) >= 2 else None
    return out


def enter(o, h, l, i, setup, limit, waiting):
    """(session, price) of the fill, or None."""
    for j in range(i + 1, i + 1 + FILL_WINDOW):
        if waiting:
            if h[j] >= setup.entry:
                if o[j] <= limit:
                    return j, max(o[j], setup.entry)
                if l[j] <= limit:
                    return j, limit
        elif l[j] <= limit:
            return j, min(o[j], limit)
        if l[j] <= setup.stop:
            return None
    return None


def leave(o, h, l, c, atr, fill, price, stop, target, trail=False):
    """(exit price, sessions held, reached the target)."""
    best = price
    for j in range(fill, fill + HOLD):
        if l[j] <= stop:
            return (stop if j == fill else min(o[j], stop)), j - fill + 1, False
        if target is not None and j > fill and h[j] >= target:
            return max(o[j], target), j - fill + 1, True
        if trail:           # moves after the close, for the next session
            best = max(best, c[j])
            stop = max(stop, best - 3 * atr[j])
    return c[fill + HOLD - 1], HOLD, False


def study(job):
    symbol, bars, ranks = job
    bars = enrich(bars)
    o, h, l, c, atr = (bars[k].to_numpy() for k in ("Open", "High", "Low", "Close", "ATR"))
    past = bars["SMA200"].shift(21)
    leader = ((bars["Close"] > bars["SMA50"]) & (bars["SMA50"] > bars["SMA150"]) & (bars["SMA150"] > bars["SMA200"])
              & (bars["SMA200"] > past) & (bars["Close"] >= 1.3 * bars["Low52"]) & (bars["Close"] >= 0.75 * bars["High52"])
              & (ranks.reindex(bars.index) >= 70) & (bars["Turnover"] >= MIN_TURNOVER)).to_numpy()
    rows, last_seen = [], -99
    for i in np.flatnonzero(leader):
        if i < 260 or i - last_seen < GAP or i + FILL_WINDOW + HOLD + 1 >= len(bars):
            continue
        view = bars.iloc[:i + 1]
        found = [s for s in (detect(view) for detect in DETECTORS.values()) if s and MIN_RISK <= s.risk_pct <= MAX_RISK]
        if not found:
            continue
        rs, trend = float(ranks[bars.index[i]]), trend_template(view)
        setup = max(found, key=lambda s: score(rs, trend, s, float(np.nan_to_num(view["RelVol"].iloc[-1]))))
        last_seen = i
        waiting = setup.entry > c[i]
        limit = setup.entry * (1 + LIMIT_BUFFER) if waiting else setup.entry
        filled = enter(o, h, l, i, setup, limit, waiting)
        if filled is None or filled[1] <= setup.stop:
            continue
        fill, price = filled
        risk = limit - setup.stop

        def add(name, exits, target=None, own=True):
            result = np.mean([(x[0] / price - 1 - COST) for x in exits]) * price / risk
            rows.append((bars.index[i], symbol, setup.kind, name, result, np.mean([x[1] for x in exits]),
                         exits[0][2], (target - limit) / risk if target else np.nan, own))
        run = (o, h, l, c, atr, fill, price, setup.stop)
        aims = targets(view, setup, limit)
        for name, target in aims.items():
            own = target is not None
            target = target if own else aims["2R"]
            add(name, [leave(*run, target)], target, own)
        trailing = leave(*run, None, trail=True)
        add("No target, stop only", [leave(*run, None)])
        add("Trail 3 ATR, no target", [trailing])
        add("Half at 2R, trail rest", [leave(*run, aims["2R"]), trailing], aims["2R"])
        cluster = aims["Cluster"] or aims["2R"]
        add("Half at cluster, trail rest", [leave(*run, cluster), trailing], cluster, aims["Cluster"] is not None)
    return rows


def report(label, table):
    wide = table.pivot(index=["Date", "Symbol"], columns="Method", values="R")
    base, month = wide["2R"], wide.index.get_level_values("Date").to_period("M")
    group, out = table.groupby("Method"), pd.DataFrame()
    out["R"] = group["R"].mean()
    out["median"] = group["R"].median()
    difference = wide.sub(base, axis=0)
    out["vs 2R"] = difference.mean()
    monthly = difference.groupby(month).mean()
    out["t"] = monthly.mean() / monthly.std() * np.sqrt(monthly.count())
    out["win"] = group["R"].apply(lambda x: (x > 0).mean() * 100)
    out["hit"] = group["Hit"].mean() * 100
    out["chance"] = group["Reward"].apply(lambda x: (1 / (1 + x)).mean() * 100)
    out["reward"] = group["Reward"].median()
    out["days"] = group["Days"].mean()
    out["R/20d"] = 20 * out["R"] / out["days"]
    out["own"] = group["Own"].mean() * 100
    print(f"\n== {label}: {len(wide)} trades, {month.nunique()} months")
    print(f"{out.sort_values('R', ascending=False).round(2).to_string()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--universe", default="Nifty 500")
    parser.add_argument("--years", type=int, default=8)
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--save", help="write every simulated trade to this CSV file")
    args = parser.parse_args()
    started = time.time()
    store = cache_dir() / f"backtest_{args.universe.replace(' ', '_')}_{args.years}y.pkl"
    if store.exists():
        bars = pd.read_pickle(store)
    else:
        bars = download_bars(fetch_universe(args.universe)["Symbol"], period=f"{args.years}y")
        pd.to_pickle(bars, store)
    ranks = pd.DataFrame({s: rs_raw(b["Close"]) for s, b in bars.items()}).sort_index().rank(axis=1, pct=True) * 99
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [(s, b, ranks[s]) for s, b in bars.items()]
        rows = [r for part in pool.map(study, jobs, chunksize=4) for r in part]
    table = pd.DataFrame(rows, columns=["Date", "Symbol", "Setup", "Method", "R", "Days", "Hit", "Reward", "Own"])
    if args.save:
        table.to_csv(args.save, index=False)
    trades = table[table.Method == "2R"]
    split = trades["Date"].sort_values().iloc[int(len(trades) * 0.6)]
    report("ALL", table)
    report(f"FIRST 60%, before {split:%d %b %Y}", table[table.Date < split])
    report(f"LAST 40%, from {split:%d %b %Y}", table[table.Date >= split])
    print(f"\n{len(bars)} symbols, {table.Date.min():%b %Y} to {table.Date.max():%b %Y}, {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
