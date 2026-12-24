"""Candles, volume and volume profile drawn with text, at two price steps per row. Mouse and keys move through them."""
from dataclasses import dataclass, field, replace
from typing import Optional

import numpy as np
import pandas as pd
from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.reactive import reactive
from textual.widget import Widget

from momentum.desk import Live
from momentum.indicators import volume_profile

UP, DOWN, DIM = "#26a69a", "#ef5350", "#6b7280"
AVERAGES = (("EMA10", "#fbbf24"), ("EMA20", "#fb923c"), ("SMA50", "#60a5fa"), ("SMA200", "#c084fc"))
AVERAGES_44 = (*AVERAGES[:2], ("SMA44", "#f8fafc"), AVERAGES[3])     # the 50-day line would lie on top of it
AXIS, PROFILE = 10, 16
ZOOMS = (-8, -4, -2, 1, 2, 3, 4, 6)     # columns per candle; below zero, days per candle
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
    averages: tuple = AVERAGES
    live: bool = False          # the last candle is moving now


def weekly(bars: pd.DataFrame) -> pd.DataFrame:
    rules = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    out = bars[list(rules)].resample("W-FRI").agg(rules).dropna()
    out["EMA10"] = out["Close"].ewm(span=10, adjust=False, min_periods=10).mean()
    out["SMA50"] = out["Close"].rolling(40).mean()      # 40 weeks, the weekly 200-day line
    return out


def with_live(bars: pd.DataFrame, live: Live) -> Optional[pd.DataFrame]:
    """The same history with today's candle brought up to date, or None if the two do not belong together."""
    last = bars.index[-1]
    if live.day < last.date() or not 0.7 < live.last / bars["Close"].iloc[-1] < 1.4:      # stale, or an unadjusted split
        return None
    out = bars.copy()
    when = last if live.day == last.date() else pd.Timestamp(live.day, tz=last.tz)
    # A new day has no averages yet, so their lines end at the last finished day.
    out.loc[when, ["Open", "High", "Low", "Close", "Volume"]] = (live.open, live.high, live.low, live.last, live.volume)
    return out


def bundled(bars: pd.DataFrame, days: int) -> pd.DataFrame:
    """Several days per candle, counted back from the latest day."""
    rules = {c: {"Open": "first", "High": "max", "Low": "min", "Volume": "sum"}.get(c, "last") for c in bars.columns}
    group = (np.arange(len(bars)) - len(bars)) // days
    out = bars.groupby(group).agg(rules)
    out.index = bars.index[np.flatnonzero(np.diff(group, append=0))]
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


def plot_width(width: int, profile: bool) -> int:
    return width - AXIS - (PROFILE if profile and width >= 80 else 0)


