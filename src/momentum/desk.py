"""Turns a sized plan into a paper trade or a Kite order, and keeps the journal truthful."""
import asyncio
import datetime as dt
import io
import json
import logging
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import pandas as pd
import requests

from momentum.data import now_ist
from momentum.journal import (AWAITING, CHECK, CLOSED, FILLED, OPEN_STATES, PROTECTED, WORKING, Journal, Trade)
from momentum.kite import KiteClient, KiteError, KiteUnavailable
from momentum.paths import cache_dir
from momentum.risk import GTT_BUFFER, Plan, round_tick

logger = logging.getLogger(__name__)

PAPER, LIVE = "PAPER", "LIVE"
APPROVAL_LIFETIME = dt.timedelta(minutes=6)     # Kite's links last five


NOT_SENT = "Not sent"
RETRY = 300        # seconds before a GTT that Kite refused is asked for again under the same login
GRACE = 20         # seconds Kite gets to act on a crossed stop or target before it counts as a failure


class TradeError(RuntimeError):
    """A safety check stopped the action. Nothing was sent."""


class NotYet(TradeError):
    """The GTT cannot be placed right now. Nothing was sent, so it is safe to look again later."""


class Refused(TradeError):
    """Kite turned the GTT down and shows none. Seen with a login from before 6 am: reading still worked, placing did not."""


@dataclass
class Position:
    """One line of the account, next to the stop and target meant for it."""
    symbol: str
    product: str
    quantity: int
    average: Optional[float]
    price: float
    profit: Optional[float]
    stop: Optional[float] = None
    target: Optional[float] = None
    state: str = ""
    alarm: str = ""             # needs a person now
    warning: str = ""


@dataclass(frozen=True)
class Live:
    """Today's candle so far, from Kite."""
    symbol: str
    day: dt.date
    open: float
    high: float
    low: float
    last: float
    volume: float


@dataclass
class LiveQuote:
    price: float
    lower_circuit: Optional[float]
    upper_circuit: Optional[float]
    cash: float


def tick_sizes() -> dict[str, float]:
    """Kite's public instrument list for NSE shares, refreshed daily."""
    path = cache_dir() / f"kite_ticks_{now_ist():%Y%m%d}.json"
    if path.exists():
        return json.loads(path.read_text())
    response = requests.get("https://api.kite.trade/instruments/NSE", timeout=30)
    response.raise_for_status()
    frame = pd.read_csv(io.StringIO(response.text), keep_default_na=False)
    frame = frame[(frame["instrument_type"] == "EQ") & (frame["segment"] == "NSE")]
    ticks = {str(s): float(t) for s, t in zip(frame["tradingsymbol"], frame["tick_size"]) if float(t) > 0}
    if not ticks:
        raise TradeError("Kite's instrument list was empty")
    for old in cache_dir().glob("kite_ticks_*.json"):
        old.unlink(missing_ok=True)
    path.write_text(json.dumps(ticks))
    return ticks


def order_variety(now: Optional[dt.datetime] = None) -> str:
    """Kite takes regular orders in market hours and after-market orders otherwise."""
    now = now or now_ist()
    return "regular" if now.weekday() < 5 and dt.time(9, 0) <= now.time() < dt.time(15, 30) else "amo"


def session_day(created: dt.datetime) -> dt.date:
    """The weekday on which an order can trade. Exchange holidays are not known here."""
    day = created.date()
    if created.time() >= dt.time(15, 30):
        day += dt.timedelta(days=1)
    while day.weekday() > 4:
        day += dt.timedelta(days=1)
    return day


def find_order_id(value) -> Optional[str]:
    if isinstance(value, dict):
        if value.get("order_id"):
            return str(value["order_id"])
        if isinstance(value.get("text"), str):
            try:
                return find_order_id(json.loads(value["text"]))
            except ValueError:
                return None
        value = list(value.values())
    if isinstance(value, list):
        return next((found for found in map(find_order_id, value) if found), None)
    return None


