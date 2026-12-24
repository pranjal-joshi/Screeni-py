"""Rank a universe and collect the active momentum setups."""
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd

from momentum.data import MarketData, session_fraction
from momentum.indicators import enrich, rs_ratings
from momentum.patterns import DETECTORS, MA44, Setup, scale, trend_template

MIN_RISK, MAX_RISK = 0.5, 12.0      # % between entry and stop that is worth showing
MIN_TURNOVER = 5e7                  # Rs. 5 crore median daily turnover


@dataclass
class Candidate:
    symbol: str
    company: str
    industry: str
    price: float
    change: float
    rs: Optional[float]
    trend: dict[str, bool]
    setups: list[Setup]
    score: float
    rel_volume: float
    delivery: Optional[float]
    turnover: float
    bars: pd.DataFrame

    @property
    def leader(self) -> bool:
        return all(self.trend.values()) and (self.rs or 0) >= 70

    @property
    def setup(self) -> Setup:
        return self.setups[0]


@dataclass
class Regime:
    name: str
    label: str
    breadth: float
    detail: str


def market_regime(market: MarketData, frames: dict[str, pd.DataFrame]) -> Regime:
    above = [b["Close"].iloc[-1] > b["SMA50"].iloc[-1] for b in frames.values() if len(b) >= 50]
    breadth = 100 * float(np.mean(above)) if above else float("nan")
    if market.benchmark is None or len(market.benchmark) < 200:
        return Regime("Index", "Unknown", breadth, "index history unavailable")
    last = enrich(market.benchmark).iloc[-1]
    if last["Close"] > last["SMA50"] > last["SMA200"]:
        label = "Uptrend"
    elif last["Close"] < last["SMA50"] and last["Close"] < last["SMA200"]:
        label = "Downtrend"
    else:
        label = "Mixed"
    return Regime(market.benchmark_name, label, breadth,
                  f"{last['Close']:,.0f} vs 50d {last['SMA50']:,.0f}, 200d {last['SMA200']:,.0f}")


def project_volume(frame: pd.DataFrame, fraction: float) -> pd.DataFrame:
    """Scale a part-session's volume to a full day so that ratios mean the same thing intraday."""
    frame = frame.copy()
    frame.iloc[-1, frame.columns.get_loc("Volume")] /= max(fraction, 0.15)
    return frame


def score(rs: Optional[float], trend: dict[str, bool], setup: Setup, rel_volume: float) -> float:
    """Sort key only. It is not a probability and has not been calibrated against returns."""
    return (0.40 * (rs or 0) + 0.25 * 100 * np.mean(list(trend.values())) + 0.25 * setup.quality
            + 0.10 * scale(rel_volume, 0.5, 2.5))


def _candidate(symbol: str, frame: pd.DataFrame, setups: list[Setup], rs: Optional[float], market: MarketData,
               info: Optional[pd.DataFrame]) -> Candidate:
    last, trend = frame.iloc[-1], trend_template(frame)
    rel_volume = float(last["RelVol"]) if np.isfinite(last["RelVol"]) else 0.0
    setups = sorted(setups, key=lambda s: (s.kind != MA44, score(rs, trend, s, rel_volume)), reverse=True)
    known = info is not None and symbol in info.index
    return Candidate(
        symbol=symbol, company=str(info.at[symbol, "Company"]) if known else symbol,
        industry=str(info.at[symbol, "Industry"]) if known else "", price=float(last["Close"]),
        change=float(frame["Close"].pct_change().iloc[-1] * 100), rs=rs, trend=trend, setups=setups,
        score=float(score(rs, trend, setups[0], rel_volume)), rel_volume=rel_volume,
        delivery=market.delivery.get(symbol), turnover=float(np.nan_to_num(last["Turnover"])), bars=frame)


def _find_setups(frame: pd.DataFrame) -> list[Setup]:
    found = (detect(frame) for detect in DETECTORS.values())
    return [s for s in found if s is not None and MIN_RISK <= s.risk_pct <= MAX_RISK]


def _frame(bars: pd.DataFrame, market: MarketData) -> pd.DataFrame:
    if market.live and bars.index[-1] == market.asof:
        bars = project_volume(bars, session_fraction())
    return enrich(bars)


def inspect(symbol: str, market: MarketData, rs: Optional[float] = None) -> Candidate:
    """One symbol on request, whether or not it has a setup."""
    frame = _frame(market.bars[symbol], market)
    if len(frame) < 30:
        raise ValueError(f"{symbol} has only {len(frame)} days of history")
    setups = _find_setups(frame) if len(frame) >= 80 else []
    if not setups:
        last = frame.iloc[-1]
        entry = float(frame["High"].iloc[-20:].max())
        setups = [Setup("No setup", "Waiting", entry, float(entry - 2 * last["ATR"]), 0.0,
                        "20-day high and a 2 ATR stop, for reference only")]
    info = market.info.set_index("Symbol") if len(market.info) else None
    return _candidate(symbol, frame, setups, rs, market, info)


def scan(market: MarketData) -> tuple[list[Candidate], Regime]:
    info = market.info.set_index("Symbol") if len(market.info) else None
    ratings = rs_ratings(market.bars)
    frames, found = {}, []
    for symbol, bars in market.bars.items():
        frame = frames[symbol] = _frame(bars, market)
        # A name that did not trade in the latest session has no signal today.
        if len(frame) < 80 or frame.index[-1] != market.asof or not frame["Turnover"].iloc[-1] >= MIN_TURNOVER:
            continue
        setups = _find_setups(frame)
        if setups:
            found.append(_candidate(symbol, frame, setups, ratings.get(symbol), market, info))
    found.sort(key=lambda c: c.score, reverse=True)
    return found, market_regime(market, frames)
