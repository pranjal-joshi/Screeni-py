"""Shared setup for the momentum tests."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SRC = str(Path(__file__).resolve().parents[1] / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)


def bars_from(closes, volumes=None, spread=0.005, end="2026-12-23"):
    closes = np.asarray(closes, dtype=float)
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({
        "Open": opens, "High": np.maximum(opens, closes) * (1 + spread), "Low": np.minimum(opens, closes) * (1 - spread),
        "Close": closes, "Volume": np.full(len(closes), 1e6) if volumes is None else np.asarray(volumes, dtype=float),
    }, index=pd.bdate_range(end=end, periods=len(closes)))


def base(depths, volumes, legs=10):
    """A year-long advance to 200, then pullbacks of the given depths, each recovering to about 199."""
    path, volume = list(np.linspace(80, 200, 260)), [1e6] * 260
    for depth, amount in zip(depths, volumes):
        low = 200 * (1 - depth)
        path += list(np.linspace(path[-1], low, legs + 1)[1:]) + list(np.linspace(low, 199, legs + 1)[1:])
        volume += [amount] * (2 * legs)
    path += [197.5, 197, 197.5]
    volume += [volumes[-1]] * 3
    return path, volume
