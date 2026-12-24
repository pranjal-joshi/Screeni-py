"""Checks that an installed or packaged copy really works, without a screen, an account or your data folder."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path


def _market():
    import numpy as np
    import pandas as pd

    from momentum.data import MarketData, Quality
    closes = np.r_[np.linspace(80, 200, 260), np.linspace(200, 180, 10), np.linspace(180, 199, 20)]
    bars = pd.DataFrame({"Open": closes, "High": closes * 1.01, "Low": closes * 0.99, "Close": closes, "Volume": 1e6},
                        index=pd.bdate_range(end="2026-01-30", periods=len(closes)))
    info = pd.DataFrame({"Symbol": ["TEST"], "Company": ["Self-test"], "Industry": ["None"]})
    return MarketData({"TEST": bars}, info, None, "", Quality(1, 1), bars.index[-1], False, {})


async def _screens() -> None:
    from momentum.scan import inspect
    from tui import app
    market = _market()
    app.load_market, app.tick_sizes, app.latest_release = lambda *_, **__: market, lambda: {"TEST": 0.05}, lambda: None
    terminal = app.Terminal()
    async with terminal.run_test(size=(160, 45)) as pilot:
        for _ in range(100):
            await pilot.pause(0.1)
            if terminal.market:
                break
        terminal.choose(inspect("TEST", market))
        await pilot.pause()
        assert terminal.plan and terminal.plan.quantity > 0, "no trade plan"
        await pilot.press("p")
        assert [t.mode for t in terminal.journal.all()] == ["PAPER"], "paper trade not saved"
        for key in "jhw":
            await pilot.press(key)
        assert "TEST" in terminal.export_screenshot(), "chart not drawn"


def _cache() -> None:
    from momentum import data
    now = data.now_ist()
    data._write_cache(_market().bars, now)
    assert len(data._read_cache(now)["TEST"]) == 290, "price cache lost rows"


def _network() -> str:
    """Kite and Yahoo use separate TLS libraries, and packaging can break either."""
    from momentum.data import download_bars
    from momentum.desk import tick_sizes
    return f"{len(tick_sizes()):,} Kite instruments, {len(download_bars(['RELIANCE']).get('RELIANCE', []))} Yahoo candles"


def main() -> None:
    before = os.environ.get("SCREENIPY_HOME")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        os.environ["SCREENIPY_HOME"] = str(Path(folder))
        try:
            import mcp.client.streamable_http  # noqa: F401 - needed for Kite, and only loaded on use
            _cache()
            asyncio.run(_screens())
            try:
                network = _network()
            except Exception as exc:        # a data source being down does not make the build bad
                network = f"NOT CHECKED: {type(exc).__name__}: {exc}"
        finally:
            os.environ.pop("SCREENIPY_HOME")
            if before is not None:
                os.environ["SCREENIPY_HOME"] = before
    print(f"Self-test passed on Python {sys.version.split()[0]}. Network: {network}".encode("ascii", "replace").decode())
