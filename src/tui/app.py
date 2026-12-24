"""Screeni-py momentum terminal: screen, study the chart, size the trade, then paper or Kite."""
import asyncio
import contextlib
import datetime as dt
import logging
import os
import signal
import subprocess
import sys
import time
import webbrowser
from typing import Optional

import requests
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Input, Label, OptionList, ProgressBar, Static, TabbedContent, TabPane

from classes.Changelog import VERSION
from momentum import kite_cli
from momentum.data import UNIVERSES, DataError, MarketData, load_market, now_ist
from momentum.desk import LIVE, PAPER, Desk, NotYet, Position, Refused, TradeError, order_variety, tick_sizes
from momentum.indicators import rs_ratings
from momentum.journal import AWAITING, CHECK, CLOSED, FILLED, OPEN_STATES, PROTECTED, WORKING, Journal, Trade
from momentum.kite import KiteClient, KiteError, KiteUnavailable
from momentum.kite_cli import CliClient, Connection
from momentum.paths import home
from momentum.patterns import DETECTORS, MA44
from momentum.risk import GTT_BUFFER, Plan, RiskSettings, build_plan, round_tick
from momentum.scan import Candidate, Regime, inspect, scan
from tui.chart import AVERAGES, AVERAGES_44, DOWN, UP, Chart, ChartData, Level

ENTRY, STOP, TARGET = "#38bdf8", "#f87171", "#4ade80"
FILTERS = ["All setups", *DETECTORS]

HELP = """[b]Screen[/b]
  r  rescan with fresh data      u  choose universe
  l  leaders only on/off         t  cycle setup type
  /  look up any NSE symbol

[b]Chart[/b]
  w  daily / weekly              v  volume profile on/off
  + -  zoom                      [ ]  pan
  i  read candles with ← → (Shift for 10 at a time), Esc returns
  Mouse: wheel zooms, drag or Shift+wheel moves, hover shows a candle
  The last candle is live in market hours while Kite is connected

[b]Trade[/b]
  e  edit the plan               s  capital and risk limits
  p  paper trade                 k  connect / disconnect Kite
  b  buy through Kite. You type the symbol to confirm. With the browser
     connection Kite asks again; with Kite CLI the order is then placed

[b]Journal[/b]
  j  open journal                g  retry the stop + target GTT if it was not placed
  o  open approval link          x  cancel a waiting order
  c  stop tracking a row (sends nothing to Kite)
  d  delete a row; for an order still in Kite it offers to cancel that first

[b]Positions[/b]
  h  your Kite positions and holdings, P&L, and our stop and target
     A flashing red bar also means a stop or target was reached but not sold.

The stop + target GTT is placed by itself when a buy fills, but only while this
terminal is open and Kite is connected. Kite logs you out every morning at 6.
Pending live trades are checked against your Kite orders, positions and holdings,
also after a restart on a later day. A flashing red bar means shares have no stop.

[b]Leader[/b] = passes all six trend-template rules with RS of 70 or more.
[b]Score[/b] sorts the list. It is not a probability of success."""


def price_table(*rows: tuple) -> Table:
    """One line per order: name, colour, trigger, limit, % from the entry, rupees."""
    table = Table(box=None, padding=(0, 3, 0, 0), header_style="dim")
    table.add_column("")
    for name in ("Trigger", "Limit", "From entry", "Cost / P&L ₹"):
        table.add_column(name, justify="right", no_wrap=True)
    for name, color, trigger, limit, change, rupees in rows:
        table.add_row(Text(name, f"bold {color}"), Text(f"{trigger:,.2f}" if trigger else "-", "bold"), f"{limit:,.2f}",
                      f"{change:+.1%}" if change else "", Text(rupees, color))
    return table


def buy_summary(plan: Plan, price: float, cash: float, now: bool, asks: bool) -> Group:
    """What `b` is about to send. Losses and gains assume the worst entry price and include costs."""
    ratio = f"1 : {plan.reward / plan.risk:.1f}" if plan.risk > 0 else "-"
    return Group(
        Text.assemble((f"BUY {plan.quantity} {plan.symbol}", "bold"), "  ·  NSE delivery (CNC)  ·  ",
                      "now" if now else "after-market order, next session"),
        "",
        price_table(
            ("ENTRY", ENTRY, plan.entry if plan.order_type == "SL" else None, plan.limit, None, f"{plan.value:,.0f}"),
            ("STOP", STOP, plan.stop, round_tick(plan.stop * (1 - GTT_BUFFER), plan.tick, up=False), plan.stop / plan.limit - 1,
             f"-{plan.risk:,.0f}"),
            ("TARGET", TARGET, plan.target, plan.target, plan.target / plan.limit - 1, f"{plan.reward:+,.0f}")),
        "",
        Text(f"Last price {price:,.2f}  ·  Available ₹{cash:,.0f}  ·  Risk : reward {ratio}"),
        Text("Kite then asks you to approve the buy in your browser." if asks else
             "Kite does NOT ask again: confirming here places the buy.", "" if asks else "bold #fbbf24"),
        Text("Stop and target follow by themselves when it fills, only while this terminal is open and logged in. "
             "A gap can make the loss larger. Selling needs DDPI or a TPIN.", "dim"))


def latest_release() -> Optional[str]:
    """The newest published version if it is newer than this one. Sends nothing but the request itself."""
    def parts(version: str) -> tuple:
        return tuple(int(n) for n in version.lstrip("v").split("."))
    try:
        reply = requests.get("https://api.github.com/repos/pranjal-joshi/Screeni-py/releases/latest", timeout=10)
        tag = reply.json()["tag_name"]
        return tag if parts(tag) > parts(VERSION) else None
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None


class Choose(ModalScreen[Optional[str]]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel")]

    def __init__(self, title: str, options: list[str]):
        super().__init__()
        self.heading, self.options = title, options

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="heading")
            yield OptionList(*self.options)

    @on(OptionList.OptionSelected)
    def chosen(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.options[event.option_index])


class Ask(ModalScreen[Optional[str]]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel")]

    def __init__(self, title: str, placeholder: str):
        super().__init__()
        self.heading, self.placeholder = title, placeholder

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="heading")
            yield Input(placeholder=self.placeholder)

    @on(Input.Submitted)
    def submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip().upper() or None)


