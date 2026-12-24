"""Momentum setups. Each detector reads the final bar of an enriched, ascending frame.

A detector returns a Setup with a concrete entry and an invalidation price, or None.
"""
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Contraction:
    peak_at: int
    low_at: int
    peak: float
    low: float

    @property
    def depth(self) -> float:
        return 1 - self.low / self.peak


@dataclass(frozen=True)
class Setup:
    kind: str
    status: str           # "Triggered" or "Waiting"
    entry: float          # breakout level, or the last price when already triggered
    stop: float
    quality: float        # 0-100, setup-specific
    note: str
    contractions: tuple[Contraction, ...] = field(default=())

    @property
    def risk_pct(self) -> float:
        return (self.entry - self.stop) / self.entry * 100


def scale(value: float, low: float, high: float) -> float:
    """Map low..high to 0..100; high may be the smaller number."""
    if not np.isfinite(value):
        return 0.0
    return float(np.clip((value - low) / (high - low), 0, 1) * 100)


TREND_RULES = (
    ("Close > 50 SMA", lambda b, p: b["Close"] > b["SMA50"]),
    ("50 > 150 SMA", lambda b, p: b["SMA50"] > b["SMA150"]),
    ("150 > 200 SMA", lambda b, p: b["SMA150"] > b["SMA200"]),
    ("200 SMA rising 1 mo", lambda b, p: b["SMA200"] > p["SMA200"]),
    ("≥30% above 52w low", lambda b, p: b["Close"] >= 1.30 * b["Low52"]),
    ("Within 25% of 52w high", lambda b, p: b["Close"] >= 0.75 * b["High52"]),
)


def trend_template(bars: pd.DataFrame) -> dict[str, bool]:
    """Minervini's trend template, apart from relative strength, which needs the universe."""
    if len(bars) < 222:
        return {name: False for name, _ in TREND_RULES}
    last, month_ago = bars.iloc[-1], bars.iloc[-22]
    return {name: bool(rule(last, month_ago)) for name, rule in TREND_RULES}


MIN_PULLBACK = 5        # sessions; a candle or two under a high is not a contraction


def _contractions(high: np.ndarray, low: np.ndarray, threshold: float) -> list[Contraction]:
    """Peak-to-trough swings starting at index 0, which must be the base high.

    A swing ends once price has rebounded by `threshold`; the final one may still be open.
    """
    found = []
    peak_at = low_at = 0
    peak, trough = high[0], low[0]
    falling = True
    for i in range(1, len(high)):
        if falling:
            if low[i] < trough:
                trough, low_at = low[i], i
            elif high[i] >= trough * (1 + threshold) and 1 - trough / peak >= threshold:
                found.append(Contraction(peak_at, low_at, peak, trough))
                falling, peak, peak_at = False, high[i], i
        elif high[i] > peak:
            peak, peak_at = high[i], i
        elif low[i] <= peak * (1 - threshold):
            falling, trough, low_at = True, low[i], i
    if falling and 1 - trough / peak >= threshold:
        found.append(Contraction(peak_at, low_at, peak, trough))
    elif not falling and len(high) - 1 - peak_at >= MIN_PULLBACK:
        # Too shallow to reach the threshold, but old enough to be a pullback: the tightest one.
        after = low[peak_at + 1:]
        found.append(Contraction(peak_at, peak_at + 1 + int(after.argmin()), peak, float(after.min())))
    return found


def _vcp_base(bars: pd.DataFrame) -> Optional[tuple[tuple[Contraction, ...], float, float]]:
    """Contractions (indices into `bars`), pivot and dry-up ratio of a base ending on the last bar."""
    window = bars.iloc[-130:]
    high, low = window["High"].to_numpy(), window["Low"].to_numpy()
    volume = window["Volume"].to_numpy()
    offset = len(bars) - len(window)
    if len(window) < 60:
        return None
    start = int(high.argmax())
    length = len(window) - start
    if length < 15:
        return None
    atr_pct = float(window["ATR"].iloc[-1] / window["Close"].iloc[-1])
    threshold = float(np.clip(1.5 * atr_pct, 0.03, 0.08))
    swings = _contractions(high[start:], low[start:], threshold)
    if len(swings) < 2 or not 0.08 <= swings[0].depth <= 0.35:
        return None
    # Read from the right edge: keep the run of contractions that tighten into today.
    run = [swings[-1]]
    for earlier in reversed(swings[:-1]):
        if earlier.depth * 0.85 < run[0].depth or earlier.low > run[0].low * 1.02:
            break
        run.insert(0, earlier)
    if len(run) < 2 or len(run) > 6 or run[-1].depth > 0.12:
        return None
    # The base low must hold, and resistance must be flat enough to define one pivot.
    if low[start + run[-1].low_at:].min() < run[0].low or run[-1].peak < 0.90 * high[start]:
        return None
    average = window["VolAvg"].iloc[-1]
    dry_up = float(np.mean(volume[-10:]) / average) if average > 0 else np.nan
    if not dry_up <= 1.0:
        return None
    shifted = tuple(Contraction(c.peak_at + start + offset, c.low_at + start + offset, float(c.peak), float(c.low))
                    for c in run)
    return shifted, shifted[-1].peak, dry_up


