"""Made-up price histories, each built to pass some classic screens and fail others.

Kept in its own small module because the screener's worker processes import it.
"""
import numpy as np
from momentum_helpers import bars_from

RISING = np.linspace(1e6, 1.2e6, 300)       # so that the last day is never the quietest
STEADY = 100 + 0.4 * np.sin(np.arange(300) / 3)


def _quiet():
    """Goes nowhere, on its lowest volume in months."""
    return bars_from(STEADY, np.r_[np.linspace(2e6, 1.5e6, 299), 5e5])


def _breakout():
    """The same range, then a strong day on four times the volume."""
    return bars_from(np.r_[STEADY[:-1], 103.5], np.r_[np.full(299, 1e6), 4e6])


def _rally():
    """Up almost every day: a wide range and a high RSI."""
    return bars_from(np.r_[np.full(240, 100.0) + STEADY[:240] - 100, np.linspace(101, 170, 60)], RISING)


def _slide():
    """Down almost every day."""
    return bars_from(np.r_[np.full(240, 200.0) + STEADY[:240] - 100, np.linspace(198, 110, 60)], RISING)


def _inside():
    """An advance with rising peaks, one wide day, then five days inside that day's range."""
    bars = bars_from(np.r_[60 + STEADY[:240] - 100, np.linspace(60, 100, 54) + 1.5 * np.sin(np.arange(54)), 101, 101.2, 100.9, 101.1, 100.8, 101.0], spread=0.001)
    bars.iloc[-6, bars.columns.get_indexer(["High", "Low"])] = 104.0, 97.0
    return bars


PRICES = {"QUIET": _quiet, "BREAKOUT": _breakout, "RALLY": _rally, "SLIDE": _slide, "INSIDE": _inside}


class SavedFetcher:
    """Stands in for the network: same calls, same newest-last frame, no waiting."""

    def __init__(self, symbols):
        self.symbols = symbols

    def fetchStockCodes(self, tickerOption, proxyServer=None):
        return list(self.symbols)

    def fetchStockData(self, stockCode, *args, **kwargs):
        if stockCode not in PRICES:
            raise ValueError(stockCode)
        return PRICES[stockCode](), None