class Confirm(ModalScreen[bool]):
    """Real-money actions need the symbol typed out, so a stray key cannot trigger one."""
    BINDINGS = [("escape", "dismiss(False)", "Cancel")]

    def __init__(self, title: str, body: RenderableType, phrase: str):
        super().__init__()
        self.heading, self.body, self.phrase = title, body, phrase

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog"):
            yield Label(self.heading, classes="heading")
            yield Static(self.body, markup=False, id="body")
            yield Label(f"Type {self.phrase} and press Enter to confirm. Esc cancels.", classes="warn", markup=False)
            yield Input(placeholder=self.phrase)

    @on(Input.Submitted)
    def submitted(self, event: Input.Submitted) -> None:
        if event.value.strip().upper() == self.phrase:
            self.dismiss(True)
        else:
            self.notify(f"That does not match {self.phrase}", severity="warning")


class Help(ModalScreen[None]):
    BINDINGS = [("escape,question_mark,q", "dismiss", "Close")]

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="dialog tall"):
            yield Static(HELP.replace("[ ]  pan", r"\[ ]  pan"))


class Limits(ModalScreen[Optional[RiskSettings]]):
    BINDINGS = [("escape", "dismiss(None)", "Cancel")]
    FIELDS = (("capital", "Trading capital ₹"), ("risk", "Risk per trade (1% or ₹)"),
              ("max_position_pct", "Max position % of capital"), ("max_open_risk_pct", "Max total open risk %"),
              ("max_stop_pct", "Max stop distance %"), ("max_orders_per_day", "Max orders per day"),
              ("target_r", "Default target (× risk)"))

    def __init__(self, settings: RiskSettings):
        super().__init__()
        self.settings = settings

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog tall"):
            yield Label("Capital and risk limits", classes="heading")
            with Grid(id="limits"):
                for name, label in self.FIELDS:
                    value = getattr(self.settings, name)
                    yield Label(label)
                    yield Input(f"{value:g}" if isinstance(value, float) else str(value), id=f"set-{name}")
            with Horizontal(classes="buttons"):
                yield Button("Save", variant="primary", id="save")

    @on(Button.Pressed, "#save")
    @on(Input.Submitted)
    def save(self) -> None:
        try:
            values = {}
            for name, _ in self.FIELDS:
                raw = self.query_one(f"#set-{name}", Input).value.strip()
                kind = type(getattr(RiskSettings(), name))
                values[name] = raw if kind is str else kind(raw.replace(",", ""))
            settings = RiskSettings(**values)
            settings.save()
        except ValueError as exc:
            self.notify(str(exc), severity="error")
            return
        self.dismiss(settings)