def detect_vcp(bars: pd.DataFrame) -> Optional[Setup]:
    """Volatility contraction: each pullback shallower than the last, on drying volume."""
    if len(bars) < 80:
        return None
    last = bars.iloc[-1]
    # Test the base as it stood before up to three breakout bars, then as it stands now.
    for ago in (0, 1, 2, 3):
        base = _vcp_base(bars.iloc[:len(bars) - ago] if ago else bars)
        if base is None:
            continue
        swings, pivot, dry_up = base
        after = bars.iloc[len(bars) - ago:]
        if ago:
            crossed = after["Close"].iloc[0] > pivot and after["Close"].min() > pivot * 0.99
            if not crossed or after["RelVol"].max() < 1.4 or last["Close"] > pivot * 1.05:
                continue
        elif last["Close"] > pivot or last["Close"] < pivot * 0.92:
            continue
        final = swings[-1]
        depths = " → ".join(f"{c.depth * 100:.0f}%" for c in swings)
        quality = (0.35 * scale(final.depth, 0.12, 0.03) + 0.25 * scale(final.depth / swings[0].depth, 0.85, 0.25)
                   + 0.25 * scale(dry_up, 1.0, 0.5) + 0.15 * scale(len(swings), 1, 4))
        return Setup("VCP", "Triggered" if ago else "Waiting", float(last["Close"]) if ago else pivot,
                     final.low, quality, f"{len(swings)}T {depths}, volume {dry_up:.2f}x", swings)
    return None


def detect_breakout(bars: pd.DataFrame) -> Optional[Setup]:
    """First close above a 50-day high out of a tight range, on real volume."""
    if len(bars) < 80:
        return None
    last, prior = bars.iloc[-1], bars.iloc[:-1]
    level = float(prior["High"].iloc[-50:].max())
    span = last["High"] - last["Low"]
    if not (last["Close"] > level and last["RelVol"] >= 1.5 and last["Close"] > last["Open"] and span > 0):
        return None
    position = (last["Close"] - last["Low"]) / span
    recent = prior.iloc[-15:]
    tightness = float(recent["High"].max() / recent["Low"].min() - 1)
    if position < 0.6 or tightness > 0.18 or last["Close"] > level * 1.06:
        return None
    stop = max(float(last["Low"]), float(last["Close"] - 2 * last["ATR"]))
    quality = 0.4 * scale(last["RelVol"], 1.5, 4) + 0.35 * scale(tightness, 0.18, 0.05) + 0.25 * scale(position, 0.6, 1)
    return Setup("Breakout", "Triggered", float(last["Close"]), stop, quality,
                 f"50d high {level:.2f}, {last['RelVol']:.1f}x volume, {tightness * 100:.0f}% base")


def detect_pocket_pivot(bars: pd.DataFrame) -> Optional[Setup]:
    """Up day whose volume beats every down day of the last ten sessions, near the averages."""
    if len(bars) < 80:
        return None
    last = bars.iloc[-1]
    change = bars["Close"].diff()
    recent = bars.iloc[-11:-1]
    down = recent["Volume"][change.iloc[-11:-1] < 0]
    if not len(down) or not (change.iloc[-1] > 0 and last["Volume"] > down.max() and last["RelVol"] >= 1.0):
        return None
    support = float(last["EMA10"])
    near = last["Low"] <= support * 1.02 and last["Close"] > support
    if not (near and last["Close"] > last["SMA50"] and last["Close"] <= last["EMA20"] * 1.08):
        return None
    stop = min(float(last["Low"]), float(last["EMA20"])) * 0.995
    ratio = float(last["Volume"] / down.max())
    quality = (0.4 * scale(ratio, 1, 2.5) + 0.3 * scale(last["RelVol"], 1, 3)
               + 0.3 * scale(last["Close"] / last["EMA10"] - 1, 0.06, 0.0))
    return Setup("Pocket Pivot", "Triggered", float(last["Close"]), stop, quality,
                 f"{ratio:.1f}x the largest down-day volume")


