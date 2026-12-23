"""Indicators, patterns, data reconciliation, sizing and the classic screener fixes."""
import datetime as dt
from types import SimpleNamespace

import momentum_helpers as helpers
import numpy as np
import pandas as pd
import pytest

from momentum import data
from momentum.indicators import enrich, rs_ratings, rsi, volume_profile
from momentum.patterns import DETECTORS, detect_breakout, detect_vcp, trend_template
from momentum.risk import RiskSettings, build_plan, parse_amount, round_tick
from momentum.scan import inspect, project_volume, scan


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENIPY_HOME", str(tmp_path))


def vcp(depths, volumes):
    return detect_vcp(enrich(helpers.bars_from(*helpers.base(depths, volumes))))


# -- patterns

def test_vcp_accepts_tightening_pullbacks_on_drying_volume():
    setup = vcp((0.20, 0.10, 0.05), (1e6, 7e5, 4e5))
    assert setup and setup.status == "Waiting"
    depths = [c.depth for c in setup.contractions]
    assert depths == sorted(depths, reverse=True) and len(depths) >= 2
    assert 197 < setup.entry < 203 and setup.stop < 197


@pytest.mark.parametrize("depths, volumes", [
    ((0.05, 0.10, 0.20), (1e6, 7e5, 4e5)),      # widening: accepted before v3.1 because of a sorting bug
    ((0.12, 0.12, 0.12), (1e6, 7e5, 4e5)),      # not contracting
    ((0.20, 0.10, 0.05), (5e5, 1e6, 2e6)),      # volume rising into the pivot
    ((0.55, 0.20, 0.05), (1e6, 7e5, 4e5)),      # far too deep
])
def test_vcp_rejects(depths, volumes):
    assert vcp(depths, volumes) is None


def test_vcp_breakout_needs_volume():
    path, volume = helpers.base((0.20, 0.10, 0.05), (1e6, 7e5, 4e5))
    quiet = detect_vcp(enrich(helpers.bars_from(path + [204], volume + [4e5])))
    loud = detect_vcp(enrich(helpers.bars_from(path + [204], volume + [3e6])))
    assert quiet is None
    assert loud and loud.status == "Triggered" and loud.entry == 204


def test_breakout():
    flat = list(np.linspace(80, 200, 200)) + [198, 200] * 15
    bars = helpers.bars_from(flat + [206], [1e6] * len(flat) + [3e6])
    assert detect_breakout(enrich(bars)).status == "Triggered"
    assert detect_breakout(enrich(helpers.bars_from(flat + [206]))) is None


def test_no_lookahead():
    """Adding future bars must not change what a detector said about the past."""
    rng = np.random.default_rng(7)
    bars = helpers.bars_from(100 * np.exp(np.cumsum(rng.normal(0.0015, 0.018, 420))), rng.uniform(5e5, 2e6, 420))
    full = enrich(bars)
    for cut in range(300, 420, 7):
        for detect in DETECTORS.values():
            assert detect(full.iloc[:cut]) == detect(enrich(bars.iloc[:cut]))


def test_detectors_survive_bad_histories():
    for closes in ([10.0] * 300, [10.0] * 5, [100.0] * 100 + [1.0] * 100):
        for volumes in (None, [0] * len(closes)):
            frame = enrich(helpers.bars_from(closes, volumes, spread=0))
            for detect in DETECTORS.values():
                detect(frame)


def test_trend_template():
    assert all(trend_template(enrich(helpers.bars_from(np.linspace(80, 200, 300)))).values())
    assert not any(trend_template(enrich(helpers.bars_from(np.linspace(80, 200, 100)))).values())
    assert not all(trend_template(enrich(helpers.bars_from(np.linspace(200, 80, 300)))).values())


# -- indicators

def test_rs_rating_orders_by_strength_and_skips_young_listings():
    made = {"FAST": np.linspace(50, 200, 300), "SLOW": np.linspace(90, 100, 300), "DOWN": np.linspace(200, 90, 300),
            "NEW": np.linspace(50, 200, 100)}
    ratings = rs_ratings({k: helpers.bars_from(v) for k, v in made.items()})
    assert ratings == {"FAST": 99, "SLOW": 50, "DOWN": 1}


