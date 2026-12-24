"""Indicators over chronologically ordered daily bars. No function looks ahead."""
from dataclasses import dataclass

import numpy as np
import pandas as pd


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    change = close.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    return 100 * gain / (gain + loss).replace(0, np.nan)


def atr(bars: pd.DataFrame, length: int = 14) -> pd.Series:
    previous = bars["Close"].shift()
    span = pd.concat([bars["High"] - bars["Low"], (bars["High"] - previous).abs(),
                      (bars["Low"] - previous).abs()], axis=1).max(axis=1)
    return span.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def enrich(bars: pd.DataFrame) -> pd.DataFrame:
    out = bars.copy()
    close, volume = out["Close"], out["Volume"]
    out["EMA10"] = close.ewm(span=10, adjust=False, min_periods=10).mean()
    out["EMA20"] = close.ewm(span=20, adjust=False, min_periods=20).mean()
    for length in (44, 50, 150, 200):
        out[f"SMA{length}"] = close.rolling(length).mean()
    out["RSI"] = rsi(close)
    out["ATR"] = atr(out)
    # Average volume excludes the current bar, so a spike does not dilute its own ratio.
    out["VolAvg"] = volume.rolling(50, min_periods=20).mean().shift()
    out["RelVol"] = volume / out["VolAvg"].replace(0, np.nan)
    out["High52"] = out["High"].rolling(252, min_periods=120).max()
    out["Low52"] = out["Low"].rolling(252, min_periods=120).min()
    out["Turnover"] = (close * volume).rolling(20, min_periods=10).median()
    return out


RS_WEIGHTS = ((63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2))


def rs_raw(close: pd.Series) -> pd.Series:
    """Weighted 3/6/9/12-month return, with the latest quarter counted double."""
    return sum(weight * close.pct_change(days, fill_method=None) for days, weight in RS_WEIGHTS)


def rs_ratings(bars: dict[str, pd.DataFrame]) -> dict[str, float]:
    """1-99 percentile rank within the scanned universe. Names under a year old get none."""
    raw = pd.Series({s: rs_raw(b["Close"]).iloc[-1] for s, b in bars.items() if len(b) > 252}, dtype=float).dropna()
    if len(raw) < 2:
        return {}
    return (1 + 98 * (raw.rank() - 1) / (len(raw) - 1)).round().to_dict()


@dataclass(frozen=True)
class VolumeProfile:
    edges: np.ndarray
    volume: np.ndarray
    poc: float
    value_low: float
    value_high: float


def volume_profile(bars: pd.DataFrame, bins: int = 24, value_area: float = 0.70) -> VolumeProfile:
    """Approximate profile: daily volume is spread evenly over each bar's high-low range."""
    low, high = bars["Low"].to_numpy(), bars["High"].to_numpy()
    volume = bars["Volume"].to_numpy()
    bottom, top = float(low.min()), float(high.max())
    if top <= bottom:
        top = bottom * 1.001
    edges = np.linspace(bottom, top, bins + 1)
    overlap = np.minimum(high[:, None], edges[1:]) - np.maximum(low[:, None], edges[:-1])
    overlap = np.clip(overlap, 0, None)
    spans = overlap.sum(axis=1)
    flat = spans <= 0
    if flat.any():
        # Limit-locked bars have no range; put their volume in the bin holding the price.
        slot = np.clip(np.searchsorted(edges, low[flat], side="right") - 1, 0, bins - 1)
        overlap[np.where(flat)[0], slot] = 1
        spans = overlap.sum(axis=1)
    profile = (overlap / spans[:, None] * volume[:, None]).sum(axis=0)
    poc = int(profile.argmax())
    first = last = poc
    covered, target = profile[poc], profile.sum() * value_area
    while covered < target and (first > 0 or last < bins - 1):
        below = profile[first - 1] if first > 0 else -1
        above = profile[last + 1] if last < bins - 1 else -1
        if above >= below:
            last += 1
            covered += above
        else:
            first -= 1
            covered += below
    return VolumeProfile(edges, profile, float((edges[poc] + edges[poc + 1]) / 2), float(edges[first]), float(edges[last + 1]))