def detect_pullback(bars: pd.DataFrame) -> Optional[Setup]:
    """Quiet pullback to a rising 20 EMA after a fresh 50-day high."""
    if len(bars) < 80:
        return None
    last = bars.iloc[-1]
    high50 = bars["High"].iloc[-50:]
    since_high = len(high50) - 1 - int(high50.to_numpy().argmax())
    retrace = 1 - last["Close"] / high50.max()
    if not (3 <= since_high <= 15 and 0.03 <= retrace <= 0.12 and last["EMA20"] > bars["EMA20"].iloc[-6]):
        return None
    touched = bars["Low"].iloc[-3:].min() <= last["EMA20"] * 1.01
    quiet = float(bars["Volume"].iloc[-3:].mean() / last["VolAvg"]) if last["VolAvg"] > 0 else np.nan
    if not (touched and last["Close"] >= last["EMA20"] * 0.99 and quiet <= 0.9):
        return None
    entry = float(last["High"])
    stop = min(float(bars["Low"].iloc[-3:].min()), float(last["EMA20"] - last["ATR"]))
    quality = 0.5 * scale(quiet, 0.9, 0.4) + 0.5 * scale(retrace, 0.12, 0.03)
    return Setup("EMA Pullback", "Waiting", entry, stop, quality,
                 f"{retrace * 100:.1f}% off high, volume {quiet:.2f}x")


def detect_squeeze(bars: pd.DataFrame) -> Optional[Setup]:
    """Bollinger bands inside Keltner channels near the highs: volatility about to expand."""
    if len(bars) < 80:
        return None
    close = bars["Close"].iloc[-40:]
    middle, deviation = close.rolling(20).mean(), close.rolling(20).std(ddof=0)
    on = (2 * deviation < 1.5 * bars["ATR"].iloc[-40:]).iloc[-20:]
    run = 0
    for value in reversed(on.tolist()):
        if not value:
            break
        run += 1
    last = bars.iloc[-1]
    pivot = float(bars["High"].iloc[-10:].max())
    if run < 5 or last["Close"] < middle.iloc[-1] or last["Close"] < 0.90 * last["High52"] or last["Close"] < pivot * 0.95:
        return None
    ratio = float(2 * deviation.iloc[-1] / (1.5 * last["ATR"]))
    quality = 0.5 * scale(run, 4, 15) + 0.5 * scale(ratio, 1.0, 0.5)
    return Setup("Squeeze", "Waiting", pivot, float(bars["Low"].iloc[-10:].min()), quality, f"on for {run} days")


MA44 = "44 MA"


def detect_ma44(bars: pd.DataFrame) -> Optional[Setup]:
    """Green candle that tests a rising 44-day average and closes above it.

    After Siddharth Bhanushali's 44 MA strategy, from second-hand descriptions: "rising" and "near" have no
    published definition, so those numbers are ours. In our 8-year test on Nifty 500 it did no better than
    the same candle far from the average, and the usual stop at the candle's low did worse than this wider one.
    """
    if len(bars) < 80:
        return None
    last, average = bars.iloc[-1], bars["SMA44"]
    now = float(average.iloc[-1])
    slope = now / average.iloc[-21] - 1
    if not (now > average.iloc[-6] > average.iloc[-11] and slope > 0.02 and last["Close"] > last["Open"]):
        return None
    if not (0.97 * now <= last["Low"] <= 1.01 * now and now < last["Close"] <= 1.05 * now):
        return None
    stop = float(bars["Low"].iloc[-2:].min() - 0.5 * last["ATR"])
    quality = 0.5 * scale(slope, 0.02, 0.10) + 0.5 * scale(last["Close"] / now, 1.05, 1.0)
    return Setup(MA44, "Waiting", float(last["High"]), stop, quality,
                 f"44-day average up {slope * 100:.1f}% in a month. No proven edge in our 8-year test")


DETECTORS = {
    "VCP": detect_vcp,
    "Breakout": detect_breakout,
    "Pocket Pivot": detect_pocket_pivot,
    "EMA Pullback": detect_pullback,
    "Squeeze": detect_squeeze,
    MA44: detect_ma44,
}
