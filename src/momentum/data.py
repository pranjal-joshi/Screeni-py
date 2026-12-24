"""Market data: NSE index constituents, Yahoo history and NSE bhavcopy reconciliation.

Yahoo supplies the history (split-adjusted, not dividend-adjusted, so levels match the
exchange). NSE's official end-of-day bhavcopy is used to verify and correct the latest bar.
"""
import datetime as dt
import io
import logging
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from momentum.paths import cache_dir

logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")
OHLCV = ["Open", "High", "Low", "Close", "Volume"]
HISTORY = "2y"
CHUNK = 80
BENCHMARKS = ("^CRSLDX", "^NSEI")  # Nifty 500, then Nifty 50

NSE_HOSTS = ("https://nsearchives.nseindia.com", "https://archives.nseindia.com")
# nsearchives silently hangs on the default python-requests agent.
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"}

UNIVERSES = {
    "Nifty 50": "ind_nifty50list",
    "Nifty Next 50": "ind_niftynext50list",
    "Nifty 100": "ind_nifty100list",
    "Nifty 200": "ind_nifty200list",
    "Nifty 500": "ind_nifty500list",
    "Midcap 50": "ind_niftymidcap50list",
    "Midcap 100": "ind_niftymidcap100list",
    "Midcap 150": "ind_niftymidcap150list",
    "Smallcap 50": "ind_niftysmallcap50list",
    "Smallcap 100": "ind_niftysmallcap100list",
    "Smallcap 250": "ind_niftysmallcap250list",
    "All NSE (EQ)": "",
}


class DataError(RuntimeError):
    """Raised when a source cannot be used; never swallowed into an empty result."""


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def market_open(now: Optional[dt.datetime] = None) -> bool:
    """Regular session hours. Exchange holidays are not known here; bars reveal those."""
    now = now or now_ist()
    return now.weekday() < 5 and dt.time(9, 15) <= now.time() < dt.time(15, 30)


def session_fraction(now: Optional[dt.datetime] = None) -> float:
    now = now or now_ist()
    start = now.replace(hour=9, minute=15, second=0, microsecond=0)
    return min(1.0, max(0.0, (now - start).total_seconds() / (375 * 60)))


def nse_get(path: str, timeout: float = 15, proxies: Optional[dict] = None) -> requests.Response:
    """GET from the NSE archives, trying each official host."""
    errors = []
    for host in NSE_HOSTS:
        try:
            response = requests.get(host + path, headers=HEADERS, timeout=timeout, proxies=proxies)
        except requests.RequestException as exc:
            errors.append(f"{host}: {type(exc).__name__}")
            continue
        if response.ok and not response.text.lstrip().startswith("<"):
            return response
        errors.append(f"{host}: HTTP {response.status_code}")
    raise DataError(f"NSE archive unavailable for {path} ({'; '.join(errors)})")


def fetch_universe(name: str) -> pd.DataFrame:
    """Constituents as Symbol/Company/Industry, falling back to the last good copy."""
    if name not in UNIVERSES:
        raise KeyError(name)
    cached = cache_dir() / f"universe_{UNIVERSES[name] or 'all'}.csv"
    try:
        if UNIVERSES[name]:
            raw = pd.read_csv(io.StringIO(nse_get(f"/content/indices/{UNIVERSES[name]}.csv").text))
            frame = raw.rename(columns={"Company Name": "Company"})[["Symbol", "Company", "Industry"]]
        else:
            raw = pd.read_csv(io.StringIO(nse_get("/content/equities/EQUITY_L.csv").text))
            raw.columns = raw.columns.str.strip()
            raw = raw[raw["SERIES"].str.strip() == "EQ"]
            frame = raw.rename(columns={"SYMBOL": "Symbol", "NAME OF COMPANY": "Company"})[["Symbol", "Company"]]
            frame = frame.assign(Industry="")
        # NSE inserts DUMMY* placeholders into index files during corporate actions.
        frame = frame[~frame["Symbol"].str.startswith("DUMMY")].drop_duplicates("Symbol").reset_index(drop=True)
        if frame.empty:
            raise DataError(f"NSE returned no constituents for {name}")
        frame.to_csv(cached, index=False)
        return frame
    except (DataError, KeyError) as exc:
        if cached.exists():
            logger.warning("Using cached constituents for %s: %s", name, exc)
            return pd.read_csv(cached, keep_default_na=False)
        raise DataError(str(exc)) from exc


def parse_bhavcopy(text: str) -> pd.DataFrame:
    raw = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    raw.columns = raw.columns.str.strip()
    raw = raw[raw["SERIES"].str.strip().isin(["EQ", "BE", "BZ", "SM", "ST"])]
    frame = pd.DataFrame({
        "Symbol": raw["SYMBOL"].str.strip(),
        "Date": pd.to_datetime(raw["DATE1"].str.strip(), format="%d-%b-%Y"),
        "PrevClose": pd.to_numeric(raw["PREV_CLOSE"], errors="coerce"),
        "Open": pd.to_numeric(raw["OPEN_PRICE"], errors="coerce"),
        "High": pd.to_numeric(raw["HIGH_PRICE"], errors="coerce"),
        "Low": pd.to_numeric(raw["LOW_PRICE"], errors="coerce"),
        "Close": pd.to_numeric(raw["CLOSE_PRICE"], errors="coerce"),
        "Volume": pd.to_numeric(raw["TTL_TRD_QNTY"], errors="coerce"),
        "DeliveryPct": pd.to_numeric(raw["DELIV_PER"], errors="coerce"),
    })
    return frame.drop_duplicates("Symbol").set_index("Symbol")


