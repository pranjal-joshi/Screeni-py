"""The chart as it is drawn, and the mouse and keys that move it."""
import datetime as dt

import momentum_helpers as helpers
import numpy as np
import pandas as pd
import pytest
from textual import events
from textual.app import App
from textual.widgets import Input

from momentum.desk import Live
from momentum.indicators import enrich
from tui.chart import ZOOMS, Chart, ChartData, bundled, render_chart, with_live

RNG = np.random.default_rng(4)
BARS = enrich(helpers.bars_from(100 * np.exp(np.cumsum(RNG.normal(0.001, 0.015, 400)))))


class Page(App):
    CSS = "Chart { height: 1fr; } Input { height: 3; }"

    def compose(self):
        yield Chart(id="chart")
        yield Input()

    def on_mount(self):
        self.query_one(Input).focus()
        self.query_one(Chart).data = ChartData("TEST", BARS)


def text(chart):
    return chart.render().plain


def described(chart):
    """The date the header names."""
    return next(day for day in chart.shown().bars.index if f"{day:%d %b %Y}" in text(chart).split("\n")[0])


def wheel(chart, up, x, shift=False):
    kind = events.MouseScrollUp if up else events.MouseScrollDown
    chart.post_message(kind(chart, x, 5, 0, -1 if up else 1, 0, shift, False, False, screen_x=x, screen_y=5))


@pytest.mark.parametrize("step", [z for z in ZOOMS if z > 0])
@pytest.mark.parametrize("size", [(60, 20), (120, 40)])
@pytest.mark.parametrize("cursor", [None, (0, 3), (10**6, None)])
def test_every_line_has_the_same_width(step, size, cursor):
    lines = render_chart(ChartData("TEST", BARS), *size, step=step, cursor=cursor).split("\n")
    assert len(lines) == size[1] and {line.cell_len for line in lines[1:-1]} == {size[0]}
    assert lines[0].cell_len <= size[0] and lines[-1].cell_len <= size[0]


async def test_hover_describes_the_candle_under_the_pointer():
    app = Page()
    async with app.run_test(size=(120, 40)) as pilot:
        chart = app.query_one(Chart)
        assert "V " not in text(chart).split("\n")[0]
        await pilot.hover(Chart, (40, 10))
        day = described(chart)
        at = chart.shown().bars.index.get_loc(day)
        first = len(BARS) - (120 - 26 - 1) // 2
        assert at == first + 20
        row = BARS.iloc[at]
        assert f"O {row['Open']:,.2f} H {row['High']:,.2f} L {row['Low']:,.2f} C {row['Close']:,.2f}" in text(chart)
        assert f"{(row['Close'] / BARS['Close'].iloc[at - 1] - 1) * 100:+.2f}%" in text(chart) and "┈" in text(chart)
        await pilot.resize_terminal(80, 40)
        await pilot.hover(Chart, (20, 10))
        header = text(chart).split("\n")[0]
        assert "O " in header and "H " in header and "L " in header and "V " in header and "EMA10" not in header
        await pilot.hover(Input)
        assert chart.cursor is None and "┈" not in text(chart)


async def test_wheel_keeps_the_day_under_the_pointer():
    app = Page()
    async with app.run_test(size=(120, 40)) as pilot:
        chart = app.query_one(Chart)
        chart.move(150)
        await pilot.hover(Chart, (48, 10))
        day = described(chart)
        for _ in range(3):
            wheel(chart, True, 48)
        await pilot.pause()
        assert chart.step == 6 and described(chart) == day
        for _ in range(4):
            wheel(chart, False, 48)
        await pilot.pause()
        assert chart.step == 1 and described(chart) == day
        wheel(chart, False, 48)
        await pilot.pause()
        assert chart.days == 2 and abs((described(chart) - day).days) <= 4       # two days share a candle now
        for _ in range(9):
            wheel(chart, False, 48)
        await pilot.pause()
        assert chart.days == 8 and chart.pan == 0 and "8 days" in text(chart)


async def test_drag_moves_through_time_and_stops_at_both_ends():
    app = Page()
    async with app.run_test(size=(120, 40)) as pilot:
        chart = app.query_one(Chart)
        await pilot.mouse_down(Chart, (20, 10))
        await pilot.hover(Chart, (60, 10))
        assert chart.pan == 20
        await pilot.mouse_up(Chart, (60, 10))
        await pilot.hover(Chart, (30, 10))
        assert chart.pan == 20 and isinstance(app.focused, Input)       # released, and the keys stayed where they were
        chart.move(10**6)
        assert chart.pan == len(BARS) - (120 - 26 - 1) // 2
        chart.move(-10**6)
        assert chart.pan == 0


async def test_keys_walk_through_the_candles():
    app = Page()
    async with app.run_test(size=(120, 40)) as pilot:
        chart = app.query_one(Chart)
        chart.inspect()
        await pilot.pause()
        assert described(chart) == BARS.index[-1]
        await pilot.press("left", "left", "shift+left", "right")
        assert described(chart) == BARS.index[-12]
        for _ in range(8):
            await pilot.press("shift+left")
        assert described(chart) == BARS.index[-92] and chart.pan > 0        # it scrolled along
        app.query_one(Input).focus()
        await pilot.pause()
        assert chart.cursor is None


def test_bundles_end_on_the_latest_day_and_lose_nothing():
    out = bundled(BARS, 4)
    assert out.index[-1] == BARS.index[-1] and len(out) == 100
    assert out["Volume"].sum() == BARS["Volume"].sum() and out["High"].max() == BARS["High"].max()
    last = BARS.iloc[-4:]
    assert tuple(out.iloc[-1][["Open", "High", "Low", "Close"]]) == \
        (last["Open"].iloc[0], last["High"].max(), last["Low"].min(), last["Close"].iloc[-1])


def live(day, last):
    return Live("TEST", day, last - 1, last + 2, last - 2, last, 5e5)


def test_live_price_updates_today_or_adds_it():
    close, day = float(BARS["Close"].iloc[-1]), BARS.index[-1].date()
    before = BARS.copy()
    same = with_live(BARS, live(day, close * 1.02))
    assert len(same) == len(BARS) and same["Close"].iloc[-1] == close * 1.02 and np.isfinite(same["SMA50"].iloc[-1])
    new = with_live(BARS, live(day + dt.timedelta(days=1), close * 1.02))
    assert len(new) == len(BARS) + 1 and np.isnan(new["SMA50"].iloc[-1]) and new["Volume"].iloc[-1] == 5e5
    assert with_live(BARS, live(day - dt.timedelta(days=1), close)) is None
    assert with_live(BARS, live(day, close / 2)) is None        # a split Yahoo has not adjusted for yet
    pd.testing.assert_frame_equal(BARS, before)


async def test_live_candle_is_drawn_in_every_view():
    app = Page()
    async with app.run_test(size=(120, 40)) as pilot:
        chart = app.query_one(Chart)
        price = float(BARS["Close"].iloc[-1]) * 1.03
        chart.live = live(BARS.index[-1].date() + dt.timedelta(days=1), price)
        await pilot.pause()
        for change in (lambda: None, lambda: setattr(chart, "is_weekly", True), lambda: chart.zoom(-2)):
            change()
            assert "● LIVE" in text(chart) and f"C {price:,.2f}" in text(chart)
        chart.live = Live("OTHER", BARS.index[-1].date(), 1, 1, 1, 1, 1)
        assert "LIVE" not in text(chart)
