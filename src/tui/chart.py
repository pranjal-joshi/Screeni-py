"""Candles, volume and volume profile drawn with text, at two price steps per row."""
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
import pandas as pd
from rich.style import Style
from rich.text import Text
from textual.reactive import reactive
from textual.widget import Widget

from momentum.indicators import volume_profile

UP, DOWN, DIM = "#26a69a", "#ef5350", "#6b7280"
AVERAGES = (("EMA10", "#fbbf24"), ("EMA20", "#fb923c"), ("SMA50", "#60a5fa"), ("SMA200", "#c084fc"))
AXIS, PROFILE = 10, 16
EIGHTHS = " ▏▎▍▌▋▊▉█"
LEVELS = " ▁▂▃▄▅▆▇█"
# (upper half, lower half) of a cell: 0 empty, 1 wick, 2 body
GLYPH = {(0, 0): " ", (1, 1): "│", (1, 0): "╵", (0, 1): "╷", (2, 2): "█", (2, 0): "▀", (2, 1): "▀", (0, 2): "▄", (1, 2): "▄"}


@dataclass
class Level:
    price: float
    label: str
    color: str


@dataclass(eq=False)     # compared by identity: DataFrames have no single truth value
class ChartData:
    title: str
    bars: pd.DataFrame
    levels: list[Level] = field(default_factory=list)
    marks: list[tuple[pd.Timestamp, float, bool]] = field(default_factory=list)   # date, price, is a peak


def weekly(bars: pd.DataFrame) -> pd.DataFrame:
    rules = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    out = bars[list(rules)].resample("W-FRI").agg(rules).dropna()
    out["EMA10"] = out["Close"].ewm(span=10, adjust=False, min_periods=10).mean()
    out["SMA50"] = out["Close"].rolling(40).mean()      # 40 weeks, the weekly 200-day line
    return out


def _between_bars(values: np.ndarray, step: int) -> np.ndarray:
    """One value per text column, straight-lined between bars; NaN where the average does not exist yet."""
    known = np.flatnonzero(np.isfinite(values))
    if not len(known):
        return np.array([])
    return np.interp(np.arange((len(values) - 1) * step + 1), known * step, values[known], left=np.nan, right=np.nan)


def _line(path: list[Optional[int]]) -> list[tuple[int, int, str]]:
    """Join one row per column into a continuous line of box-drawing characters: (column, row, character)."""
    out, before = [], None
    for x, row in enumerate(path):
        if row is not None:
            if before is None or before == row:
                out.append((x, row, "─"))
            else:
                rising = row < before
                out.append((x, before, "╯" if rising else "╮"))
                out += [(x, y, "│") for y in range(min(row, before) + 1, max(row, before))]
                out.append((x, row, "╭" if rising else "╰"))
        before = row
    return out