class Terminal(App):
    TITLE = "Screeni-py"
    CSS_PATH = "app.tcss"
    # Tables need about 110 columns. Below the widest size the tabs span the window, under the list and chart.
    HORIZONTAL_BREAKPOINTS = [(0, "-small"), (130, "-medium"), (192, "-wide")]
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("question_mark", "help", "Help"), Binding("r", "rescan", "Rescan"), Binding("u", "universe", "Universe"),
        Binding("l", "leaders", "Leaders"), Binding("t", "setup", "Setup"), Binding("slash", "lookup", "Symbol"),
        Binding("w", "weekly", "Weekly", show=False), Binding("v", "profile", "Profile", show=False),
        Binding("plus,equals_sign", "zoom(1)", "Zoom in", show=False), Binding("minus", "zoom(-1)", "Zoom out", show=False),
        Binding("left_square_bracket", "pan(10)", "Older", show=False),
        Binding("right_square_bracket", "pan(-10)", "Newer", show=False),
        Binding("i", "inspect", "Inspect", show=False),
        Binding("e", "edit", "Edit plan"), Binding("s", "limits", "Risk"), Binding("p", "paper", "Paper"),
        Binding("k", "kite", "Kite"), Binding("b", "buy", "Buy"), Binding("j", "journal", "Journal"),
        Binding("g", "protect", "GTT stop", show=False), Binding("o", "approval", "Approve", show=False),
        Binding("x", "cancel", "Cancel order", show=False), Binding("c", "close_row", "Close row", show=False),
        Binding("h", "positions", "Positions"), Binding("d,delete", "delete_row", "Delete row", show=False),
        Binding("escape", "results", "Results", show=False), Binding("q", "quit", "Quit"),
    ]

    def __init__(self, universe: str = "Nifty 500", kite_url: Optional[str] = None, open_url=webbrowser.open):
        super().__init__()
        self.universe, self.browse = universe, open_url
        self.settings = RiskSettings.load()
        self.journal = Journal()
        self.client = Connection(KiteClient(open_url, **({"url": kite_url} if kite_url else {})), CliClient(self.sign_in))
        self.desk = Desk(self.journal, self.client)
        self.market: Optional[MarketData] = None
        self.regime: Optional[Regime] = None
        self.scanned = universe         # what the figures on screen were computed from
        self.candidates: list[Candidate] = []
        self.listed: dict[str, Candidate] = {}
        self.current: Optional[Candidate] = None
        self.plan: Optional[Plan] = None
        self.ratings: dict[str, float] = {}
        self.ticks: dict[str, float] = {}
        self.leaders_only = True
        self.setup_filter = 0
        self.activity = "Starting"
        self.busy = False
        self.polling = False
        self.pricing = False            # a live price is being asked for
        self.charted: Optional[tuple] = None    # the bought trade whose levels are on the chart
        self.trouble = ""               # why the last look at Kite failed
        self.told: dict[int, str] = {}  # what was already announced, per trade
        self.late_check = self.last_bell = self.positions_check = float("-inf")
        self.positions: list[Position] = []
        self.positions_at = ""
        self.positions_error = ""
        self.rung: list[str] = []

    # -- layout ------------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Static(id="status")
        yield Static(id="alert")
        with Horizontal(id="loading"):
            yield Label("Starting", id="stage")
            yield ProgressBar(show_eta=False)
            yield Label(id="count")
        with Grid(id="main"):
            with Vertical(id="left"):
                yield Static(id="filter")
                yield DataTable(id="results", cursor_type="row", zebra_stripes=True)
            yield Chart(id="chart")
            with TabbedContent(id="tabs"):
                with TabPane("Trade plan", id="tab-plan"):
                    with Horizontal(id="plan"):
                        with Grid(id="form"):
                            for name, label in (("entry", "Entry"), ("stop", "Stop"), ("target", "Target"),
                                                ("risk", "Risk ₹ or %"), ("quantity", "Quantity")):
                                yield Label(label)
                                yield Input(id=name, placeholder="auto" if name in ("target", "quantity") else "")
                        yield Static(id="summary")
                with TabPane("Why", id="tab-why"):
                    yield VerticalScroll(Static(id="why"))
                with TabPane("Journal", id="tab-journal"):
                    yield DataTable(id="journal", cursor_type="row")
                with TabPane("Positions", id="tab-positions"):
                    yield Static(id="total")
                    yield DataTable(id="positions", cursor_type="row")
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#results", DataTable).add_columns("Symbol", "Setup", "", "Price", "Chg%", "RS", "Vol", "Risk%", "Score")
        self.query_one("#journal", DataTable).add_columns(
            "Mode", "Symbol", "Qty", "Entry", "Stop", "Target", "Status", "P&L ₹", "Note")
        self.query_one("#positions", DataTable).add_columns(
            "Symbol", "Qty", "P&L ₹", "P&L %", "Price", "Avg", "Stop", "Target", "Status")
        self.show_status()
        self.show_journal()
        self.show_positions()
        self.query_one("#results").focus()
        self.load()
        self.check_version()
        self.set_interval(5, self.poll)
        self.set_interval(0.6, self.flash)
        self.set_interval(3, self.watch_price)
        if self.client.has_login():
            self.resume()

    async def on_unmount(self) -> None:
        with contextlib.suppress(Exception):
            await self.client.close()

    def closing(self) -> bool:
        """Work that ends while the app is quitting has no screen left to draw on."""
        return not all(self.query(name) for name in ("#status", "#alert", "#tabs", "#journal", "#positions", "#total"))

    def show_status(self) -> None:
        if self.closing():
            return
        text = Text(no_wrap=True, overflow="ellipsis")
        text.append(" SCREENI-PY ", "bold reverse")
        text.append(f" {self.universe}  ")
        if self.regime:
            color = {"Uptrend": UP, "Downtrend": DOWN}.get(self.regime.label, "#fbbf24")
            text.append(f"{self.regime.name} {self.regime.label}", f"bold {color}")
            text.append(f" · {self.regime.breadth:.0f}% of {self.scanned} above 50d  ")
        text.append(f"KITE ON ({self.client.label})" if self.client.connected else "KITE OFF", "bold #fbbf24" if self.client.connected else "dim")
        text.append(f"  {self.activity}", "dim")
        self.query_one("#status", Static).update(text)
        self.show_alert()

    def alerts(self) -> tuple[list[str], list[str]]:
        """What needs a person: first shares that have no stop, then everything less urgent."""
        urgent, other = [], []
        for t in self.unfinished(manual=True):
            if t.status == FILLED:
                urgent.append(f"{t.symbol}: {t.filled} SHARES, NO CONFIRMED STOP. {t.note.removeprefix('NO STOP: ')}")
            elif t.filled:
                urgent.append(f"{t.symbol}: {t.note}")
            elif t.status == CHECK and t.note != "sending":
                other.append(f"{t.symbol}: {t.note}")
        urgent += [f"{p.symbol}: {p.alarm}" for p in self.positions if p.alarm]
        other += [f"{p.symbol}: {p.warning}" for p in self.positions if p.warning]
        if self.positions_error and any(t.status == PROTECTED for t in self.journal.all(LIVE)):
            other.append(f"Positions could not be checked: {self.positions_error}")
        count = len(self.unfinished())
        if count and not self.client.connected:
            other.insert(0, f"{count} live trade(s) NOT WATCHED and will get no stop. Press k to log in to Kite")
        elif count and self.trouble:
            other.insert(0, f"{count} live trade(s) NOT WATCHED: {self.trouble}. If this stays, press k to log in again")
        return urgent, other

    def show_alert(self) -> None:
        if self.closing():
            return
        urgent, other = self.alerts()
        bar = self.query_one("#alert", Static)
        bar.display = bool(urgent or other)
        bar.set_class(bool(urgent), "-urgent")
        bar.update(Text("\n".join(f" ▲ {line}" for line in urgent + other)))
        # Ring for something new, then once a minute. Prices inside the text change too often to count as new.
        names = [line.split(":")[0] for line in urgent]
        if urgent and (names != self.rung or time.monotonic() - self.last_bell > 60):
            self.last_bell = time.monotonic()
            self.bell()
        self.rung = names

    def flash(self) -> None:
        if self.closing():
            return
        bar = self.query_one("#alert", Static)
        if bar.has_class("-urgent"):
            bar.toggle_class("-lit")

    def report(self, message: str) -> None:
        self.activity = message
        self.show_status()

    @work(thread=True, group="version")
    def check_version(self) -> None:
        tag = latest_release()
        if tag and not self.closing():
            self.call_from_thread(self.notify, "Get it from github.com/pranjal-joshi/Screeni-py/releases",
                                  title=f"Version {tag} is available", timeout=20)

    # -- scanning ----------------------------------------------------------------------------

    @work(thread=True, exclusive=True, group="scan")
    def load(self, refresh: bool = False) -> None:
        from textual.worker import get_current_worker
        worker = get_current_worker()
        universe = self.universe
        extra = [t.symbol for t in self.journal.all() if t.status in OPEN_STATES]

        def progress(stage: str, done: int, total: int) -> None:
            if not worker.is_cancelled:
                self.call_from_thread(self.show_progress, stage, done, total)

        try:
            market = load_market(universe, extra, refresh, progress, lambda: worker.is_cancelled)
            progress("Finding setups", 0, 1)
            candidates, regime = scan(market)
            ratings = rs_ratings(market.bars)
        except Exception as exc:
            if not worker.is_cancelled:
                logging.getLogger(__name__).exception("scan failed")
                self.call_from_thread(self.scan_failed, exc)
            return
        try:
            ticks = tick_sizes()
        except Exception as exc:
            logging.getLogger(__name__).warning("tick sizes unavailable: %s", exc)
            ticks = {}
        if not worker.is_cancelled:
            self.call_from_thread(self.loaded, market, candidates, regime, ratings, ticks, universe)

    def show_progress(self, stage: str, done: int, total: int) -> None:
        """Steps that cannot be counted (total of 1) show a moving bar instead of a made-up percentage."""
        counted = total > 1
        self.query_one("#loading").display = True
        self.query_one("#stage", Label).update(stage)
        self.query_one("#count", Label).update(f"{done:,}/{total:,}" if counted else "")
        bar = self.query_one(ProgressBar)
        bar.show_percentage = counted
        bar.update(total=total if counted else None, progress=done)
        self.report("Loading")

    def scan_failed(self, exc: Exception) -> None:
        self.query_one("#loading").display = False
        kept = " · still showing the previous scan" if self.market else ""
        self.report(f"Scan failed: {exc}{kept}")
        self.notify(str(exc), title="Scan failed", severity="error", timeout=12)

    def loaded(self, market: MarketData, candidates: list[Candidate], regime: Regime, ratings: dict, ticks: dict,
               universe: str) -> None:
        self.query_one("#loading").display = False
        self.market, self.candidates, self.regime, self.ratings = market, candidates, regime, ratings
        self.ticks, self.scanned = ticks or self.ticks, universe
        state = "live, volume projected" if market.live else "end of day"
        self.report(f"{market.asof:%d %b %Y} ({state}) · {market.quality.summary()}")
        if not self.ticks:
            self.notify("Kite's tick sizes could not be loaded. Live orders are off until a rescan succeeds.", severity="warning")
        for trade in self.journal.all(PAPER):
            if trade.symbol in market.bars and trade.status in OPEN_STATES:
                self.desk.mark_paper(trade, float(market.bars[trade.symbol]["Close"].iloc[-1]))
        self.show_results()
        self.show_journal()

    def show_results(self, select: Optional[str] = None) -> None:
        kind = FILTERS[self.setup_filter]
        rows = [c for c in self.candidates if (not self.leaders_only or c.leader)
                and (self.setup_filter == 0 or any(s.kind == kind for s in c.setups))]
        table = self.query_one("#results", DataTable)
        select = select or (self.current.symbol if self.current else None)
        table.clear()
        self.listed = {c.symbol: c for c in rows}
        for c in rows:
            setup = self.setup_of(c)
            more = f" +{len(c.setups) - 1}" if len(c.setups) > 1 else ""
            table.add_row(
                Text(c.symbol, "bold"), setup.kind + more,
                Text("●", UP) if setup.status == "Triggered" else Text("○", "#fbbf24"),
                Text(f"{c.price:,.1f}", justify="right"),
                Text(f"{c.change:+.1f}", UP if c.change >= 0 else DOWN, justify="right"),
                Text(f"{c.rs:.0f}" if c.rs is not None else "–", justify="right"), Text(f"{c.rel_volume:.1f}x", justify="right"),
                Text(f"{setup.risk_pct:.1f}", justify="right"), Text(f"{c.score:.0f}", justify="right"), key=c.symbol)
        scope = "leaders only" if self.leaders_only else "all trends"
        self.query_one("#filter", Static).update(
            f" {len(rows)} of {len(self.candidates)} · {kind} · {scope}   [dim]● triggered  ○ waiting[/dim]")
        if rows:
            table.move_cursor(row=table.get_row_index(select) if select in self.listed else 0)
            self.choose(self.listed.get(select) or rows[0])
        elif self.market:
            self.query_one("#filter", Static).update(f" No matches · {kind} · {scope}   [dim]l or t widens the filter[/dim]")

    def setup_of(self, candidate: Candidate):
        kind = FILTERS[self.setup_filter]
        return next((s for s in candidate.setups if s.kind == kind), candidate.setup)

    @on(DataTable.RowHighlighted, "#results")
    def highlighted(self, event: DataTable.RowHighlighted) -> None:
        candidate = self.listed.get(event.row_key.value) if event.row_key else None
        if candidate and candidate is not self.current:
            self.choose(candidate)

    def choose(self, candidate: Candidate) -> None:
        self.current = candidate
        setup = self.setup_of(candidate)
        # Changed fires later, so freeze recalculation until every field belongs to this stock.
        with self.prevent(Input.Changed):
            tick = self.ticks.get(candidate.symbol, 0.05)
            self.query_one("#entry", Input).value = f"{setup.entry + (tick if setup.status == 'Waiting' else 0):.2f}"
            self.query_one("#stop", Input).value = f"{setup.stop:.2f}"
            self.query_one("#target", Input).value = ""
            self.query_one("#quantity", Input).value = ""
            self.query_one("#risk", Input).value = self.settings.risk
        self.recalculate()
        self.show_why()

    # -- plan --------------------------------------------------------------------------------

    def number(self, name: str) -> Optional[float]:
        raw = self.query_one(f"#{name}", Input).value.strip().replace(",", "").removeprefix("₹")
        return float(raw) if raw else None

    def make_plan(self, mode: str, price: Optional[float] = None, cash: Optional[float] = None) -> Plan:
        entry, stop = self.number("entry"), self.number("stop")
        if entry is None or stop is None:
            raise ValueError("Enter an entry and a stop")
        quantity = self.number("quantity")
        if quantity is not None and quantity != int(quantity):
            raise ValueError("Quantity must be a whole number")
        settings = RiskSettings(**{**self.settings.__dict__, "risk": self.query_one("#risk", Input).value or self.settings.risk})
        return build_plan(
            self.current.symbol, price or self.current.price, entry, stop, settings,
            tick=self.ticks.get(self.current.symbol, 0.05), open_risk=self.journal.open_risk(mode),
            orders_today=self.journal.orders_today(mode), turnover=self.current.turnover, cash=cash,
            target=self.number("target"), quantity=int(quantity) if quantity is not None else None)

    @on(Input.Changed, "#entry, #stop, #target, #risk, #quantity")
    def recalculate(self) -> None:
        if not self.current:
            return
        summary = self.query_one("#summary", Static)
        try:
            self.plan = self.make_plan(LIVE if self.client.connected else PAPER)
        except (ValueError, OverflowError) as exc:
            self.plan = None
            summary.update(Text(str(exc), DOWN))
            self.show_chart()
            return
        plan = self.plan
        text = Text()
        text.append(f"{plan.quantity:,} shares", "bold")
        text.append(f"  ₹{plan.value:,.0f} ({plan.value / self.settings.capital:.0%} of capital)\n")
        text.append(f"Lose  ₹{plan.risk:,.0f}", DOWN)
        text.append(f"  at {plan.stop:,.2f} ({plan.stop / plan.limit - 1:+.1%})\n")
        text.append(f"Make  ₹{plan.reward:,.0f}", UP)
        text.append(f"  at {plan.target:,.2f} ({plan.target / plan.limit - 1:+.1%})\n")
        kind = f"Buy when it reaches {plan.entry:,.2f}, up to {plan.limit:,.2f}" if plan.order_type == "SL" else \
            f"Buy at {plan.limit:,.2f} or lower"
        text.append(f"{kind}\n", "dim")
        held = self.held_trade()
        if held:
            text.append(f"Chart shows your {held.mode.lower()} trade: bought {held.average or held.entry:,.2f}, "
                        f"stop {held.stop:,.2f}, target {held.target:,.2f}\n", "#fbbf24")
        text.append(f"Size set by {plan.limited_by} · charges ~₹{plan.costs:,.0f} included\n", "dim")
        for block in plan.blocks:
            text.append(f"✕ {block}\n", f"bold {DOWN}")
        for warning in plan.warnings:
            text.append(f"! {warning}\n", "#fbbf24")
        summary.update(text)
        self.show_chart()

    def watch_price(self) -> None:
        """Keep the last candle moving in market hours. Trades come first: they share the line to Kite."""
        now = now_ist()
        open_now = now.weekday() < 5 and dt.time(9, 15) <= now.time() < dt.time(15, 31)
        if not open_now or not self.client.connected:
            if not self.closing():
                self.query_one("#chart", Chart).live = None
            return
        waiting = self.pricing or self.polling or self.busy or any(t.status == FILLED for t in self.unfinished())
        if self.current and not waiting:
            self.pricing = True
            self.update_price(self.current.symbol)

    @work(group="price")
    async def update_price(self, symbol: str) -> None:
        live = None
        try:
            live = await self.desk.today(symbol)
        except KiteError as exc:        # shown as not live; the trades have their own warnings
            logging.getLogger(__name__).warning("No live price for %s: %s", symbol, exc)
        finally:
            self.pricing = False
        if not self.closing() and self.current and self.current.symbol == symbol:
            self.query_one("#chart", Chart).live = live

    def held_trade(self) -> Optional[Trade]:
        """The trade already bought in the selected stock, real before paper: its levels matter, not a new plan's."""
        bought = [t for t in self.journal.all() if self.current and t.symbol == self.current.symbol
                  and t.status in (FILLED, PROTECTED)]
        return next((t for t in bought if t.mode == LIVE), bought[0] if bought else None)

    def show_chart(self) -> None:
        candidate, setup, held = self.current, self.setup_of(self.current), self.held_trade()
        levels = []
        if held or self.plan:
            target, stop, price, name = (held.target, held.stop, held.average or held.entry, "B ") if held else \
                (self.plan.target, self.plan.stop, self.plan.entry, "E ")
            levels = [Level(target, "T ", TARGET), Level(stop, "S ", STOP), Level(price, name, ENTRY)]
        dates = candidate.bars.index
        marks = [m for c in setup.contractions for m in ((dates[c.peak_at], c.peak, True), (dates[c.low_at], c.low, False))]
        chart = self.query_one("#chart", Chart)
        pan, same = chart.pan, chart.data is not None and chart.data.title == candidate.symbol
        cursor = chart.cursor
        chart.data = ChartData(candidate.symbol, candidate.bars, levels, marks, AVERAGES_44 if setup.kind == MA44 else AVERAGES)
        self.charted = held and (held.id, held.average, held.stop, held.target)
        if same:
            chart.pan, chart.cursor = pan, cursor
        else:
            self.watch_price()

    def show_why(self) -> None:
        c, text = self.current, Text()
        text.append(f"{c.company}", "bold")
        text.append(f"  {c.industry}\n", "dim")
        for setup in c.setups:
            text.append(f"{setup.kind}: ", "bold")
            text.append(f"{setup.status.lower()}, entry {setup.entry:,.2f}, stop {setup.stop:,.2f}. {setup.note}\n")
        for name, passed in {**c.trend, "RS ≥ 70": (c.rs or 0) >= 70}.items():
            text.append("✓ " if passed else "✕ ", UP if passed else DOWN)
            text.append(f"{name}   ")
        delivery = f"{c.delivery:.0f}%" if c.delivery is not None else "unknown"
        text.append(f"\nMedian turnover ₹{c.turnover / 1e7:,.0f} Cr/day · latest delivery {delivery}"
                    f" · RSI {c.bars['RSI'].iloc[-1]:.0f} · RS is ranked within {self.universe}")
        self.query_one("#why", Static).update(text)

    # -- journal -----------------------------------------------------------------------------

    def show_journal(self) -> None:
        if self.closing():
            return
        table = self.query_one("#journal", DataTable)
        # Rows can change place, so follow the selected trade and not its position: keys act on this row.
        row = table.cursor_row
        selected = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value if table.row_count else None
        table.clear()
        pending = {t.id for t in self.unfinished(manual=True)}
        self.query_one("#tabs", TabbedContent).get_tab("tab-journal").label = \
            f"Journal ({len(pending)} pending)" if pending else "Journal"
        rows = [t for t in self.journal.all() if t.hidden != 1]
        for t in sorted(rows, key=lambda t: t.id not in pending):
            price = float(self.market.bars[t.symbol]["Close"].iloc[-1]) if self.market and t.symbol in self.market.bars else None
            value = t.exit_price or (price if t.status != CLOSED else None)     # an unknown exit has no known P&L
            profit = (value - t.average) * t.filled if value and t.average and t.filled else None
            alarm = t.status == CHECK or (t.mode == LIVE and t.status == FILLED)
            table.add_row(
                Text(t.mode, "bold #fbbf24" if t.mode == LIVE else "dim"), t.symbol, str(t.filled or t.quantity),
                f"{t.average or t.entry:,.2f}", f"{t.stop:,.2f}", f"{t.target:,.2f}",
                Text(t.status + (" · deleting" if t.hidden == 2 else ""), f"bold {DOWN}" if alarm else ""),
                Text(f"{profit:+,.0f}", UP if profit >= 0 else DOWN) if profit is not None else "–", t.note, key=str(t.id))
        if selected in {str(t.id) for t in rows}:
            table.move_cursor(row=table.get_row_index(selected))
        elif table.row_count:
            table.move_cursor(row=min(row, table.row_count - 1))
        self.show_alert()
        held = self.current and self.held_trade()
        if self.current and self.charted != (held and (held.id, held.average, held.stop, held.target)):
            self.recalculate()

    def selected_trade(self) -> Optional[Trade]:
        table = self.query_one("#journal", DataTable)
        if self.query_one("#tabs", TabbedContent).active != "tab-journal" or not table.row_count:
            self.notify("Open the journal (j) and select a row first", severity="warning")
            return None
        return self.journal.get(int(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value))

    def unfinished(self, manual: bool = False) -> list[Trade]:
        """The pool of live trades that still need something: an entry in progress, or a fill without its stop.

        With `manual`, also fills whose GTT is no longer retried by itself.
        """
        return [t for t in self.journal.all(LIVE) if not (self.busy and t.note == "sending")
                and (t.status in (AWAITING, WORKING, CHECK) or (t.status == FILLED and (t.auto_protect or manual)))]

    @work(group="kite")
    async def resume(self) -> None:
        """Pick up unfinished trades with the stored login. Never opens a browser unasked."""
        try:
            await self.client.connect(interactive=False)
        except KiteError:
            if self.unfinished():
                self.notify("Press k to log in. Unfinished live trades are not being watched and will get no stop",
                            title="Kite is disconnected", severity="error", timeout=30)
        self.show_status()

    def poll(self) -> None:
        late = time.monotonic() - self.late_check > 60 and self.desk.maybe_late()
        positions = time.monotonic() - self.positions_check > 15
        if self.client.connected and not self.polling and (self.unfinished() or late or positions):
            # Set here, not in the worker: a second poll must never overlap or cancel the first.
            self.polling = True
            self.refresh_trades()
        self.show_status()

    @work(group="poll")
    async def refresh_trades(self) -> None:
        try:
            failure = ""
            if time.monotonic() - self.late_check > 60:
                self.late_check = time.monotonic()
                for trade in await self.desk.find_late():
                    self.notify(f"This order was marked Not sent, but Kite has it: {trade.status}. It is tracked again",
                                title=f"{trade.symbol} REACHED KITE LATE", severity="error", timeout=60)
            for trade in self.unfinished():
                try:
                    await self.follow(trade)
                except KiteUnavailable:
                    raise
                except KiteError as exc:        # one refused question must not leave the other trades unwatched
                    failure = str(exc)
            self.trouble = failure
            if time.monotonic() - self.positions_check > 15:
                self.positions_check = time.monotonic()
                await self.check_positions()
        except KiteError as exc:
            self.trouble = str(exc)
            self.report(f"Kite: {exc}")
            if not self.client.connected:
                self.notify("Press k to log in again. Unfinished live trades are not being watched and will get no stop",
                            title="Kite disconnected", severity="error", timeout=30)
        finally:
            self.polling = False
            self.show_journal()

    async def check_positions(self) -> None:
        try:
            self.positions = await self.desk.positions()
        except KiteError as exc:
            self.positions_error = str(exc)
            if isinstance(exc, KiteUnavailable):
                raise
        else:
            self.positions_error, self.positions_at = "", f"{now_ist():%H:%M:%S}"
        finally:
            self.show_positions()

    def show_positions(self) -> None:
        if self.closing():
            return
        table = self.query_one("#positions", DataTable)
        row = table.cursor_row
        table.clear()
        number = "{:,.2f}".format
        for p in self.positions:
            color = "" if p.profit is None else UP if p.profit >= 0 else DOWN
            cost = abs(p.average * p.quantity) if p.average else 0
            name = p.symbol if p.product in ("", "CNC") else f"{p.symbol} {p.product}"
            table.add_row(
                Text(name, "bold"), f"{p.quantity:,}", Text(f"{p.profit:+,.0f}" if p.profit is not None else "–", color),
                Text(f"{p.profit / cost:+.1%}" if p.profit is not None and cost else "–", color),
                number(p.price) if p.price else "–", number(p.average) if p.average else "–",
                number(p.stop) if p.stop else "–", number(p.target) if p.target else "–",
                Text(p.state, f"bold {DOWN}" if p.alarm or p.state == "NO STOP" else
                     "#fbbf24" if p.warning else ""))
        if table.row_count:
            table.move_cursor(row=min(row, table.row_count - 1))
        known = [p.profit for p in self.positions if p.profit is not None]
        text = Text(no_wrap=True, overflow="ellipsis")
        if self.positions:
            text.append(f"Total P&L ₹{sum(known):+,.0f}" if known else "Total P&L unknown",
                        f"bold {UP if sum(known) >= 0 else DOWN}" if known else "")
            text.append("  before charges", "dim")
            missing = len(self.positions) - len(known)
            text.append(f", {missing} without a known P&L" if missing else "", "dim")
        elif self.positions_at:
            text.append("No positions or holdings in Kite")
        if self.positions_at:
            text.append(f"  · as of {self.positions_at}", "dim")
        if self.positions_error:
            text.append(f"  · last check failed: {self.positions_error}", DOWN)
        elif not self.client.connected:
            text.append("  Kite is off. Press k to connect", "#fbbf24")
        self.query_one("#total", Static).update(text)

    async def follow(self, trade: Trade) -> None:
        if trade.status != FILLED:
            updated = await self.desk.refresh(trade)
            if updated.status != trade.status:
                urgent = updated.status in (FILLED, CHECK)
                self.notify(updated.note or updated.status, title=f"{updated.symbol}: {updated.status}",
                            severity="warning" if urgent else "information", timeout=20)
            trade = updated
        if trade.status == FILLED and trade.auto_protect and not self.desk.refused(trade):
            try:
                trade = await self.desk.protect(trade)
            except NotYet as exc:
                # Still in the pool: it is placed as soon as the price or the shares allow it.
                self.journal.update(trade.id, note=f"NO STOP: {exc}"[:300])
                kind = "".join(c for c in str(exc) if c.isalpha())      # the same message with other numbers is not news
                if self.told.get(trade.id) != kind:
                    self.told[trade.id] = kind
                    self.notify(str(exc), title=f"{trade.symbol} HAS NO STOP", severity="error", timeout=60)
            except Refused as exc:              # stays in the pool, and is placed after a new login
                self.notify(str(exc), title=f"{trade.symbol} HAS NO STOP", severity="error", timeout=60)
            except TradeError as exc:
                # Needs a person: the price has left the range, another GTT exists, or the outcome is unclear.
                self.journal.update(trade.id, auto_protect=0, note=f"NO CONFIRMED STOP: {exc}"[:300])
                self.notify(str(exc), title=f"{trade.symbol} HAS NO CONFIRMED STOP", severity="error", timeout=60)
            else:
                self.notify(f"Stop {trade.stop:,.2f} and target {trade.target:,.2f} are active in Kite (GTT {trade.gtt_id})",
                            title=f"{trade.symbol} protected", timeout=20)

    # -- actions -----------------------------------------------------------------------------

    def action_help(self) -> None:
        self.push_screen(Help())

    def action_results(self) -> None:
        self.query_one("#results").focus()

    def action_rescan(self) -> None:
        self.report("Rescanning")
        self.load(refresh=True)

    @work
    async def action_universe(self) -> None:
        choice = await self.push_screen_wait(Choose("Universe", list(UNIVERSES)))
        if choice:
            self.universe = choice
            self.report("Loading")
            self.load()

    def action_leaders(self) -> None:
        self.leaders_only = not self.leaders_only
        self.show_results()

    def action_setup(self) -> None:
        self.setup_filter = (self.setup_filter + 1) % len(FILTERS)
        self.show_results()

    @work
    async def action_lookup(self) -> None:
        symbol = await self.push_screen_wait(Ask("Look up a symbol", "NSE symbol, e.g. RELIANCE"))
        if symbol and self.market:
            self.find(symbol)
        elif symbol:
            self.notify("Wait for the first scan to finish", severity="warning")

    @work(thread=True, exclusive=True, group="lookup")
    def find(self, symbol: str) -> None:
        market = self.market
        try:
            if symbol not in market.bars:
                self.call_from_thread(self.report, f"Loading {symbol}")
                single = load_market("", [symbol])
                if symbol not in single.bars:
                    raise DataError(f"No recent prices for {symbol}")
                market.bars[symbol] = single.bars[symbol]
                market.delivery.update({k: v for k, v in single.delivery.items() if k == symbol})
            found = next((c for c in self.candidates if c.symbol == symbol), None) or \
                inspect(symbol, market, self.ratings.get(symbol))
        except Exception as exc:
            self.call_from_thread(self.notify, str(exc), title=symbol, severity="error")
            return
        self.call_from_thread(self.report, f"{market.asof:%d %b %Y} · {market.quality.summary()}")
        self.call_from_thread(self.choose, found)

    def action_weekly(self) -> None:
        chart = self.query_one("#chart", Chart)
        chart.is_weekly, chart.pan = not chart.is_weekly, 0

    def action_profile(self) -> None:
        chart = self.query_one("#chart", Chart)
        chart.show_profile = not chart.show_profile

    def action_zoom(self, amount: int) -> None:
        self.query_one("#chart", Chart).zoom(amount)

    def action_inspect(self) -> None:
        self.query_one("#chart", Chart).inspect()

    def action_pan(self, amount: int) -> None:
        self.query_one("#chart", Chart).move(amount)

    def action_edit(self) -> None:
        self.query_one("#tabs", TabbedContent).active = "tab-plan"
        self.query_one("#entry").focus()

    def action_journal(self) -> None:
        self.query_one("#tabs", TabbedContent).active = "tab-journal"
        self.query_one("#journal").focus()

    def action_positions(self) -> None:
        self.query_one("#tabs", TabbedContent).active = "tab-positions"
        self.query_one("#positions").focus()
        self.show_positions()

    @work
    async def action_limits(self) -> None:
        settings = await self.push_screen_wait(Limits(self.settings))
        if settings:
            self.settings = settings
            with self.prevent(Input.Changed):
                self.query_one("#risk", Input).value = settings.risk
            self.recalculate()

    def action_paper(self) -> None:
        if not self.current:
            return
        try:
            trade = self.desk.paper(self.make_plan(PAPER))
            self.desk.mark_paper(trade, self.current.price)
        except (TradeError, ValueError) as exc:
            self.notify(str(exc), title="Paper trade not recorded", severity="warning")
            return
        self.notify(f"{trade.quantity} {trade.symbol}, stop {trade.stop:,.2f}", title="Paper trade recorded")
        self.show_journal()
        self.recalculate()

    def sign_in(self, command: list[str]) -> bool:
        """Hand the window to Kite's own login. What is typed there goes to that program, not to this one."""
        try:
            with self.suspend():
                print("Kite CLI login. Your password goes to Zerodha's program only. Ctrl+C cancels.\n")
                before = signal.signal(signal.SIGINT, lambda *_: None)      # Ctrl+C is for the login, not for us
                try:
                    done = subprocess.run(command).returncode == 0
                finally:
                    signal.signal(signal.SIGINT, before)
                if not done:
                    with contextlib.suppress(EOFError, KeyboardInterrupt):
                        input("\nThe login was not completed. Press Enter to go back. ")
                return done
        except SuspendNotSupported:
            raise KiteError(f"Log in with this command in another terminal, then press k: {' '.join(command)}") from None

    async def choose_connection(self):
        if not kite_cli.supported():
            return self.client.mcp
        cli = "Kite CLI: shows Kite's reasons, but Kite does NOT ask you to approve orders"
        if not kite_cli.installed():
            cli += " (installs it)"
        browser = "Browser (MCP): Kite asks you to approve every buy"
        return {cli: self.client.cli, browser: self.client.mcp}.get(
            await self.push_screen_wait(Choose("Connect to Kite with", [cli, browser])))

    @work(exclusive=True, group="kite")
    async def action_kite(self) -> None:
        again = None
        try:
            if self.client.connected and (self.trouble or any(map(self.desk.refused, self.unfinished()))):
                again = self.client.active
                await self.client.logout()      # the login ended or lost its rights on Kite's side, so start a new one
            if self.client.connected:
                await self.client.logout()
                self.notify("Logged out and removed the stored token", title="Kite")
            else:
                use = again or await self.choose_connection()
                if not use:
                    return
                if use is self.client.mcp:
                    self.notify("If a login page opens, complete it in your browser", title="Connecting to Kite", timeout=10)
                elif not kite_cli.installed():
                    self.notify(f"Downloading Kite CLI {kite_cli.VERSION} from Zerodha", title="Connecting to Kite")
                    await asyncio.to_thread(kite_cli.install)
                await self.client.connect(use=use)
                # A token alone proves little; make sure the account answers.
                await self.client.call("portfolio", mode="margins")
                self.trouble = ""
                self.notify("Connected. Orders need your confirmation here and in Kite" if self.client.asks_approval else
                            "Connected with Kite CLI. The symbol you type here is the ONLY confirmation of an order",
                            title="Kite", timeout=10)
        except KiteError as exc:
            await self.client.close()
            self.notify(str(exc), title="Kite", severity="error", timeout=12)
        self.show_status()
        self.recalculate()

    @work(group="order")
    async def action_buy(self) -> None:
        candidate = self.current
        if not candidate:
            return
        if not self.client.connected:
            self.notify("Press k to connect Kite, or p to paper trade", severity="warning")
            return
        if self.busy:
            self.notify("An order is already being sent", severity="warning")
            return
        self.busy = True
        try:
            if candidate.symbol not in self.ticks:
                raise TradeError(f"Kite does not list {candidate.symbol} as a normal NSE share, or its list is unavailable")
            live = await self.desk.quote(candidate.symbol)
            if candidate is not self.current:
                raise TradeError("The selected stock changed. Try again")
            plan = self.make_plan(LIVE, price=live.price, cash=live.cash)
            if not plan.ok:
                raise TradeError("; ".join(plan.blocks))
            body = buy_summary(plan, live.price, live.cash, order_variety() == "regular",
                               self.client.asks_approval)
            if not await self.push_screen_wait(Confirm("Real order through Kite", body, plan.symbol)):
                return
            trade = await self.desk.submit(plan)
            if trade.status == AWAITING:
                self.browse(self.desk.approval_link(trade))
            self.notify(trade.note or trade.status, title=f"{trade.symbol}: {trade.status}", timeout=20,
                        severity="error" if trade.status == CHECK else "information")
            self.action_journal()
        except (KiteError, TradeError, ValueError) as exc:
            self.notify(str(exc), title="Order not sent", severity="error", timeout=15)
        finally:
            self.busy = False
            self.show_journal()

    @work(group="order")
    async def action_protect(self) -> None:
        trade = self.selected_trade()
        if not trade or self.busy:
            return
        self.busy = True
        try:
            order = self.desk.protection(trade, (await self.desk.quote(trade.symbol)).price)
            paid = trade.average or trade.limit_price
            rows = [(name, color, order[f"{leg}_trigger_value"], order[f"{leg}_limit_price"],
                     order[f"{leg}_trigger_value"] / paid - 1, f"{(order[f'{leg}_trigger_value'] - paid) * trade.filled:+,.0f}")
                    for name, color, leg in (("STOP", STOP, "lower"), ("TARGET", TARGET, "upper"))]
            body = Group(
                Text.assemble((f"SELL {trade.filled} {trade.symbol}", "bold"), "  ·  whichever comes first  ·  "
                              f"bought at {paid:,.2f}"), "", price_table(*rows), "",
                Text("Kite does NOT ask again: confirming here places it. A gap below the stop limit can leave it unsold. "
                     "Selling needs DDPI or a TPIN.", "dim"))
            if await self.push_screen_wait(Confirm("Protective GTT through Kite", body, trade.symbol)):
                trade = await self.desk.protect(trade)
                self.notify(f"GTT {trade.gtt_id} is active", title=f"{trade.symbol} protected")
        except (KiteError, TradeError) as exc:
            self.notify(str(exc), title="GTT not placed", severity="error", timeout=15)
        finally:
            self.busy = False
            self.show_journal()

    @work(group="order")
    async def action_cancel(self) -> None:
        trade = self.selected_trade()
        if not trade or self.busy:
            return
        self.busy = True
        try:
            link = await self.desk.cancel(trade)
            if link:
                self.browse(link)
            self.notify("Approve the cancellation in your browser" if link else "Cancelled", title=trade.symbol)
        except (KiteError, TradeError) as exc:
            self.notify(str(exc), title="Not cancelled", severity="error")
        finally:
            self.busy = False
            self.show_journal()

    def action_approval(self) -> None:
        trade = self.selected_trade()
        if not trade:
            return
        try:
            if trade.status != AWAITING:
                raise TradeError("This row is not waiting for approval")
            self.browse(self.desk.approval_link(trade))
        except TradeError as exc:
            self.notify(str(exc), severity="warning")

    @work(group="order")
    async def action_delete_row(self) -> None:
        trade = self.selected_trade()
        if not trade or self.busy:
            return
        self.busy = True
        try:
            await self.delete_row(trade)
        except (KiteError, TradeError) as exc:
            self.notify(str(exc), title="Not deleted", severity="error", timeout=15)
        finally:
            self.busy = False
            self.show_journal()
            self.recalculate()

    async def delete_row(self, trade: Trade) -> None:
        cancel, only, wait = "Cancel the order in Kite, then delete this row", \
            "Delete this row only: the order STAYS ACTIVE in Kite, unwatched", "Delete it when its approval link has ended"
        keep, name = "Keep it", f"{trade.mode} {trade.symbol} ({trade.status})"
        if trade.mode != LIVE or trade.status not in OPEN_STATES:
            if await self.push_screen_wait(Choose(f"Delete {name}?", ["Delete", keep])) == "Delete":
                self.desk.delete(self.journal.get(trade.id))
            return
        if trade.status in (WORKING, AWAITING):
            options = [cancel, only, keep] if trade.status == WORKING else [wait, keep]
            choice = await self.push_screen_wait(Choose(f"Delete {name}?", options))
            now = self.journal.get(trade.id)
            if choice in (None, keep):
                return
            if now.status != trade.status:
                raise TradeError(f"It changed to {now.status} in the meantime. Look at it again")
            if choice == cancel:
                link = await self.desk.cancel(now)
                self.desk.delete(now, when_ended=True)
                if link:
                    self.browse(link)
                self.notify("Approve the cancellation in your browser. The row goes away once Kite confirms it"
                            if link else "Cancelling. The row goes away once Kite confirms it", title=trade.symbol, timeout=15)
                return
            if choice == wait:
                self.desk.delete(now, when_ended=True)
                self.notify("Do not approve it. If you do, the order is tracked again", title=trade.symbol, timeout=15)
                return
        risk = {WORKING: "The order stays active in Kite. If it fills, you will own shares with NO STOP and no alert.",
                CHECK: "It is not known whether Kite has this order. If it does, it can still fill, with NO STOP and no alert.",
                FILLED: "You own these shares and they have NO CONFIRMED STOP. The alert ends and no GTT will be placed.",
                PROTECTED: "The shares and their GTT stay in Kite, but you get no alert if the GTT fails to sell."}[trade.status]
        if await self.push_screen_wait(Confirm(f"Delete {name}?", risk + "\nNothing is sent to Kite.", trade.symbol)):
            now = self.journal.get(trade.id)
            if now.status != trade.status:
                raise TradeError(f"It changed to {now.status} in the meantime. Look at it again")
            self.desk.delete(now)

    @work
    async def action_close_row(self) -> None:
        trade = self.selected_trade()
        if not trade or trade.status not in OPEN_STATES:
            return
        if trade.mode == LIVE and not await self.push_screen_wait(Confirm(
                "Stop tracking this trade?", "Its risk will no longer count towards your limits.\n"
                "Nothing is sent to Kite: any order, position or GTT there stays as it is.", trade.symbol)):
            return
        bars = self.market.bars.get(trade.symbol) if self.market else None
        price = float(bars["Close"].iloc[-1]) if trade.mode == PAPER and trade.filled and bars is not None else None
        self.desk.close(trade, price)
        self.show_journal()
        self.recalculate()


def only_copy():
    """Two terminals could each place a GTT for the same shares. The lock ends with the process."""
    handle = open(home() / "tui.lock", "w")
    try:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:         # Windows has no fcntl
        pass
    except OSError:
        raise SystemExit("Screeni-py is already open in another window. Use that one, or quit it first with q.") from None
    return handle


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(prog="screenipy tui", description="Momentum terminal")
    parser.add_argument("--universe", default="Nifty 500", choices=list(UNIVERSES))
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--self-test", action="store_true", help="check this installation and exit")
    args = parser.parse_args()
    if getattr(sys, "frozen", False) and "LD_LIBRARY_PATH_ORIG" in os.environ:
        # Packaged Linux builds change this for themselves; the browser they open for Kite must not inherit it.
        os.environ["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH_ORIG"]
    elif getattr(sys, "frozen", False):
        os.environ.pop("LD_LIBRARY_PATH", None)
    if args.self_test:
        from tui.selftest import main as self_test
        self_test()
        return
    lock = only_copy()
    # Anything printed to the terminal would corrupt the display.
    logging.basicConfig(filename=home() / "tui.log", level=logging.WARNING, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    Terminal(args.universe).run()
    lock.close()


if __name__ == "__main__":
    main()