def fetch_bhavcopy(now: Optional[dt.datetime] = None) -> Optional[pd.DataFrame]:
    """Most recent official EOD file, or None if NSE has not published one lately."""
    day = (now or now_ist()).date()
    for back in range(6):
        date = day - dt.timedelta(days=back)
        if date.weekday() > 4:
            continue
        try:
            text = nse_get(f"/products/content/sec_bhavdata_full_{date:%d%m%Y}.csv").text
            return parse_bhavcopy(text)
        except (DataError, KeyError, ValueError) as exc:
            logger.info("No bhavcopy for %s: %s", date, exc)
    return None


def clean_bars(frame: pd.DataFrame) -> pd.DataFrame:
    """Drop incomplete bars instead of filling them with zeros or stale prices."""
    if any(col not in frame.columns for col in OHLCV):
        return pd.DataFrame(columns=OHLCV)
    out = frame[OHLCV].dropna(subset=["Open", "High", "Low", "Close"]).astype(float)
    out = out[(out[["Open", "High", "Low", "Close"]] > 0).all(axis=1)]
    out["Volume"] = out["Volume"].fillna(0)
    index = pd.DatetimeIndex(out.index)
    if index.tz is not None:
        index = index.tz_convert(IST).tz_localize(None)
    out.index = index.normalize()
    return out[~out.index.duplicated(keep="last")].sort_index()


def download_bars(symbols: Iterable[str], period: str = HISTORY, suffix: str = ".NS",
                  progress: Optional[Callable[[int, int], None]] = None,
                  cancelled: Callable[[], bool] = lambda: False) -> dict[str, pd.DataFrame]:
    """Batched Yahoo download. Symbols that keep failing are left out, not faked."""
    import yfinance as yf
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    symbols = list(dict.fromkeys(symbols))
    result: dict[str, pd.DataFrame] = {}

    def batch(names: list[str]) -> None:
        raw = yf.download([n + suffix for n in names], period=period, interval="1d", group_by="ticker",
                          auto_adjust=False, progress=False, threads=8, timeout=20)
        if raw is None or raw.empty:
            return
        available = set(raw.columns.get_level_values(0))
        for name in names:
            if name + suffix in available:
                bars = clean_bars(raw[name + suffix])
                if len(bars):
                    result[name] = bars

    if progress and symbols:
        progress(0, len(symbols))
    for start in range(0, len(symbols), CHUNK):
        if cancelled():
            break
        names = symbols[start:start + CHUNK]
        batch(names)
        for delay in (1, 4):
            # Yahoo often rate-limits the first request of a new process, then accepts the next.
            missing = [n for n in names if n not in result]
            # A few absentees are usually delistings, which waiting will not bring back.
            if not missing or cancelled() or (delay == 4 and len(missing) < len(names) / 4):
                break
            time.sleep(delay)
            batch(missing)
        if progress:
            progress(min(start + CHUNK, len(symbols)), len(symbols))
    return result


@dataclass
class Quality:
    """What was actually verified, so the UI never has to imply more than it knows."""
    requested: int = 0
    loaded: int = 0
    checked: int = 0
    mismatched: list[str] = field(default_factory=list)
    patched: int = 0
    stale: list[str] = field(default_factory=list)
    bhavcopy_date: Optional[pd.Timestamp] = None
    failed: list[str] = field(default_factory=list)

    def summary(self) -> str:
        text = f"{self.loaded}/{self.requested} loaded"
        if self.bhavcopy_date is None:
            return text + " · not cross-checked (NSE bhavcopy unavailable)"
        if self.checked:
            text += (f" · {self.checked - len(self.mismatched)}/{self.checked} closes match NSE "
                     f"{self.bhavcopy_date:%d %b}")
        else:       # Yahoo has no bar for that day yet
            text += f" · {self.bhavcopy_date:%d %b} prices taken from NSE"
        if self.patched:
            text += f" · {self.patched} bars corrected"
        if self.stale:
            text += f" · {len(self.stale)} stale dropped"
        return text