def _error_text(result) -> str:
    content = (result or {}).get("content") or []
    text = " ".join(str(c.get("text", "")) for c in content if isinstance(c, dict)).strip()
    try:
        # After an approval, Kite wraps its reason in JSON along with the approval details.
        return str(json.loads(text)["message"])
    except (ValueError, KeyError, TypeError):
        return text


class Desk:
    def __init__(self, journal: Journal, client: Optional[KiteClient] = None):
        self.journal, self.client = journal, client
        self._protecting = asyncio.Lock()
        self._since: dict[tuple, float] = {}
        self._refused: dict[int, tuple] = {}    # trade -> the login Kite refused its GTT under, and when

    # -- paper -------------------------------------------------------------------------------

    def paper(self, plan: Plan) -> Trade:
        self._check(plan, PAPER)
        return self.journal.add(plan, PAPER, "paper", WORKING, "waiting for price")

    def mark_paper(self, trade: Trade, price: float) -> Trade:
        """Advance a paper trade using the latest price seen; the path in between is not known."""
        if trade.mode != PAPER:
            return trade
        if trade.status == WORKING:
            reached = price >= trade.entry if trade.order_type == "SL" else price <= trade.entry
            if reached and price <= trade.limit_price:
                trade = self.journal.update(trade.id, status=FILLED, filled=trade.quantity, average=price, note="")
        elif trade.status == FILLED and (price <= trade.stop or price >= trade.target):
            which = "stop" if price <= trade.stop else "target"
            trade = self.journal.update(trade.id, status=CLOSED, exit_price=price, note=f"{which} reached")
        return trade

    # -- live --------------------------------------------------------------------------------

    def _check(self, plan: Plan, mode: str) -> None:
        if not plan.ok or plan.quantity < 1:
            raise TradeError("; ".join(plan.blocks) or "Quantity is zero")
        existing = self.journal.open_trade(plan.symbol, mode)
        if existing:
            raise TradeError(f"{plan.symbol} already has an open {mode.lower()} trade ({existing.status})")

    async def quote(self, symbol: str) -> LiveQuote:
        name = f"NSE:{symbol}"
        reply = await self.client.call("market", mode="quote", instruments=[name])
        row = (reply.get("data") or {}).get(name)
        if not row or not float(row.get("last_price") or 0) > 0:
            raise TradeError(f"Kite has no live price for {symbol}")
        margins = await self.client.call("portfolio", mode="margins")
        cash = (margins.get("equity") or {}).get("net")
        if cash is None:
            raise TradeError("Kite did not report the available funds")
        return LiveQuote(float(row["last_price"]), row.get("lower_circuit_limit") or None,
                         row.get("upper_circuit_limit") or None, float(cash))

    async def today(self, symbol: str) -> Optional[Live]:
        """Today's candle so far, or None if the share has not traded today."""
        name = f"NSE:{symbol}"
        row = ((await self.client.call("market", mode="quote", instruments=[name])).get("data") or {}).get(name) or {}
        prices, traded = row.get("ohlc") or {}, str(row.get("last_trade_time") or "")[:10]
        values = [float(v or 0) for v in (prices.get("open"), prices.get("high"), prices.get("low"), row.get("last_price"))]
        if traded != f"{now_ist():%Y-%m-%d}" or min(values) <= 0:       # Kite repeats the last session on a holiday
            return None
        return Live(symbol, now_ist().date(), *values, float(row.get("volume") or row.get("volume_traded") or 0))

    async def shares(self, symbol: str) -> Optional[int]:
        """Delivery shares in the account now, or None if Kite does not list the symbol at all."""
        # Bought or sold today is in positions; everything older, settled or not, is in holdings.
        found = [int(row.get("quantity") or 0) for row in await self.client.pages("portfolio", mode="positions")
                 if row.get("tradingsymbol") == symbol and row.get("view", "net") == "net" and row.get("product") == "CNC"]
        for row in await self.client.pages("portfolio", mode="holdings", type="full"):
            if row.get("tradingsymbol") == symbol:
                settled = row.get("realised_quantity")
                found.append(int((row.get("quantity") if settled is None else settled) or 0) + int(row.get("t1_quantity") or 0))
        return sum(found) if found else None

    def maybe_late(self, symbol: Optional[str] = None) -> list[Trade]:
        """Orders written off in the last day. Kite has been seen to list an order minutes after refusing it."""
        since = now_ist() - dt.timedelta(days=1)
        return [t for t in self.journal.all(LIVE) if t.status == NOT_SENT and symbol in (None, t.symbol)
                and dt.datetime.fromisoformat(t.created) > since]

    async def find_late(self, symbol: Optional[str] = None) -> list[Trade]:
        """Written-off orders that did reach Kite. They are tracked again from here on."""
        waiting = self.maybe_late(symbol)
        orders = await self.client.pages("orders", mode="list") if waiting else []
        found = []
        for trade in waiting:
            match = self._match(trade, orders)
            if match:
                found.append(self._apply(self.journal.update(trade.id, order_id=str(match["order_id"])), match))
        return found

    @staticmethod
    def _match(trade: Trade, orders: list[dict]) -> Optional[dict]:
        return next((o for o in orders if trade.tag in (o.get("tag"), *(o.get("tags") or []))
                     or (trade.order_id and str(o.get("order_id")) == trade.order_id)), None)

    async def submit(self, plan: Plan) -> Trade:
        """Send one entry order. The journal row exists before anything leaves this machine."""
        self._check(plan, LIVE)
        if await self.find_late(plan.symbol):
            self._check(plan, LIVE)
            raise TradeError(f"An earlier {plan.symbol} order did reach Kite. See the journal before buying again")
        held = await self.shares(plan.symbol) or 0
        live = await self.quote(plan.symbol)
        if plan.value > live.cash:
            raise TradeError(f"Order needs ₹{plan.value:,.0f} but only ₹{live.cash:,.0f} is available")
        if live.price <= plan.stop:
            raise TradeError(f"Price {live.price:g} has fallen to the stop")
        if plan.order_type == "SL" and live.price >= plan.entry:
            raise TradeError(f"Price {live.price:g} has already crossed the trigger {plan.entry:g}. Plan again")
        if plan.order_type == "LIMIT" and plan.limit > live.price * 1.02:
            raise TradeError(f"Price fell to {live.price:g}; the limit {plan.limit:g} is now too high. Plan again")
        if live.upper_circuit and plan.limit > live.upper_circuit:
            raise TradeError(f"Order price is above the day's upper circuit {live.upper_circuit:g}")
        variety = order_variety()
        trade = self.journal.add(plan, LIVE, variety, CHECK, "sending", auto_protect=True, held_before=held)
        order = dict(mode="place", approval_method="browser", variety=variety, exchange="NSE", tradingsymbol=plan.symbol,
                     transaction_type="BUY", quantity=plan.quantity, product="CNC", order_type=plan.order_type,
                     price=plan.limit, validity="DAY", tag=trade.tag)
        if plan.order_type == "SL":
            order["trigger_price"] = plan.entry
        try:
            reply = await self.client.call("orders", **order)
        except KiteUnavailable as exc:
            return self.journal.update(trade.id, note=f"{exc}. Do not resend; refresh to reconcile")
        except KiteError as exc:
            # Kite's server reports its own timeouts this way too, so look before concluding.
            trade = self.journal.update(trade.id, note=str(exc)[:300])
            return await self._reconcile(trade, absent="Rejected")
        return self._after_reply(trade, reply)

    def _after_reply(self, trade: Trade, reply: dict) -> Trade:
        if reply.get("status") == "approval_required" and reply.get("approval_id"):
            return self.journal.update(trade.id, status=AWAITING, approval_id=reply["approval_id"],
                                       approval_url=reply.get("approval_url"), note="approve in your browser")
        order_id = find_order_id(reply)
        if order_id:
            return self.journal.update(trade.id, status=WORKING, order_id=order_id, note="accepted by Kite")
        return self.journal.update(trade.id, note="unrecognised reply. Do not resend; refresh to reconcile")

    def approval_link(self, trade: Trade) -> str:
        """The approval page, only if it is on the server this client talks to."""
        link, server = urlparse(trade.approval_url or ""), urlparse(self.client.url)
        if (link.scheme, link.netloc) != (server.scheme, server.netloc):
            raise TradeError("The approval link does not point to Kite, so it was not opened")
        return trade.approval_url

    async def refresh(self, trade: Trade) -> Trade:
        """Read-only: bring one live trade up to date with Kite."""
        if trade.mode != LIVE or trade.status not in (AWAITING, CHECK, WORKING):
            return trade
        if trade.held_before is None and not trade.filled:
            # Counted before asking about the order, so a fill in between cannot be mistaken for older shares.
            held = await self.shares(trade.symbol) or 0
            trade = await self._refresh(trade)
            if trade.status in (AWAITING, WORKING) and not trade.filled:
                trade = self.journal.update(trade.id, held_before=held)
            return trade
        return await self._refresh(trade)

    async def _refresh(self, trade: Trade) -> Trade:
        if trade.status == AWAITING:
            return await self._refresh_approval(trade)
        if trade.status == CHECK and not trade.order_id:
            return await self._reconcile(trade)
        return await self._refresh_order(trade)

    async def _refresh_approval(self, trade: Trade) -> Trade:
        try:
            reply = await self.client.call("orders", mode="approval_status", approval_id=trade.approval_id)
        except KiteUnavailable:
            raise
        except KiteError as exc:
            return await self._reconcile(self.journal.update(trade.id, status=CHECK, note=str(exc)[:300]))
        status = reply.get("status")
        if status in ("approval_required", "submitting"):
            return trade
        if status in ("declined", "expired"):
            return self.journal.update(trade.id, status=status.capitalize(), note="nothing was submitted")
        if status == "approved_for_later":
            return self.journal.update(trade.id, note="saved for later on Kite, no order placed. Revoke it there to discard")
        order_id = find_order_id(reply.get("result"))
        if status == "submitted" and order_id:
            return await self._refresh_order(self.journal.update(trade.id, status=WORKING, order_id=order_id, note=""))
        detail = _error_text(reply.get("result")) or f"approval ended as {status}"
        return await self._reconcile(self.journal.update(trade.id, status=CHECK, note=detail[:300]))

    async def _reconcile(self, trade: Trade, absent: str = NOT_SENT) -> Trade:
        """Settle an unknown outcome by looking for our tag in Kite's order book."""
        created = dt.datetime.fromisoformat(trade.created)
        try:
            orders = await self.client.pages("orders", mode="list")
        except KiteError as exc:
            return self.journal.update(trade.id, note=f"{trade.note} (order book unavailable: {exc})"[:300])
        match = self._match(trade, orders)
        if match:
            return self._apply(self.journal.update(trade.id, order_id=str(match["order_id"])), match)
        if created.date() != now_ist().date():      # the book covers one day, so absence proves nothing
            return await self._settle(trade)
        # The book can lag, and an approval link can still be used until it expires.
        if now_ist() - created < APPROVAL_LIFETIME:
            return self.journal.get(trade.id)
        return self.journal.update(trade.id, status=absent, note=f"not in Kite's order book. {trade.note}"[:300])

    async def _settle(self, trade: Trade) -> Trade:
        """Kite lists an order for one day only. After that, the shares in the account show what happened."""
        held = await self.shares(trade.symbol) or 0
        if held and trade.held_before is None:
            return self.journal.update(trade.id, status=CHECK, note=f"Kite holds {held} shares and no longer lists this order,"
                                       " so it is unclear if they came from it. Check in Kite")
        gained = held - (trade.held_before or 0)
        if 0 < gained <= trade.quantity:
            note = "NO STOP YET: placing it now" if trade.auto_protect else "NO STOP YET: press g to place it"
            return self.journal.update(trade.id, status=FILLED, filled=gained, note=note)
        if gained > trade.quantity:
            return self.journal.update(trade.id, status=CHECK, note=f"the account gained {gained} shares but this order was for"
                                       f" {trade.quantity}. Check in Kite")
        if trade.filled:
            return self.journal.update(trade.id, status=CHECK, note=f"{trade.filled} shares were bought but Kite no longer"
                                       " shows them. If you sold them, press c")
        # Overnight, shares can be in neither list, so absence only counts once a later session is open.
        now, day = now_ist(), session_day(dt.datetime.fromisoformat(trade.created))
        if now.date() > day and now.weekday() < 5 and dt.time(9, 15) <= now.time() < dt.time(15, 30):
            return self.journal.update(trade.id, status="Expired", note="not filled: Kite shows no shares from it")
        return self.journal.update(trade.id, status=CHECK, note="Kite no longer lists this order and shows no shares from it."
                                   " Looking again in the next session")

    async def _refresh_order(self, trade: Trade) -> Trade:
        try:
            reply = await self.client.call("orders", mode="history", order_id=trade.order_id)
        except KiteUnavailable:
            raise
        except KiteError as exc:
            # If the login ended, this raises too and nothing is concluded.
            match = self._match(trade, await self.client.pages("orders", mode="list"))
            if match:
                return self._apply(trade, match)
            if dt.datetime.fromisoformat(trade.created).date() != now_ist().date():
                return await self._settle(trade)
            return self.journal.update(trade.id, status=CHECK, note=f"{exc}. Check this order in Kite"[:300])
        rows = reply.get("data") or []
        return self._apply(trade, rows[-1]) if rows else trade

    def _apply(self, trade: Trade, order: dict) -> Trade:
        status = str(order.get("status") or "").upper()
        filled = int(order.get("filled_quantity") or 0)
        average = float(order.get("average_price") or 0) or None
        if status == "COMPLETE" or (status.startswith("CANCELLED") and filled):
            state = FILLED
            note = "NO STOP YET: placing it now" if trade.auto_protect else "NO STOP YET: press g to place it"
        elif status.startswith("CANCELLED"):
            state, note = "Cancelled", ""
        elif status == "REJECTED":
            state, note = "Rejected", str(order.get("status_message") or "rejected by the exchange or broker")
        else:
            state, note = WORKING, status.lower()
            if filled:
                note = f"{filled} bought, NO STOP until the rest fills or is cancelled"
        return self.journal.update(trade.id, status=state, filled=filled, average=average, note=note[:300])

    async def cancel(self, trade: Trade) -> Optional[str]:
        """Ask Kite to cancel a working order. Returns an approval link if one is needed."""
        if trade.mode == PAPER:
            if trade.status != WORKING:
                raise TradeError("Only a waiting order can be cancelled")
            self.journal.update(trade.id, status="Cancelled")
            return None
        if trade.status != WORKING or not trade.order_id:
            raise TradeError("Only a working order can be cancelled")
        reply = await self.client.call("orders", mode="cancel", approval_method="browser", variety=trade.variety,
                                       order_id=trade.order_id)
        if reply.get("status") != "approval_required":
            return None
        return self.approval_link(self.journal.update(trade.id, approval_url=reply.get("approval_url"),
                                                      note="approve the cancellation in your browser"))

    def protection(self, trade: Trade, price: float) -> dict:
        """The stop + target GTT for a filled trade. Kite has no approval step for these."""
        self._check_filled(trade)
        if price <= trade.stop:
            raise NotYet(f"PRICE {price:,.2f} IS BELOW YOUR STOP {trade.stop:,.2f}. Exit in Kite now")
        if price >= trade.target:
            raise NotYet(f"PRICE {price:,.2f} IS ABOVE YOUR TARGET {trade.target:,.2f}. Exit in Kite to book the profit")
        return dict(mode="place", exchange="NSE", tradingsymbol=trade.symbol, last_price=price, transaction_type="SELL",
                    product="CNC", trigger_type="two-leg",
                    upper_trigger_value=trade.target, upper_quantity=trade.filled, upper_limit_price=trade.target,
                    lower_trigger_value=trade.stop, lower_quantity=trade.filled,
                    lower_limit_price=round_tick(trade.stop * (1 - GTT_BUFFER), trade.tick, up=False))

    @staticmethod
    def _check_filled(trade: Trade) -> None:
        if trade.mode != LIVE or trade.status != FILLED or trade.filled < 1:
            raise TradeError("Only a filled live trade can be protected")

    @staticmethod
    def _own(trade: Trade, held: Optional[int]) -> int:
        """How many of the shares bought by this trade are still in the account."""
        if held is None and session_day(dt.datetime.fromisoformat(trade.created)) >= now_ist().date():
            return trade.filled     # the order book says bought today; positions can lag, and there is nothing else to sell
        return max(0, (held or 0) - (trade.held_before or 0))

    async def _check_shares(self, trade: Trade) -> None:
        """A stop must only sell shares this trade bought and the account still has."""
        own = self._own(trade, await self.shares(trade.symbol))
        if own < trade.filled:
            raise NotYet(f"Kite shows {own} of the {trade.filled} shares bought. If you sold them, select the row and press c")

    async def protect(self, trade: Trade) -> Trade:
        """Place the GTT once. An unanswered request is never repeated without a look at Kite's list."""
        async with self._protecting:
            trade = self.journal.get(trade.id)
            self._check_filled(trade)
            for gtt in await self.client.pages("gtt", mode="list"):
                condition = gtt.get("condition") or {}
                if condition.get("tradingsymbol") != trade.symbol or gtt.get("status") != "active":
                    continue
                if self._is_ours(gtt, trade):       # an earlier request got through without an answer
                    return self._protected(trade, gtt["id"])
                raise TradeError(f"{trade.symbol} already has an active GTT ({gtt.get('id')}). Review it in Kite;"
                                 " if it covers these shares, select the row and press c")
            await self._check_shares(trade)
            order = self.protection(trade, (await self.quote(trade.symbol)).price)
            # Recorded first: after a crash or a cancelled call, nothing may send this again by itself.
            self.journal.update(trade.id, auto_protect=0, note="GTT OUTCOME UNKNOWN: press g to check and finish")
            try:
                reply = await self.client.call("gtt", **order)
            except KiteUnavailable as exc:
                raise TradeError(f"{exc}. The GTT may or may not exist; press g to check") from exc
            except KiteError as exc:
                return await self._after_refusal(trade, exc)
            if not reply.get("trigger_id"):
                raise TradeError("Kite did not return a GTT id; press g to check")
            return self._protected(trade, reply["trigger_id"])

    async def _after_refusal(self, trade: Trade, reason: KiteError) -> Trade:
        """Kite's server gives the same short answer for every failure, so its list decides what is true."""
        try:
            gtts = await self.client.pages("gtt", mode="list")
        except KiteError:
            raise TradeError(f"{reason}. The GTT may or may not exist; press g to check") from reason
        for gtt in gtts:
            if gtt.get("status") == "active" and self._is_ours(gtt, trade):
                return self._protected(trade, gtt["id"])
        self._refused[trade.id] = (self.client.login_id(), time.monotonic())
        message = "KITE REFUSED THE STOP AND TARGET and shows none. " + (
            f"Its reason: {str(reason).rstrip('. ')}. Trying again in 5 minutes" if self.client.explains
            else "Press k to log in again; they are then placed")
        self.journal.update(trade.id, auto_protect=1, note=f"NO STOP: {message}")
        raise Refused(f"{message}. If that fails too, create the GTT in Kite"
                      + ("" if self.client.explains else f". Kite said: {reason}")) from reason

    def refused(self, trade: Trade) -> bool:
        """True for a while under the login that Kite refused, when asking again would only be refused again."""
        login, when = self._refused.get(trade.id, (None, None))
        return when is not None and login == self.client.login_id() and time.monotonic() - when < RETRY

    def _protected(self, trade: Trade, gtt_id) -> Trade:
        return self.journal.update(trade.id, status=PROTECTED, gtt_id=str(gtt_id), auto_protect=0, note="stop and target set")

    @staticmethod
    def _is_ours(gtt: dict, trade: Trade) -> bool:
        triggers = sorted(float(v) for v in (gtt.get("condition") or {}).get("trigger_values") or [])
        legs = gtt.get("orders") or []
        return (len(triggers) == 2 and len(legs) == 2
                and abs(triggers[0] - trade.stop) < 0.005 and abs(triggers[1] - trade.target) < 0.005
                and all(leg.get("transaction_type") == "SELL" and int(leg.get("quantity") or 0) == trade.filled for leg in legs))

    # -- positions ---------------------------------------------------------------------------

    async def positions(self) -> list[Position]:
        """Everything in the account with its P&L, and whether each stop and target did its job. Sends no order."""
        day = [r for r in await self.client.pages("portfolio", mode="positions") if r.get("view", "net") == "net"]
        holdings = await self.client.pages("portfolio", mode="holdings", type="full")
        gtts = await self.client.pages("gtt", mode="list")
        trades = [t for t in self.journal.all(LIVE) if t.status in (FILLED, PROTECTED)]
        lines: dict[tuple, dict] = {}
        for row in holdings:
            settled = row.get("realised_quantity")
            quantity = int((row.get("quantity") if settled is None else settled) or 0) + int(row.get("t1_quantity") or 0)
            line = lines.setdefault((row["tradingsymbol"], "CNC"), dict(row=row, quantity=0, cost=0.0, held=True))
            line["quantity"] += quantity
            line["cost"] += quantity * float(row.get("average_price") or 0)
        for row in day:
            quantity, key = int(row.get("quantity") or 0), (row["tradingsymbol"], row.get("product") or "")
            line = lines.setdefault(key, dict(row=row, quantity=0, cost=0.0, held=False))
            average = float(row.get("average_price") or 0)
            if quantity < 0 and line["held"] and line["quantity"]:
                average = line["cost"] / line["quantity"]       # selling holdings does not change what the rest cost
            line["quantity"] += quantity
            line["cost"] += quantity * average
        for trade in trades:        # a fill that positions do not show yet
            lines.setdefault((trade.symbol, "CNC"), dict(row={"exchange": "NSE"}, quantity=None, cost=0.0, held=False))
        prices = await self._prices(lines)
        result = []
        for (symbol, product), line in lines.items():
            row, quantity, price = line["row"], line["quantity"], prices.get((symbol, product), 0.0)
            shown = quantity or 0
            average = line["cost"] / quantity if quantity else None
            if product != "CNC" or (not shown and not line["held"]):
                profit = float(row["pnl"]) if row.get("pnl") is not None else None      # includes contract multipliers
            else:
                profit = (price - average) * quantity if average and price else None
            item = Position(symbol, product, shown, average, price, profit, state="" if shown else "closed today")
            mine = next((t for t in trades if t.symbol == symbol), None) if product == "CNC" else None
            theirs = [g for g in gtts if (g.get("condition") or {}).get("tradingsymbol") == symbol]
            if mine:
                item.stop, item.target = mine.stop, mine.target
                await self._judge(item, mine, self._own(mine, quantity), theirs)
            elif shown:
                active = next((g for g in theirs if g.get("status") == "active"), None)
                item.state = "GTT set in Kite" if active else "not from this app"
                triggers = sorted(float(v) for v in active["condition"].get("trigger_values") or []) if active else []
                if len(triggers) == 2:
                    item.stop, item.target = triggers
            result.append(item)
        return sorted(result, key=lambda p: (not p.alarm, not p.warning, not p.quantity, p.symbol))

    async def _prices(self, lines: dict) -> dict:
        names = {key: f"{line['row'].get('exchange') or 'NSE'}:{key[0]}" for key, line in lines.items()}
        quotes = {}
        if names:
            wanted = list(dict.fromkeys(names.values()))
            quotes = (await self.client.call("market", mode="quote", instruments=wanted)).get("data") or {}
        return {key: float((quotes.get(name) or {}).get("last_price") or lines[key]["row"].get("last_price") or 0)
                for key, name in names.items()}

    async def _judge(self, item: Position, trade: Trade, own: int, gtts: list[dict]) -> None:
        """Compare what should have happened to a tracked trade with what the account shows."""
        if trade.status == FILLED:
            item.state = "NO STOP"      # the pool is already placing it, or already raising the alarm
            return
        gtt = next((g for g in gtts if str(g.get("id")) == trade.gtt_id), None)
        status = str((gtt or {}).get("status") or "missing")
        now = now_ist()
        in_session = now.weekday() < 5 and dt.time(9, 15) <= now.time() < dt.time(15, 30)
        if not own:
            if not in_session:          # overnight, shares can be in neither of Kite's lists
                item.state = "checking when the market opens"
            elif status == "active":
                item.warning = "the shares are gone but the GTT is still active. Delete it in Kite so it cannot sell again"
            else:
                self.journal.update(trade.id, status=CLOSED, exit_price=await self._sold_at(trade.symbol),
                                    note=f"shares sold (GTT {status})")
                item.state = "sold"
            return
        crossed = "STOP" if 0 < item.price <= trade.stop else "TARGET" if item.price >= trade.target else ""
        level = trade.stop if crossed == "STOP" else trade.target
        if status == "active" and not crossed:
            self._since.pop((trade.id, "late"), None)
            item.state = "protected"
            if own < trade.filled:
                item.warning = f"only {own} of {trade.filled} shares are left but the GTT sells {trade.filled}. Modify it in Kite"
            return
        hit = f"{crossed} {level:,.2f} REACHED (now {item.price:,.2f}), " if crossed else ""
        if status not in ("active", "triggered"):
            item.state = "NO STOP"
            item.alarm = f"{hit}STILL HOLDING {own} SHARES WITH NO STOP: the GTT is {status}. Set a new one or exit in Kite"
            return
        if status == "active" and not in_session:       # GTTs act on trades, and there are none now
            item.state, item.warning = "protected", f"{hit}market closed. The GTT should act when it opens; watch the open"
            return
        # Both a trigger and its sale take a moment.
        first = self._since.setdefault((trade.id, "late"), time.monotonic())
        item.state = "exiting"
        if time.monotonic() - first >= GRACE:
            item.state = "NOT SOLD"
            why = "the GTT triggered but its order did not fill" if status == "triggered" else "the GTT did not trigger"
            item.alarm = f"{hit}STILL HOLDING {own} SHARES: {why}{self._reason(gtt)}. Exit in Kite now"

    @staticmethod
    def _reason(gtt: Optional[dict]) -> str:
        for leg in (gtt or {}).get("orders") or []:
            result = leg.get("result") or {}
            text = (result.get("order_result") or {}).get("rejection_reason") or result.get("rejection_reason")
            if text:
                return f" ({str(text)[:120]})"
        return ""

    async def _sold_at(self, symbol: str) -> Optional[float]:
        """Average price of today's completed sales, or None if they are not in today's book."""
        sales = [(int(o.get("filled_quantity") or 0), float(o.get("average_price") or 0))
                 for o in await self.client.pages("orders", mode="list")
                 if o.get("tradingsymbol") == symbol and o.get("transaction_type") == "SELL"]
        total = sum(q for q, _ in sales)
        return sum(q * p for q, p in sales) / total if total else None

    # -- journal rows ------------------------------------------------------------------------

    def delete(self, trade: Trade, when_ended: bool = False) -> Trade:
        """Take a row out of the journal's view. Sends nothing to Kite; an open row also stops being tracked."""
        if when_ended:
            return self.journal.update(trade.id, hidden=2)
        if trade.status in OPEN_STATES:
            return self.journal.update(trade.id, status=CLOSED, hidden=1, note="deleted by you in this journal only")
        return self.journal.update(trade.id, hidden=1)

    def close(self, trade: Trade, exit_price: Optional[float] = None) -> Trade:
        """Stop tracking a trade. Sends nothing to Kite."""
        return self.journal.update(trade.id, status=CLOSED, exit_price=exit_price, note="closed by you in this journal only")