def test_rsi_matches_talib():
    talib = pytest.importorskip("talib")
    close = pd.Series(100 + np.cumsum(np.random.default_rng(1).normal(0, 1, 500)))
    assert rsi(close).iloc[-1] == pytest.approx(talib.RSI(close.to_numpy(), 14)[-1], abs=0.05)


def test_volume_profile_conserves_volume():
    profile = volume_profile(helpers.bars_from([100, 101, 102, 101, 100, 101, 110]), bins=20)
    assert profile.volume.sum() == pytest.approx(7e6)
    assert profile.value_low <= profile.poc <= profile.value_high < 106
    locked = volume_profile(helpers.bars_from([100] * 5, spread=0), bins=10)
    assert locked.volume.sum() == pytest.approx(5e6)


# -- data

BHAV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER
SBIN, EQ, 23-Dec-2026, 100.00, 101.00, 106.00, 99.00, 105.00, 105.00, 103.0, 5000, 1, 1, 2000, 40.00
SPLIT, EQ, 23-Dec-2026, 100.00, 101.00, 106.00, 99.00, 105.00, 105.00, 103.0, 5000, 1, 1, 2000, -
GOLDBOND, GB, 23-Dec-2026, 1.00, 1.00, 1.00, 1.00, 1.00, 1.00, 1.0, 5, 1, 1, 2, 40.00
"""     # noqa: E501


def test_bhavcopy_corrects_and_appends_only_when_histories_agree():
    bhav = data.parse_bhavcopy(BHAV)
    assert list(bhav.index) == ["SBIN", "SPLIT"] and np.isnan(bhav.at["SPLIT", "DeliveryPct"])
    behind = helpers.bars_from([98, 100], end="2026-12-22")
    adjusted = helpers.bars_from([49, 50], end="2026-12-22")        # Yahoo already applied a split
    quality = data.reconcile({"SBIN": behind, "SPLIT": adjusted}, bhav)
    assert behind.index[-1] == pd.Timestamp("2026-12-23") and behind["Close"].iloc[-1] == 105
    assert len(adjusted) == 2 and quality.patched == 1

    wrong = helpers.bars_from([100, 90])
    quality = data.reconcile({"SBIN": wrong}, bhav)
    assert quality.mismatched == ["SBIN"] and wrong["Close"].iloc[-1] == 105 and wrong["Volume"].iloc[-1] == 5000


def test_nse_get_tries_second_host_and_rejects_html(monkeypatch):
    seen = []

    def fake(url, **_):
        seen.append(url)
        ok = "nsearchives" not in url
        return SimpleNamespace(ok=True, status_code=200, text="a,b" if ok else "<html>blocked</html>")
    monkeypatch.setattr(data.requests, "get", fake)
    assert data.nse_get("/x.csv").text == "a,b" and len(seen) == 2


def test_universe_drops_placeholders_and_survives_an_outage(monkeypatch):
    text = "Company Name,Industry,Symbol,Series,ISIN Code\nA Ltd,X,AAA,EQ,1\nDummy,X,DUMMYTATA,EQ,2\n"
    monkeypatch.setattr(data, "nse_get", lambda *_, **__: SimpleNamespace(text=text))
    assert list(data.fetch_universe("Nifty 50")["Symbol"]) == ["AAA"]

    def down(*_, **__):
        raise data.DataError("down")
    monkeypatch.setattr(data, "nse_get", down)
    assert list(data.fetch_universe("Nifty 50")["Symbol"]) == ["AAA"]
    with pytest.raises(data.DataError):
        data.fetch_universe("Nifty 100")


def test_clean_bars_drops_gaps_instead_of_filling():
    frame = helpers.bars_from([10, 11, 12])
    frame.loc[frame.index[1], "Close"] = np.nan
    assert list(data.clean_bars(frame)["Close"]) == [10, 12]


def market_of(**closes):
    bars = {k: helpers.bars_from(*v) if isinstance(v, tuple) else helpers.bars_from(v) for k, v in closes.items()}
    return data.MarketData(bars, pd.DataFrame(columns=["Symbol", "Company", "Industry"]), None, "", data.Quality(),
                           pd.Timestamp("2026-12-23"), False, {})


def test_scan_finds_the_leader_and_ignores_stale_bars():
    path = helpers.base((0.20, 0.10, 0.05), (1e6, 7e5, 4e5))
    market = market_of(GOOD=path, WEAK=np.linspace(200, 90, 300))
    market.bars["OLD"] = helpers.bars_from(*path, end="2026-12-21")
    found, regime = scan(market)
    assert [c.symbol for c in found] == ["GOOD"] and "VCP" in [s.kind for s in found[0].setups]
    assert regime.label == "Unknown"
    assert inspect("WEAK", market).setup.kind == "No setup"


def test_part_session_volume_is_projected():
    bars = helpers.bars_from([10, 11], [1e6, 2e5])
    assert project_volume(bars, 0.2)["Volume"].iloc[-1] == pytest.approx(1e6) and bars["Volume"].iloc[-1] == 2e5


# -- risk

def test_parse_amount():
    assert parse_amount("1%", 200_000) == 2000 and parse_amount("₹1,500", 1) == 1500 and parse_amount("Rs. 750", 1) == 750
    for bad in ("", "abc", "0", "-5", "nan", "inf%"):
        with pytest.raises(ValueError):
            parse_amount(bad, 1000)


def test_round_tick():
    assert round_tick(100.01, 0.05, True) == 100.05 and round_tick(100.04, 0.05, False) == 100.0
    assert round_tick(100.05, 0.05, True) == 100.05 and round_tick(143_212.3, 5, True) == 143_215


def test_no_plan_ever_exceeds_a_limit():
    rng = np.random.default_rng(3)
    sized = 0
    for _ in range(3000):
        capital, price = 10 ** rng.uniform(4, 7), 10 ** rng.uniform(1, 4.5)
        settings = RiskSettings(capital=capital, risk=f"{rng.uniform(0.1, 4):.2f}%", max_position_pct=rng.uniform(5, 100))
        taken = rng.uniform(0, 0.07) * capital
        cash = rng.uniform(0, 1.5) * capital
        plan = build_plan("X", price, price * rng.uniform(0.98, 1.05), price * rng.uniform(0.85, 0.97), settings,
                          tick=rng.choice([0.01, 0.05, 0.1, 1]), open_risk=taken, cash=cash, turnover=1e8)
        if plan.ok:
            sized += 1
            assert plan.risk <= settings.risk_amount + 0.01
            assert plan.risk + taken <= capital * settings.max_open_risk_pct / 100 + 0.01
            assert plan.value <= capital * settings.max_position_pct / 100 + 0.01 and plan.value <= cash
            assert plan.stop < plan.limit < plan.target and plan.quantity >= 1
    assert sized > 500


def test_plan_blocks():
    settings = RiskSettings(capital=100_000)
    plan = build_plan("X", 100, 102, 95, settings)
    assert plan.ok and plan.order_type == "SL" and plan.limit > plan.entry
    assert build_plan("X", 100, 100, 95, settings).order_type == "LIMIT"
    assert not build_plan("X", 100, 100, 101, settings).ok
    assert not build_plan("X", 100, 100, 80, settings).ok
    assert not build_plan("X", 94, 100, 95, settings).ok
    assert not build_plan("X", 100, 100, 95, settings, open_risk=6000).ok
    assert not build_plan("X", 100, 100, 95, settings, orders_today=5).ok
    assert not build_plan("X", 100, 100, 95, settings, quantity=plan.quantity * 5).ok
    assert build_plan("X", 100, 100, 95, settings, quantity=3).quantity == 3
    for bad in (float("nan"), 0, -1):
        with pytest.raises(ValueError):
            build_plan("X", 100, bad, 95, settings)


def test_settings_reject_reckless_values():
    for values in ({"risk": "6%"}, {"capital": 0}, {"max_position_pct": 150}, {"capital": float("nan")}):
        with pytest.raises(ValueError):
            RiskSettings(**values).validate()


# -- classic screener

@pytest.fixture
def classic():
    import classes.ConfigManager as ConfigManager
    import classes.Fetcher as Fetcher
    import classes.Screener as Screener
    config = ConfigManager.tools()
    return SimpleNamespace(config=config, fetcher=Fetcher.tools(config), screener=Screener.tools(config))


def test_classic_vcp_uses_the_corrected_rule(classic):
    for depths, expected in (((0.20, 0.10, 0.05), True), ((0.05, 0.10, 0.20), False)):
        full, _ = classic.screener.preprocessData(helpers.bars_from(*helpers.base(depths, (1e6, 7e5, 4e5))))
        saved = {}
        assert classic.screener.validateVCP(full, {}, saved) is expected
        assert ("VCP" in saved.get("Pattern", "")) is expected


def test_classic_trend_ignores_price_scale(classic):
    path = np.linspace(100, 110, 30) + np.tile([0, 0.5], 15)
    trends = {classic.screener.findTrend(helpers.bars_from(path * k)[::-1], {}, {}) for k in (0.5, 1, 50)}
    assert len(trends) == 1 and "Up" in trends.pop()


def test_classic_rsi_honours_the_requested_range(classic):
    frame = pd.DataFrame({"RSI": [78.0]})
    assert classic.screener.validateRSI(frame, {}, {}, 60, 85) is True
    assert classic.screener.validateRSI(frame, {}, {}, 40, 70) is False


def test_classic_momentum(classic):
    path = list(np.linspace(80, 100, 260)) + [102, 104, 107]
    _, recent = classic.screener.preprocessData(helpers.bars_from(path, [1e6] * 262 + [2e6]))
    assert classic.screener.validateMomentum(recent, {}, {}) is True
    _, recent = classic.screener.preprocessData(helpers.bars_from(path, [1e6] * 262 + [1e5]))
    assert classic.screener.validateMomentum(recent, {}, {}) is False


def test_classic_history_is_counted_in_sessions(classic, monkeypatch):
    calls = []

    def download(**kwargs):
        calls.append(kwargs)
        frame = helpers.bars_from(np.linspace(80, 100, 450)).assign(**{"Adj Close": 1.0})
        frame.columns = pd.MultiIndex.from_product([frame.columns, ["X.NS"]])
        return frame
    monkeypatch.setattr("classes.Fetcher.yf.download", download)
    classic.fetcher.fetchStockData("X", "300d", "1d", None, None, None, 1, backtestDate=dt.date.today())
    assert calls[0]["period"] == "300d" and "start" not in calls[0]
    past = dt.date.today() - dt.timedelta(days=100)
    bars, _ = classic.fetcher.fetchStockData("X", "300d", "1d", None, None, None, 1, backtestDate=past)
    assert (calls[1]["end"] - calls[1]["start"]).days >= 440 and len(bars) == 300


def test_rate_limited_downloads_are_retried(classic, monkeypatch):
    good = helpers.bars_from(np.linspace(80, 100, 300)).assign(**{"Adj Close": 1.0})
    good.columns = pd.MultiIndex.from_product([good.columns, ["X.NS"]])
    answers = [pd.DataFrame(), good]
    monkeypatch.setattr("classes.Fetcher.yf.download", lambda **_: answers.pop(0) if answers else pd.DataFrame())
    monkeypatch.setattr("classes.Fetcher.time.sleep", lambda _: None)
    fetch = lambda: classic.fetcher.fetchStockData("X", "300d", "1d", None, None, None, 1, backtestDate=dt.date.today())  # noqa
    assert len(fetch()[0]) == 300
    with pytest.raises(Exception, match="X"):
        fetch()

    calls = []

    def batch(tickers, **_):
        calls.append(tickers)
        frame = helpers.bars_from([1, 2, 3])
        return pd.concat({t: frame for t in tickers}, axis=1) if len(calls) > 1 else pd.DataFrame()
    monkeypatch.setattr("yfinance.download", batch)
    monkeypatch.setattr(data.time, "sleep", lambda _: None)
    assert set(data.download_bars(["A", "B"])) == {"A", "B"} and len(calls) == 2


def test_average_lines_are_continuous():
    from tui.chart import _between_bars, _line
    values = np.array([np.nan, np.nan, 5.0, 5.0, 9.0, 2.0])
    columns = _between_bars(values, 3)
    assert len(columns) == 16 and np.isnan(columns[:6]).all() and np.isfinite(columns[6:]).all()
    assert columns[12] == 9.0 and columns[15] == 2.0
    assert _line([None, 4, 4, 1, 2]) == [(1, 4, "─"), (2, 4, "─"), (3, 4, "╯"), (3, 2, "│"), (3, 3, "│"), (3, 1, "╭"),
                                         (4, 1, "╮"), (4, 2, "╰")]
    assert len(_between_bars(np.array([np.nan, np.nan]), 2)) == 0