def reconcile(bars: dict[str, pd.DataFrame], bhav: Optional[pd.DataFrame],
              quality: Optional[Quality] = None) -> Quality:
    """Overlay NSE's official latest bar on Yahoo's, in place.

    A missing bar is only appended when NSE's previous close agrees with Yahoo's last close;
    otherwise a corporate action or a gap in history makes the two series incompatible.
    """
    quality = quality or Quality()
    if bhav is None or bhav.empty:
        return quality
    date = bhav["Date"].iloc[0]
    quality.bhavcopy_date = date
    for symbol, frame in bars.items():
        if symbol not in bhav.index:
            continue
        official = bhav.loc[symbol]
        if official[OHLCV].isna().any():
            continue
        if date in frame.index:
            quality.checked += 1
            if abs(frame.at[date, "Close"] / official["Close"] - 1) > 0.002:
                quality.mismatched.append(symbol)
            if (frame.loc[date, OHLCV] - official[OHLCV].astype(float)).abs().max() > 0.005:
                frame.loc[date, OHLCV] = official[OHLCV].astype(float).to_numpy()
                quality.patched += 1
        elif len(frame) and frame.index[-1] < date and abs(frame["Close"].iloc[-1] / official["PrevClose"] - 1) <= 0.002:
            frame.loc[date, OHLCV] = official[OHLCV].astype(float).to_numpy()
            quality.patched += 1
    return quality


@dataclass
class MarketData:
    bars: dict[str, pd.DataFrame]
    info: pd.DataFrame
    benchmark: Optional[pd.DataFrame]
    benchmark_name: str
    quality: Quality
    asof: pd.Timestamp
    live: bool
    delivery: dict[str, float]


def _cache_key(now: dt.datetime) -> str:
    """EOD data is stable until the next open; intraday data expires every five minutes."""
    if market_open(now):
        return f"live_{now:%Y%m%d_%H}{now.minute // 5:02d}"
    after_close = now.time() >= dt.time(15, 30)
    # Files change once NSE publishes the bhavcopy (typically by early evening).
    phase = "final" if now.time() >= dt.time(19, 0) else "close" if after_close else "pre"
    return f"{phase}_{now:%Y%m%d}"


def _read_cache(now: dt.datetime) -> dict[str, pd.DataFrame]:
    path = cache_dir() / f"bars_{_cache_key(now)}.parquet"
    if not path.exists():
        return {}
    try:
        flat = pd.read_parquet(path)
        return {s: g.drop(columns="Symbol").set_index("Date") for s, g in flat.groupby("Symbol", sort=False)}
    except Exception as exc:  # a truncated cache must not block a scan
        logger.warning("Ignoring unreadable cache %s: %s", path, exc)
        return {}


def _write_cache(bars: dict[str, pd.DataFrame], now: dt.datetime) -> None:
    path = cache_dir() / f"bars_{_cache_key(now)}.parquet"
    flat = pd.concat([b.rename_axis("Date").reset_index().assign(Symbol=s) for s, b in bars.items()], ignore_index=True)
    temporary = path.with_suffix(".tmp")
    flat.to_parquet(temporary, index=False)
    temporary.replace(path)
    for old in cache_dir().glob("bars_*.parquet"):
        if old != path:
            old.unlink(missing_ok=True)


def load_market(universe: str, extra: Iterable[str] = (), refresh: bool = False,
                progress: Optional[Callable[[str, int, int], None]] = None,
                cancelled: Callable[[], bool] = lambda: False) -> MarketData:
    """Everything one scan needs, verified against NSE where possible."""
    report = progress or (lambda *_: None)
    now = now_ist()
    report("NSE constituents", 0, 1)
    info = fetch_universe(universe) if universe else pd.DataFrame(columns=["Symbol", "Company", "Industry"])
    extra = [s.strip().upper() for s in extra if s.strip()]
    symbols = list(dict.fromkeys([*info["Symbol"], *extra]))

    cache = {} if refresh else _read_cache(now)
    needed = [s for s in symbols if s not in cache]
    fetched = download_bars(needed, progress=lambda a, b: report("Yahoo prices", a, b), cancelled=cancelled) if needed else {}
    if cancelled():
        raise DataError("Scan cancelled")
    benchmark, benchmark_name = None, ""
    for ticker in BENCHMARKS:
        benchmark = cache.get(ticker)
        if benchmark is None:
            benchmark = download_bars([ticker], suffix="").get(ticker)
            if benchmark is not None:
                fetched[ticker] = benchmark
        if benchmark is not None:
            benchmark_name = {"^CRSLDX": "Nifty 500", "^NSEI": "Nifty 50"}[ticker]
            break
    cache.update(fetched)
    if fetched:
        _write_cache(cache, now)

    bars = {s: cache[s].copy() for s in symbols if s in cache}
    if not bars:
        raise DataError("Yahoo Finance returned no prices. Check the connection or try again in a few minutes.")
    quality = Quality(requested=len(symbols), loaded=len(bars), failed=[s for s in symbols if s not in bars])
    report("NSE bhavcopy cross-check", 0, 1)
    bhav = fetch_bhavcopy(now)
    reconcile(bars, bhav, quality)

    asof = max(b.index[-1] for b in bars.values())
    # Suspended or delisted names must not be ranked on an old price.
    quality.stale = [s for s, b in bars.items() if (asof - b.index[-1]).days > 5]
    for symbol in quality.stale:
        del bars[symbol]
    delivery = bhav["DeliveryPct"].dropna().to_dict() if bhav is not None else {}
    return MarketData(bars=bars, info=info, benchmark=benchmark, benchmark_name=benchmark_name, quality=quality,
                      asof=asof, live=market_open(now) and asof.date() == now.date(), delivery=delivery)