def render_chart(data: ChartData, width: int, height: int, step: int = 2, pan: int = 0, profile: bool = True) -> Text:
    side = AXIS + (PROFILE if profile and width >= 80 else 0)
    columns = max(1, (width - side - 1) // step)
    volume_rows = max(2, height // 7)
    rows = height - volume_rows - 2
    end = max(min(len(data.bars), columns), len(data.bars) - pan)
    bars = data.bars.iloc[max(0, end - columns):end]
    if rows < 5 or columns < 5 or bars.empty:
        return Text("Enlarge the terminal to see the chart")

    shown = [v for v in (level.price for level in data.levels)
             if bars["Low"].min() * 0.85 < v < bars["High"].max() * 1.15]
    top, bottom = max(bars["High"].max(), *shown, 0), min([bars["Low"].min(), *shown])
    margin = (top - bottom) * 0.05 or top * 0.01
    top, bottom = top + margin, bottom - margin
    half = (top - bottom) / (rows * 2)

    def slot(price: float) -> int:
        return int(np.clip((top - price) / half, 0, rows * 2 - 1))

    plot = width - side
    cells = [[(" ", None)] * plot for _ in range(rows)]
    for level in data.levels:
        if bottom <= level.price <= top:
            for x in range(plot):
                cells[slot(level.price) // 2][x] = ("╌", level.color)
    for name, color in AVERAGES:
        if name in bars:
            values = bars[name].to_numpy(dtype=float)
            path = [slot(v) // 2 if bottom <= v <= top else None for v in _between_bars(values, step)]
            for x, row, char in _line(path):
                cells[row][x] = (char, color)
    for i, (o, h, l, c) in enumerate(bars[["Open", "High", "Low", "Close"]].to_numpy()):
        color = UP if c >= o else DOWN
        wick, body = (slot(h), slot(l)), (slot(max(o, c)), slot(min(o, c)))
        for row in range(wick[0] // 2, wick[1] // 2 + 1):
            state = tuple(2 if body[0] <= y <= body[1] else 1 if wick[0] <= y <= wick[1] else 0
                          for y in (row * 2, row * 2 + 1))
            if state != (0, 0):
                cells[row][i * step] = (GLYPH[state], color)
    where = {date: i for i, date in enumerate(bars.index)}
    for date, price, peak in data.marks:
        if date in where:
            row = slot(price) // 2 + (-1 if peak else 1)
            if 0 <= row < rows:
                cells[row][where[date] * step] = ("▼" if peak else "▲", "#f472b6")

    text = Text(no_wrap=True, end="")
    change = (bars["Close"].iloc[-1] / bars["Close"].iloc[-2] - 1) * 100 if len(bars) > 1 else 0.0
    last = bars.iloc[-1]
    # Drop decoration first, then the day's range, so that no label is ever cut in half
    for line, day_range in (("── ", True), ("", True), ("", False)):
        header = Text(no_wrap=True, end="")
        header.append(f" {data.title} ", "bold")
        header.append(f"{bars.index[-1]:%d %b}  ", DIM)
        if day_range:
            header.append(f"O {last['Open']:,.2f} H {last['High']:,.2f} L {last['Low']:,.2f} ", DIM)
        header.append(f"C {last['Close']:,.2f} {change:+.2f}%  ", UP if change >= 0 else DOWN)
        for name, color in AVERAGES:
            if name in bars and (day_range or header.cell_len + len(name) < width):
                header.append(f"{line}{name} ", color)
        if header.cell_len <= width:
            break
    header.truncate(width, pad=True)
    text.append_text(header)
    text.append("\n")

    labels: dict[int, tuple[str, Optional[str]]] = {}
    for row in range(0, rows, max(3, rows // 7)):
        labels[row] = (f"{top - (row * 2 + 1) * half:,.2f}", DIM)
    labels[slot(last["Close"]) // 2] = (f"{last['Close']:,.2f}", "bold " + (UP if change >= 0 else DOWN))
    for level in data.levels:
        if bottom <= level.price <= top:
            labels[slot(level.price) // 2] = (f"{level.label}{level.price:,.1f}", "bold " + level.color)

    bands = []
    if side > AXIS:
        shape = volume_profile(bars, bins=rows)
        middles = [top - (r * 2 + 1) * half for r in range(rows)]
        slots = np.clip(np.searchsorted(shape.edges, middles, side="right") - 1, 0, rows - 1)
        for middle, k in zip(middles, slots):
            inside = shape.edges[0] <= middle <= shape.edges[-1]
            units = int(round(shape.volume[k] / shape.volume.max() * (PROFILE - 2) * 8)) if inside and shape.volume.max() else 0
            color = "#f59e0b" if inside and shape.edges[k] <= shape.poc <= shape.edges[k + 1] else \
                "#64748b" if shape.value_low <= middle <= shape.value_high else "#334155"
            bands.append(((("█" * (units // 8)) + EIGHTHS[units % 8]).strip().ljust(PROFILE), color))

    for r in range(rows):
        for char, color in cells[r]:
            text.append(char, Style(color=color) if color else None)
        if bands:
            text.append(*bands[r])
        label, style = labels.get(r, ("", None))
        text.append(label[:AXIS].rjust(AXIS), style)
        text.append("\n")

    volume = bars["Volume"].to_numpy()
    peak = volume.max() or 1
    units = np.round(volume / peak * volume_rows * 8).astype(int)
    rising = (bars["Close"] >= bars["Open"]).to_numpy()
    for r in range(volume_rows):
        base = (volume_rows - 1 - r) * 8
        for x in range(plot):
            i, gap = divmod(x, step)
            fill = int(np.clip(units[i] - base, 0, 8)) if gap == 0 and i < len(units) else 0
            text.append(LEVELS[fill], UP if fill and rising[i] else DOWN if fill else None)
        if bands:
            text.append(("volume by price" if r == 0 else "").ljust(PROFILE), DIM)
        text.append((_compact(peak) if r == 0 else "").rjust(AXIS), DIM)
        text.append("\n")

    axis = [" "] * plot
    position = 0
    while position + 6 <= plot and position // step < len(bars):
        axis[position:position + 6] = f"{bars.index[position // step]:%d %b}"
        position += max(12, 12 // step * step)
    text.append("".join(axis)[:plot], DIM)
    return text


def _compact(value: float) -> str:
    for size, unit in ((1e7, "Cr"), (1e5, "L"), (1e3, "K")):
        if value >= size:
            return f"{value / size:.1f}{unit}"
    return f"{value:.0f}"


class Chart(Widget):
    """Chart of the highlighted candidate."""

    data: reactive[Optional[ChartData]] = reactive(None)
    step: reactive[int] = reactive(2)
    pan: reactive[int] = reactive(0)
    is_weekly: reactive[bool] = reactive(False)
    show_profile: reactive[bool] = reactive(True)

    def render(self) -> Text:
        if self.data is None:
            return Text("Highlight a stock to see its chart", style=DIM)
        data = self.data
        if self.is_weekly:
            data = ChartData(f"{data.title} · weekly", weekly(data.bars), data.levels)
        return render_chart(data, self.size.width, self.size.height, self.step, self.pan, self.show_profile)

    def watch_data(self) -> None:
        self.pan = 0

    def move(self, amount: int) -> None:
        if self.data is not None:
            self.pan = int(np.clip(self.pan + amount, 0, max(0, len(self.data.bars) - 20)))

    def zoom(self, amount: int) -> None:
        self.step = int(np.clip(self.step + amount, 1, 4))