def window(count: int, width: int, step: int, pan: int, profile: bool) -> tuple[int, int, int]:
    """(first bar, one past the last bar, bars that fit) on screen."""
    columns = max(1, (plot_width(width, profile) - 1) // step)
    end = max(min(count, columns), count - pan)
    return max(0, end - columns), end, columns


def render_chart(data: ChartData, width: int, height: int, step: int = 2, pan: int = 0, profile: bool = True,
                 cursor: Optional[tuple[int, Optional[int]]] = None) -> Text:
    """`cursor` is (bar on screen, row or None): its candle is described and the crosshair drawn there."""
    side = width - plot_width(width, profile)
    first, end, columns = window(len(data.bars), width, step, pan, profile)
    volume_rows = max(2, height // 7)
    rows = height - volume_rows - 2
    bars = data.bars.iloc[first:end]
    body_width = max(1, (step - 1) // 2 * 2 + 1)        # odd, so that the wick is in the middle
    middle_at = body_width // 2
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
    for name, color in data.averages:
        if name in bars:
            values = bars[name].to_numpy(dtype=float)
            path = [slot(v) // 2 if bottom <= v <= top else None for v in _between_bars(values, step)]
            for x, row, char in _line(path):
                if x + middle_at < plot:
                    cells[row][x + middle_at] = (char, color)
    for i, (o, h, l, c) in enumerate(bars[["Open", "High", "Low", "Close"]].to_numpy()):
        color = UP if c >= o else DOWN
        wick, body = (slot(h), slot(l)), (slot(max(o, c)), slot(min(o, c)))
        for row in range(wick[0] // 2, wick[1] // 2 + 1):
            state = tuple(2 if body[0] <= y <= body[1] else 1 if wick[0] <= y <= wick[1] else 0
                          for y in (row * 2, row * 2 + 1))
            if state != (0, 0):
                cells[row][i * step + middle_at] = (GLYPH[state], color)
                sides = tuple(2 if part == 2 else 0 for part in state)
                if sides != (0, 0):
                    for x in range(i * step, i * step + body_width):
                        if x != i * step + middle_at:
                            cells[row][x] = (GLYPH[sides], color)
    where = {date: i for i, date in enumerate(bars.index)}
    for date, price, peak in data.marks:
        if date in where:
            row = slot(price) // 2 + (-1 if peak else 1)
            if 0 <= row < rows:
                cells[row][where[date] * step + middle_at] = ("▼" if peak else "▲", "#f472b6")
    at = len(bars) - 1
    if cursor:
        at = int(np.clip(cursor[0], 0, len(bars) - 1))
        across = cursor[1] if cursor[1] is not None and 0 <= cursor[1] < rows else None
        for x in range(plot if across is not None else 0):
            if cells[across][x][0] == " ":
                cells[across][x] = ("┈", "#94a3b8")
        for row in range(rows):
            if cells[row][at * step + middle_at][0] in " ┈":
                cells[row][at * step + middle_at] = ("┊", "#94a3b8")

    text = Text(no_wrap=True, end="")
    changes = data.bars["Close"].iloc[max(0, first - 1):end].pct_change().iloc[-len(bars):].fillna(0) * 100
    change, last, told, moved = float(changes.iloc[-1]), bars.iloc[-1], bars.iloc[at], float(changes.iloc[at])
    now = data.live and end == len(data.bars) and at == len(bars) - 1
    # Drop decoration first, then the day's range, so that no label is ever cut in half
    # A candle that was asked for keeps its prices; the names of the lines go first.
    for line, day_range, names in (("── ", True, True), ("", True, True), ("", True, not cursor), ("", False, not cursor)):
        header = Text(no_wrap=True, end="")
        header.append(f" {data.title} ", "bold")
        header.append(f"{bars.index[at]:%d %b}{f' {bars.index[at]:%Y}' if cursor else ''}  ", "bold" if cursor else DIM)
        if now:
            header.append("● LIVE  ", "bold #4ade80")
        if day_range:
            header.append(f"O {told['Open']:,.2f} H {told['High']:,.2f} L {told['Low']:,.2f} ", "" if cursor else DIM)
        header.append(f"C {told['Close']:,.2f} {moved:+.2f}%  ", UP if moved >= 0 else DOWN)
        if cursor:
            header.append(f"V {_compact(told['Volume'])}  ", "")
        for name, color in data.averages if names else ():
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
    if cursor and across is not None:
        labels[across] = (f"{top - (across * 2 + 1) * half:,.2f}", "reverse")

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
            fill = int(np.clip(units[i] - base, 0, 8)) if gap < body_width and i < len(units) else 0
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
    line = Text("".join(axis)[:plot], DIM)
    if cursor:
        label = f" {bars.index[at]:%d %b %y} "
        x = int(np.clip(at * step + middle_at - len(label) // 2, 0, max(0, plot - len(label))))
        line = Text.assemble(line[:x], (label, "reverse"), line[x + len(label):])
    text.append_text(line)
    return text


def _compact(value: float) -> str:
    for size, unit in ((1e7, "Cr"), (1e5, "L"), (1e3, "K")):
        if value >= size:
            return f"{value / size:.1f}{unit}"
    return f"{value:.0f}"


class Chart(Widget, can_focus=True):
    """Chart of the highlighted candidate.

    Mouse: the wheel zooms around the pointer, dragging moves through time, hovering shows a candle.
    """

    FOCUS_ON_CLICK = False          # a click must not take the arrow keys away from the list
    BINDINGS = [Binding("left", "inspect(-1)", "Older candle", show=False), Binding("right", "inspect(1)", "Newer candle", show=False),
                Binding("shift+left", "inspect(-10)", show=False), Binding("shift+right", "inspect(10)", show=False)]

    data: reactive[Optional[ChartData]] = reactive(None)
    live: reactive[Optional[Live]] = reactive(None)
    zoomed: reactive[int] = reactive(ZOOMS.index(2))
    pan: reactive[int] = reactive(0)            # candles hidden on the right
    is_weekly: reactive[bool] = reactive(False)
    show_profile: reactive[bool] = reactive(True)
    cursor: reactive[Optional[tuple[int, Optional[int]]]] = reactive(None)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._drag: Optional[tuple[int, int]] = None
        self._made: tuple = (None, None)

    @property
    def step(self) -> int:
        return max(1, ZOOMS[self.zoomed])

    @property
    def days(self) -> int:
        return max(1, -ZOOMS[self.zoomed])

    def shown(self) -> ChartData:
        """What is drawn: today's price, weeks and bundled days applied. Kept until one of them changes."""
        key = (id(self.data), self.live, self.is_weekly, self.days)
        if self._made[0] != key:
            data = self.data
            if self.live and self.live.symbol == data.title:
                bars = with_live(data.bars, self.live)
                data = replace(data, bars=bars, live=True) if bars is not None else data
            unit = "day"
            if self.is_weekly:
                data, unit = replace(data, title=f"{data.title} · weekly", bars=weekly(data.bars), marks=[], averages=AVERAGES), "week"
            if self.days > 1:
                data = replace(data, title=f"{data.title} · {self.days} {unit}s", bars=bundled(data.bars, self.days), marks=[])
            self._made = (key, data)
        return self._made[1]

    def render(self) -> Text:
        if self.data is None:
            return Text("Highlight a stock to see its chart", style=DIM)
        return render_chart(self.shown(), self.size.width, self.size.height, self.step, self.pan, self.show_profile, self.cursor)

    def watch_data(self) -> None:
        self.pan, self.cursor = 0, None

    def _limit(self, pan: float) -> int:
        """Never further back than the point where the oldest candle is at the left edge."""
        count = len(self.shown().bars)
        return int(np.clip(round(pan), 0, max(0, count - window(count, self.size.width, self.step, 0, self.show_profile)[2])))

    def move(self, amount: int) -> None:
        if self.data is not None:
            self.pan = self._limit(self.pan + amount)

    def zoom(self, amount: int, x: Optional[int] = None) -> None:
        """Closer or further. The day under column `x`, or else the newest one shown, stays where it is."""
        after = int(np.clip(self.zoomed + amount, 0, len(ZOOMS) - 1))
        if self.data is None or after == self.zoomed:
            return
        count = len(self.shown().bars)
        first, end, _ = window(count, self.size.width, self.step, self.pan, self.show_profile)
        at = end - 1 if x is None else min(end - 1, first + x // self.step)
        age = (count - 1 - at) * self.days          # trading days, or weeks, before the latest
        self.zoomed = after
        columns = window(len(self.shown().bars), self.size.width, self.step, 0, self.show_profile)[2]
        ahead = 0 if x is None else columns - 1 - x // self.step
        self.pan = self._limit(age / self.days - ahead)
        self.cursor = None if x is None else (x // self.step, self.cursor[1] if self.cursor else None)

    # -- keys --------------------------------------------------------------------------------

    def inspect(self) -> None:
        """Start reading candles with the arrow keys, from the newest one on screen."""
        if self.data is not None:
            first, end, _ = window(len(self.shown().bars), self.size.width, self.step, self.pan, self.show_profile)
            self.focus()
            self.cursor = (end - first - 1, None)

    def action_inspect(self, amount: int) -> None:
        if self.data is None:
            return
        first, end, _ = window(len(self.shown().bars), self.size.width, self.step, self.pan, self.show_profile)
        at = (self.cursor[0] if self.cursor else end - first - 1) + amount
        if not 0 <= at < end - first:       # past the edge: move the chart instead
            self.move(-at if at < 0 else end - first - 1 - at)
        self.cursor = (int(np.clip(at, 0, end - first - 1)), None)

    def on_blur(self) -> None:
        self.cursor = None

    # -- mouse -------------------------------------------------------------------------------

    def _point(self, event: events.MouseEvent) -> None:
        inside = self.data is not None and 0 <= event.x < plot_width(self.size.width, self.show_profile)
        self.cursor = (event.x // self.step, event.y - 1) if inside else None

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel(event, 1)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel(event, -1)

    def _wheel(self, event: events.MouseEvent, amount: int) -> None:
        event.stop()
        if event.shift:
            self.move(amount * 5)
        else:
            self.zoom(amount, min(event.x, plot_width(self.size.width, self.show_profile) - 1))

    def on_mouse_scroll_left(self, event: events.MouseScrollLeft) -> None:
        event.stop()
        self.move(3)

    def on_mouse_scroll_right(self, event: events.MouseScrollRight) -> None:
        event.stop()
        self.move(-3)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1 and self.data is not None:
            self._drag = (event.x, self.pan)
            self.capture_mouse()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if self._drag:
            self.pan = self._limit(self._drag[1] + (event.x - self._drag[0]) / self.step)
        self._point(event)

    def on_mouse_up(self) -> None:
        self._drag = None
        self.release_mouse()

    def on_leave(self) -> None:
        if not self._drag:
            self.cursor = None
