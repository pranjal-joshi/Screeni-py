"""The order path, end to end, against a local fake of Kite's MCP server. Nothing here is real."""
import asyncio
import datetime as dt
import sqlite3
import threading

import httpx
import momentum_helpers as helpers
import pandas as pd
import pytest
from fake_kite import FakeKite

from momentum import desk as desk_module
from momentum import journal as journal_module
from momentum.data import MarketData, Quality, now_ist
from momentum.desk import LIVE, PAPER, Desk, NotYet, Refused, TradeError, order_variety, session_day
from momentum.journal import AWAITING, CHECK, CLOSED, FILLED, PROTECTED, WORKING, Journal
from momentum.kite import KiteClient, KiteError, KiteUnavailable, TokenStore
from momentum.risk import RiskSettings, build_plan


def noon():
    return dt.datetime(2026, 12, 23, 12, tzinfo=now_ist().tzinfo)       # a Wednesday


@pytest.fixture(scope="module")
def server():
    with FakeKite().running() as running:
        yield running


@pytest.fixture
def kite(server, tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENIPY_HOME", str(tmp_path))
    # Midday, so that ageing an order by minutes never crosses midnight
    for module in (desk_module, journal_module):
        monkeypatch.setattr(module, "now_ist", noon)
    server.reset()
    return server


def browser(url):
    """The person logging in: follow Kite's redirect back to the local callback."""
    threading.Thread(target=lambda: httpx.get(url, follow_redirects=True), daemon=True).start()


@pytest.fixture
async def desk(kite):
    client = KiteClient(browser, kite.url)
    client.timeout = 2
    await client.connect()
    yield Desk(Journal(), client)
    await client.close()


def plan(price=100.0, entry=102.0, stop=97.0, **kwargs):
    return build_plan("SBIN", price, entry, stop, RiskSettings(capital=200_000), **kwargs)


def age(desk, trade, minutes=10):
    with desk.journal._connect() as db:
        db.execute("UPDATE trades SET created=? WHERE id=?",
                   ((noon() - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds"), trade.id))
    return desk.journal.get(trade.id)


# -- session

async def test_login_is_stored_privately_and_reused(kite):
    first = KiteClient(browser, kite.url)
    await first.connect()
    assert (await first.call("portfolio", mode="margins"))["equity"]["net"] == 1_000_000
    await first.close()
    assert TokenStore().path.stat().st_mode & 0o777 == 0o600
    second = KiteClient(lambda url: pytest.fail("asked to log in again"), kite.url)
    await second.connect()
    assert second.connected and kite.logins == 1
    await second.logout()
    assert not second.connected and TokenStore().access_token() is None


async def test_expired_session_never_opens_a_browser_mid_trade(desk, kite):
    kite.tokens.clear()
    desk.client.open_url = lambda url: pytest.fail("opened a login page without being asked")
    with pytest.raises(KiteUnavailable):
        await desk.quote("SBIN")
    assert not kite.orders


async def test_unreachable_server_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENIPY_HOME", str(tmp_path))
    with pytest.raises(KiteUnavailable):
        await KiteClient(browser, "http://127.0.0.1:9/mcp").connect()


async def test_refused_login(kite):
    def refuse(url):
        port = httpx.URL(httpx.URL(url).params["redirect_uri"]).port
        threading.Thread(target=lambda: httpx.get(f"http://127.0.0.1:{port}/callback?error=access_denied"), daemon=True).start()
    with pytest.raises(KiteError, match="access_denied"):
        await KiteClient(refuse, kite.url).connect()


# -- entry orders

async def test_order_from_approval_to_protection(desk, kite):
    trade = await desk.submit(plan())
    assert trade.status == AWAITING and not kite.orders
    sent = next(a for n, a in kite.requests if n == "orders")
    assert {k: sent[k] for k in ("transaction_type", "product", "order_type", "exchange", "validity", "approval_method")} == {
        "transaction_type": "BUY", "product": "CNC", "order_type": "SL", "exchange": "NSE", "validity": "DAY",
        "approval_method": "browser"}
    assert sent["trigger_price"] == 102 and sent["price"] == 102.55 and sent["quantity"] == trade.quantity
    assert desk.approval_link(trade).startswith(kite.base)
    assert (await desk.refresh(trade)).status == AWAITING

    kite.decide(trade.approval_id, "approve")
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and trade.order_id == kite.orders[0]["order_id"]
    with pytest.raises(TradeError):
        await desk.protect(trade)

    kite.fill(average=102.3)
    trade = await desk.refresh(trade)
    assert trade.status == FILLED and trade.average == 102.3 and "NO STOP" in trade.note

    trade = await desk.protect(trade)
    order = kite.gtts[0]["args"]
    assert trade.status == PROTECTED and trade.gtt_id == "77"
    assert order["transaction_type"] == "SELL" and order["trigger_type"] == "two-leg"
    assert order["lower_quantity"] == order["upper_quantity"] == trade.filled
    assert order["lower_limit_price"] < order["lower_trigger_value"] == 97 < order["upper_trigger_value"]
    assert len(kite.orders) == 1


@pytest.mark.parametrize("choice, status", [("declined", "Declined"), ("expired", "Expired")])
async def test_unapproved_orders_release_their_risk(desk, kite, choice, status):
    trade = await desk.submit(plan())
    assert desk.journal.open_risk(LIVE) > 0
    kite.decide(trade.approval_id, choice)
    assert (await desk.refresh(trade)).status == status
    assert desk.journal.open_risk(LIVE) == 0 and not kite.orders


async def test_timeout_after_kite_accepted_is_reconciled_not_resent(desk, kite):
    for _ in range(3):
        kite._place({"tag": "OTHER", "quantity": 1})       # push our order onto a later page
    kite.hang_after_place = True
    trade = await desk.submit(plan())
    assert trade.status == CHECK and len(kite.orders) == 4
    with pytest.raises(TradeError, match="already has an open"):
        await desk.submit(plan())
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and trade.order_id == kite.orders[-1]["order_id"] and len(kite.orders) == 4


async def test_unconfirmed_approval_is_found_by_tag(desk, kite):
    trade = await desk.submit(plan())
    kite.decide(trade.approval_id, "unconfirmed")
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and trade.order_id == kite.orders[0]["order_id"]


async def test_refusal_is_not_declared_dead_until_the_book_is_certain(desk, kite):
    kite.refuse = "Kite API failed to place order: Insufficient funds"
    trade = await desk.submit(plan())
    assert trade.status == CHECK and "Insufficient funds" in trade.note
    trade = await desk.refresh(age(desk, trade))
    assert trade.status == "Not sent" and "Insufficient funds" in trade.note


async def test_refusal_after_approval_shows_kites_reason(desk, kite):
    trade = await desk.submit(plan())
    wrapped = '{"approval_outcome":"approved","message":"Kite API failed to place order: under scheduled maintenance."}'
    kite.approvals[trade.approval_id].update(status="failed", result={"isError": True, "content": [{"text": wrapped}]})
    trade = await desk.refresh(trade)
    assert trade.status == CHECK and trade.note == "Kite API failed to place order: under scheduled maintenance."
    assert (await desk.refresh(age(desk, trade))).status == "Not sent" and not kite.orders


# -- a fill that happened while nobody was watching

def later(monkeypatch, days=1, hour=10):
    moment = (noon() + dt.timedelta(days=days)).replace(hour=hour)
    for module in (desk_module, journal_module):
        monkeypatch.setattr(module, "now_ist", lambda: moment)


@pytest.mark.parametrize("bought, before", [(None, 0), (3, 0), (None, 7)])
async def test_fill_found_on_a_later_day_is_protected(desk, kite, monkeypatch, bought, before):
    kite.remembered = True
    if before:
        kite.holdings = [{"tradingsymbol": "SBIN", "quantity": before, "realised_quantity": before, "t1_quantity": 0}]
    trade = await desk.submit(plan())
    assert trade.held_before == before
    kite.fill(filled=bought)
    kite.next_day()
    later(monkeypatch)
    trade = await desk.refresh(trade)
    assert trade.status == FILLED and trade.filled == (bought or trade.quantity)
    trade = await desk.protect(trade)
    assert trade.status == PROTECTED and kite.gtts[0]["args"]["lower_quantity"] == (bought or trade.quantity)


async def test_unfilled_order_expires_only_once_the_next_session_is_open(desk, kite, monkeypatch):
    kite.remembered = True
    trade = await desk.submit(plan())
    kite.next_day()
    later(monkeypatch, hour=7)
    trade = await desk.refresh(trade)
    assert trade.status == CHECK        # shares may still be moving between Kite's lists
    later(monkeypatch, hour=10)
    assert (await desk.refresh(trade)).status == "Expired"


async def test_shares_of_unclear_origin_are_left_to_the_person(desk, kite, monkeypatch):
    kite.remembered = True
    trade = await desk.submit(plan())
    kite.next_day()
    later(monkeypatch)
    kite.holdings = [{"tradingsymbol": "SBIN", "quantity": trade.quantity + 1, "t1_quantity": 0}]
    assert (await desk.refresh(trade)).status == CHECK
    kite.holdings[0]["quantity"] = trade.quantity
    desk.journal.update(trade.id, held_before=None)
    assert (await desk.refresh(desk.journal.get(trade.id))).status == CHECK and not kite.gtts


async def test_older_rows_learn_what_was_held_while_the_order_still_waits(desk, kite):
    kite.remembered = True
    trade = await desk.submit(plan())
    desk.journal.update(trade.id, held_before=None)
    kite.holdings = [{"tradingsymbol": "SBIN", "quantity": 2, "t1_quantity": 1}]
    assert (await desk.refresh(desk.journal.get(trade.id))).held_before == 3
    desk.journal.update(trade.id, held_before=None)
    kite.fill()
    assert (await desk.refresh(desk.journal.get(trade.id))).held_before is None


async def test_ended_login_concludes_nothing(desk, kite, monkeypatch):
    kite.remembered = True
    trade = await desk.submit(plan())
    later(monkeypatch)
    kite.login_ended = True
    with pytest.raises(KiteError):
        await desk.refresh(trade)
    assert desk.journal.get(trade.id).status == WORKING


async def test_shares_already_sold_get_no_stop(desk, kite):
    trade = await filled(desk, kite)
    kite.positions = [{**p, "quantity": 0} for p in kite.positions]
    with pytest.raises(NotYet, match="shows 0 of"):
        await desk.protect(trade)
    assert not kite.gtts and desk.journal.get(trade.id).auto_protect


async def test_position_that_lags_the_order_book_does_not_delay_the_stop(desk, kite):
    trade = await filled(desk, kite)
    kite.positions = []
    assert (await desk.protect(trade)).status == PROTECTED


async def test_order_that_reaches_kite_late_is_tracked_and_blocks_a_second_buy(desk, kite):
    kite.refuse = "Order request timed out"
    trade = await desk.refresh(age(desk, await desk.submit(plan())))
    assert trade.status == "Not sent"
    kite.refuse, kite.remembered = None, True
    assert not await desk.find_late()
    kite._place({"tradingsymbol": "SBIN", "quantity": trade.quantity, "tag": trade.tag})
    with pytest.raises(TradeError, match="already has an open"):
        await desk.submit(plan())
    assert len(kite.orders) == 1 and desk.journal.get(trade.id).status == WORKING


def test_session_day():
    def at(day, hour):
        return session_day(dt.datetime(2026, 12, day, hour, tzinfo=now_ist().tzinfo)).day
    assert (at(24, 0), at(24, 12), at(23, 20), at(18, 16), at(19, 11)) == (24, 24, 24, 21, 21)


async def test_remembered_permission_is_understood(desk, kite):
    kite.remembered = True
    trade = await desk.submit(plan())
    assert trade.status == WORKING and trade.order_id


async def test_partial_fill_then_cancel_protects_only_what_was_bought(desk, kite):
    kite.remembered = True
    trade = await desk.submit(plan())
    kite.fill(status="OPEN", filled=3)
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and trade.filled == 3
    assert (await desk.cancel(trade)).startswith(kite.base)
    kite.fill(status="CANCELLED", filled=3)
    trade = await desk.protect(await desk.refresh(trade))
    assert kite.gtts[0]["args"]["lower_quantity"] == 3


async def test_rejection_shows_the_reason(desk, kite):
    kite.remembered = True
    trade = await desk.submit(plan())
    kite.orders[-1].update(status="REJECTED", status_message="RMS: margin exceeds")
    trade = await desk.refresh(trade)
    assert trade.status == "Rejected" and "RMS" in trade.note and trade.open_risk == 0


@pytest.mark.parametrize("change", [{"price": 103.0}, {"price": 96.0}, {"cash": 100.0}, {"price": 0}])
async def test_nothing_is_sent_when_the_market_or_cash_disagrees(desk, kite, change):
    for name, value in change.items():
        setattr(kite, name, value)
    with pytest.raises(TradeError):
        await desk.submit(plan())
    assert not desk.journal.all() and not [a for n, a in kite.requests if n == "orders"]


async def test_blocked_plan_cannot_be_submitted(desk, kite):
    with pytest.raises(TradeError):
        await desk.submit(plan(stop=80.0))
    assert not kite.requests or all(n != "orders" for n, _ in kite.requests)


async def test_foreign_approval_link_is_not_opened(desk):
    trade = await desk.submit(plan())
    trade = desk.journal.update(trade.id, approval_url="https://evil.example/order-approvals/1")
    with pytest.raises(TradeError):
        desk.approval_link(trade)


# -- protection

async def filled(desk, kite):
    kite.remembered = True
    trade = await desk.submit(plan())
    kite.fill(average=102.0)
    return await desk.refresh(trade)


async def test_second_gtt_is_refused(desk, kite):
    trade = await filled(desk, kite)
    kite.gtts.append({"id": 5, "status": "active", "condition": {"tradingsymbol": "SBIN"}})
    with pytest.raises(TradeError, match="already has an active GTT"):
        await desk.protect(trade)
    assert len(kite.gtts) == 1


async def test_unanswered_gtt_is_not_repeated(desk, kite):
    trade = await filled(desk, kite)
    kite.gtt_hang = True
    with pytest.raises(TradeError, match="may or may not"):
        await desk.protect(trade)
    unknown = desk.journal.get(trade.id)
    assert "UNKNOWN" in unknown.note and not unknown.auto_protect
    trade = await desk.protect(trade)       # finds the one that got through
    assert trade.status == PROTECTED and len(kite.gtts) == 1


async def test_refused_gtt_waits_for_a_new_login(desk, kite):
    trade = await filled(desk, kite)
    kite.gtt_needs_login = kite.logins + 1
    with pytest.raises(Refused, match="Press k to log in again"):
        await desk.protect(trade)
    trade = desk.journal.get(trade.id)
    assert trade.status == FILLED and trade.auto_protect and "REFUSED" in trade.note
    assert desk.refused(trade) and not kite.gtts
    await desk.client.logout()
    await desk.client.connect()
    assert not desk.refused(trade)
    assert (await desk.protect(trade)).status == PROTECTED and len(kite.gtts) == 1


async def test_gtt_that_exists_despite_a_refusal_is_recognised(desk, kite):
    trade = await filled(desk, kite)
    kite.gtt_false_refusal = True
    assert (await desk.protect(trade)).status == PROTECTED and len(kite.gtts) == 1


async def test_simultaneous_protection_places_one_gtt(desk, kite):
    trade = await filled(desk, kite)
    await asyncio.gather(desk.protect(trade), desk.protect(trade), return_exceptions=True)
    assert len(kite.gtts) == 1 and desk.journal.get(trade.id).status == PROTECTED


def test_older_journals_are_upgraded(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute(journal_module.SCHEMA.split(",\n    auto_protect")[0] + ")")
        db.execute("INSERT INTO trades (tag, created, mode, symbol, order_type, variety, quantity, entry, limit_price, stop,"
                   " target, tick, status) VALUES ('T','2026-12-24T00:00:00+05:30','LIVE','X','SL','amo',1,1,1,1,1,1,'Filled')")
    assert Journal(path).all()[0].auto_protect == 0     # never confirmed for automatic protection
    assert Journal(path).all()[0].held_before is None
    assert len(Journal(path).all()) == 1


async def test_gtt_needs_price_between_stop_and_target(desk, kite):
    trade = await filled(desk, kite)
    kite.price = 96.0
    with pytest.raises(TradeError, match="Exit in Kite"):
        await desk.protect(trade)


# -- positions

async def protected(desk, kite):
    return await desk.protect(await filled(desk, kite))


async def line(desk, symbol="SBIN"):
    return next(p for p in await desk.positions() if p.symbol == symbol)


async def test_positions_show_profit_next_to_our_levels(desk, kite):
    trade = await protected(desk, kite)
    kite.price = 104.0
    kite.positions = [{**p, "average_price": 102.0} for p in kite.positions]
    kite.holdings = [{"tradingsymbol": "TCS", "exchange": "BSE", "quantity": 3, "t1_quantity": 2, "average_price": 110.0}]
    kite.positions += [{"tradingsymbol": "TCS", "product": "CNC", "view": "net", "quantity": -1, "average_price": 130.0},
                       {"tradingsymbol": "NIFTYFUT", "exchange": "NFO", "product": "NRML", "view": "net", "quantity": 75,
                        "average_price": 100.0, "pnl": 300.0}]
    ours, other, future = await line(desk), await line(desk, "TCS"), await line(desk, "NIFTYFUT")
    assert (ours.quantity, ours.profit, ours.stop, ours.target) == (trade.filled, 2.0 * trade.filled, trade.stop, trade.target)
    assert ours.state == "protected" and not ours.alarm and not ours.warning
    assert (other.quantity, other.average, other.profit, other.stop) == (4, 110.0, -24.0, None)
    assert future.profit == 300.0


@pytest.mark.parametrize("price, status, words", [
    (96.0, "active", "STOP 97.00 REACHED (now 96.00), STILL HOLDING"), (500.0, "active", "TARGET"),
    (96.0, "triggered", "did not fill (RMS: no TPIN)"), (100.0, "triggered", "STILL HOLDING"),
    (100.0, "cancelled", "NO STOP"), (96.0, None, "the GTT is missing")])
async def test_holding_after_a_signal_raises_an_alarm(desk, kite, monkeypatch, price, status, words):
    await protected(desk, kite)
    kite.price = price
    if status:
        kite.gtts[0]["status"] = status
        if status == "triggered":
            kite.gtts[0]["orders"][0]["result"] = {"order_result": {"status": "failed", "rejection_reason": "RMS: no TPIN"}}
    else:
        kite.gtts.clear()
    if status in ("active", "triggered"):
        assert not (await line(desk)).alarm         # Kite gets a moment to sell
        monkeypatch.setattr(desk_module, "GRACE", 0)
    assert words in (await line(desk)).alarm


async def test_closing_price_beyond_a_level_is_not_a_failure(desk, kite, monkeypatch):
    await protected(desk, kite)
    kite.price = 96.0
    monkeypatch.setattr(desk_module, "GRACE", 0)
    later(monkeypatch, days=0, hour=20)
    found = await line(desk)
    assert not found.alarm and "market closed" in found.warning


async def test_completed_exit_closes_the_trade_with_its_price(desk, kite):
    trade = await protected(desk, kite)
    kite.gtts[0]["status"] = "triggered"
    kite.positions = [{**p, "quantity": 0} for p in kite.positions]
    kite.orders.append({"order_id": "9", "tradingsymbol": "SBIN", "transaction_type": "SELL", "status": "COMPLETE",
                        "filled_quantity": trade.filled, "average_price": 96.5})
    await desk.positions()
    trade = desk.journal.get(trade.id)
    assert trade.status == CLOSED and trade.exit_price == 96.5


async def test_missing_shares_prove_nothing_overnight_and_a_left_over_gtt_is_reported(desk, kite, monkeypatch):
    trade = await protected(desk, kite)
    kite.positions = []
    later(monkeypatch, hour=3)
    kite.gtts[0]["status"] = "triggered"
    assert not (await line(desk)).alarm and desk.journal.get(trade.id).status == PROTECTED
    later(monkeypatch, hour=11)
    kite.gtts[0]["status"] = "active"
    assert "still active" in (await line(desk)).warning and desk.journal.get(trade.id).status == PROTECTED


async def test_deleted_rows_return_if_the_order_turns_real(desk, kite):
    trade = await desk.submit(plan())
    assert desk.delete(trade, when_ended=True).hidden == 2
    kite.decide(trade.approval_id, "expired")
    trade = await desk.refresh(trade)
    assert trade.status == "Expired" and trade.hidden == 1

    trade = await desk.submit(plan())
    desk.delete(trade, when_ended=True)
    kite.decide(trade.approval_id, "approve")
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and trade.hidden == 0
    desk.delete(trade, when_ended=True)             # cancelling, but it fills first
    assert (await desk.refresh(trade)).hidden == 2
    kite.fill()
    trade = await desk.refresh(desk.journal.get(trade.id))
    assert trade.status == FILLED and trade.hidden == 0 and trade.auto_protect
    assert desk.delete(trade).status == CLOSED and desk.journal.get(trade.id).hidden == 1


# -- paper and time

def test_paper_trade_life(tmp_path, monkeypatch):
    monkeypatch.setenv("SCREENIPY_HOME", str(tmp_path))
    desk = Desk(Journal())
    trade = desk.paper(plan())
    assert desk.mark_paper(trade, 101).status == WORKING
    assert desk.mark_paper(trade, 104).status == WORKING        # gapped over the limit: not filled
    trade = desk.mark_paper(trade, 102.2)
    assert trade.status == FILLED and trade.average == 102.2
    with pytest.raises(TradeError):
        desk.paper(plan())
    trade = desk.mark_paper(trade, 95)
    assert trade.status == CLOSED and trade.exit_price == 95
    assert desk.journal.open_risk(PAPER) == 0 and desk.journal.orders_today(PAPER) == 1


def test_order_variety():
    def at(day, hour, minute):
        return dt.datetime(2026, 12, day, hour, minute, tzinfo=now_ist().tzinfo)
    assert order_variety(at(23, 10, 0)) == "regular" and order_variety(at(23, 15, 30)) == "amo"
    assert order_variety(at(23, 8, 0)) == "amo" and order_variety(at(26, 11, 0)) == "amo"


# -- terminal

@pytest.fixture
def terminal(kite, monkeypatch):
    from tui import app as module
    bars = helpers.bars_from(*helpers.base((0.20, 0.10, 0.05), (1e6, 7e5, 4e5)))
    weak = helpers.bars_from([200 - i * 0.3 for i in range(300)])
    info = pd.DataFrame({"Symbol": ["GOOD", "WEAK"], "Company": ["Good Ltd", "Weak [Ltd]"], "Industry": ["X", "Y"]})

    def load(universe, extra=(), *_, **__):
        return MarketData({"GOOD": bars.copy(), "WEAK": weak.copy()}, info, None, "", Quality(2, 2),
                          pd.Timestamp("2026-12-23"), False, {})
    monkeypatch.setattr(module, "load_market", load)
    monkeypatch.setattr(module, "tick_sizes", lambda: {"GOOD": 0.1, "WEAK": 0.05})
    monkeypatch.setattr(module, "latest_release", lambda: None)
    monkeypatch.setattr(module.kite_cli, "supported", lambda: False)        # k goes straight to the browser login
    opened = []

    def open_url(url):
        opened.append(url)
        if "/authorize" in url:
            browser(url)
    app = module.Terminal(kite_url=kite.url, open_url=open_url)
    app.client.mcp.timeout = 2
    app.opened = opened
    kite.price = 197.5
    return app


async def until(pilot, condition, seconds=8):
    for _ in range(int(seconds / 0.05)):
        await pilot.pause(0.05)
        if condition():
            return
    app = pilot.app
    raise AssertionError(f"timed out: {[n.message for n in app._notifications]} {app.screen_stack} {app.journal.all()}")


async def type_text(pilot, text):
    await pilot.press(*text)


async def test_terminal_screen_plan_and_paper(terminal):
    from textual.widgets import Input
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.current)
        assert terminal.current.symbol == "GOOD" and terminal.plan.ok
        before = terminal.plan.quantity
        terminal.query_one("#risk", Input).value = "₹500"
        await pilot.pause()
        assert 0 < terminal.plan.quantity < before and terminal.plan.risk <= 500
        terminal.query_one("#stop", Input).value = "nonsense"
        await pilot.pause()
        assert terminal.plan is None
        await pilot.press("p")
        assert not terminal.journal.all()
        terminal.query_one("#stop", Input).value = "190"
        await pilot.press("p", "p")
        await pilot.pause()
        assert [t.mode for t in terminal.journal.all()] == [PAPER]
        await pilot.press("b")
        await pilot.pause()
        assert not terminal.opened          # not connected: nothing happens
        for key in ("w", "v", "plus", "minus", "left_square_bracket", "right_square_bracket", "l", "t", "t", "j", "escape"):
            await pilot.press(key)


@pytest.mark.parametrize("size", [(80, 24), (110, 30), (250, 70)])
async def test_terminal_sizes(terminal, size):
    async with terminal.run_test(size=size) as pilot:
        await until(pilot, lambda: terminal.current)
        await pilot.press("question_mark")
        await pilot.press("escape", "s")
        await pilot.press("escape")


@pytest.mark.parametrize("size", [(80, 24), (170, 46)])
async def test_terminal_buy_table_matches_what_is_sent(terminal, kite, size):
    from textual.widgets import Input
    kite.remembered = True

    def lines():
        return ["".join(part.text for part in strip) for strip in terminal.screen._compositor.render_strips()]

    def row(name):
        return next(line for line in lines() if f" {name} " in line)

    async with terminal.run_test(size=size) as pilot:
        await until(pilot, lambda: terminal.current)
        await pilot.press("k")
        await until(pilot, lambda: terminal.client.connected and any(n == "portfolio" for n, _ in kite.requests))
        await pilot.press("b")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.pause()
        plan = terminal.make_plan(LIVE, price=kite.price, cash=kite.cash)
        assert f"BUY {plan.quantity} GOOD" in "".join(lines())
        assert f"{plan.limit:,.2f}" in row("ENTRY") and f"{plan.value:,.0f}" in row("ENTRY")
        assert f"-{plan.risk:,.0f}" in row("STOP") and f"+{plan.reward:,.0f}" in row("TARGET")
        shown = row("STOP"), row("TARGET")
        field = terminal.screen.query_one(Input)
        box = field.parent.region
        assert field.has_focus and box.bottom <= size[1] and field.region.bottom < box.bottom   # not cut off
        assert any(line.strip(" │▊▎").startswith("GOOD") for line in lines()[field.region.y:field.region.bottom])
        await type_text(pilot, "good")
        await pilot.press("enter")
        await until(pilot, lambda: kite.orders)
        kite.fill(average=plan.limit)
        await until(pilot, lambda: kite.gtts, 15)
        sent = kite.gtts[0]["args"]
        for line, leg in zip(shown, ("lower", "upper")):
            assert f"{sent[leg + '_trigger_value']:,.2f}" in line and f"{sent[leg + '_limit_price']:,.2f}" in line


async def test_terminal_live_order_needs_the_typed_symbol(terminal, kite):
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.current)
        await pilot.press("k")
        await until(pilot, lambda: terminal.client.connected and any(n == "portfolio" for n, _ in kite.requests))
        await pilot.press("b", "b")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.press("enter")
        await type_text(pilot, "goof")
        await pilot.press("enter")
        await pilot.pause(0.2)
        assert not [a for n, a in kite.requests if n == "orders"]
        await pilot.press("escape")
        await until(pilot, lambda: not terminal.busy)
        assert not terminal.journal.all()

        await pilot.press("b")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await type_text(pilot, "good")
        await pilot.press("enter")
        await until(pilot, lambda: terminal.journal.all() and terminal.journal.all()[0].status == AWAITING and not terminal.busy)
        trade = terminal.journal.all()[0]
        assert terminal.opened[-1] == trade.approval_url and not kite.orders
        assert len([a for n, a in kite.requests if n == "orders" and a["mode"] == "place"]) == 1

        kite.decide(trade.approval_id, "approve")
        kite.fill(average=199.5)
        await until(pilot, lambda: terminal.journal.get(trade.id).status == PROTECTED)
        order = kite.gtts[0]["args"]
        assert len(kite.gtts) == 1 and len(kite.orders) == 1
        assert (order["lower_trigger_value"], order["upper_trigger_value"]) == (trade.stop, trade.target)
        assert order["lower_quantity"] == order["upper_quantity"] == trade.quantity


async def test_terminal_live_fill_while_closed_is_protected_on_reopening(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    desk = Desk(terminal.journal, client)
    await desk.submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    kite.fill(average=200.5)
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.journal.all()[0].status == PROTECTED, 10)
    assert len(kite.gtts) == 1 and not terminal.opened


async def test_terminal_refused_gtt_is_asked_once_then_placed_after_login(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    kite.fill(average=200.5)
    kite.gtt_needs_login = kite.logins + 1

    def asked():
        return sum(name == "gtt" and args["mode"] == "place" for name, args in kite.requests)

    async with terminal.run_test(size=(170, 46)) as pilot:
        bar = terminal.query_one("#alert")
        await until(pilot, lambda: "KITE REFUSED" in str(bar.render()) and bar.has_class("-urgent"), 10)
        await pilot.pause(6)            # at least one more round of checks
        assert asked() == 1 and not kite.gtts
        await pilot.press("k")          # one press is enough
        await until(pilot, lambda: terminal.journal.all()[0].status == PROTECTED, 15)
        assert asked() == 2 and len(kite.gtts) == 1


async def test_terminal_live_price_already_below_stop_alerts_and_sends_nothing(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    kite.fill(average=200.5)
    kite.price = 185.0
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: "IS BELOW YOUR STOP" in terminal.journal.all()[0].note, 10)
        bar = terminal.query_one("#alert")
        await until(pilot, lambda: bar.display and bar.has_class("-urgent"))
        assert "NO CONFIRMED STOP. PRICE 185.00 IS BELOW YOUR STOP 190.00" in str(bar.render())
        await until(pilot, lambda: bar.has_class("-lit"))
        await until(pilot, lambda: not bar.has_class("-lit"))
        assert bar.region.height >= 1 and str(terminal.query_one("#tabs").get_tab("tab-journal").label) == "Journal (1 pending)"
        told = len(terminal._notifications)
        kite.price = 184.0
        await until(pilot, lambda: "184" in terminal.journal.all()[0].note, 10)
        assert len(terminal._notifications) <= told and not kite.gtts
        kite.price = 201.0              # back in range: the stop is still wanted
        await until(pilot, lambda: terminal.journal.all()[0].status == PROTECTED, 10)
        await until(pilot, lambda: not bar.display)
    assert len(kite.gtts) == 1


async def test_terminal_live_positions_tab_and_unsold_stop(terminal, kite, monkeypatch):
    monkeypatch.setattr(desk_module, "GRACE", 0)
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    desk = Desk(terminal.journal, client)
    trade = await desk.submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    kite.fill(average=200.0)
    await desk.protect(await desk.refresh(trade))
    await client.close()
    kite.price = 189.0
    async with terminal.run_test(size=(170, 46)) as pilot:
        bar = terminal.query_one("#alert")
        await until(pilot, lambda: bar.has_class("-urgent"), 10)
        assert "GOOD: STOP 190.00 REACHED (now 189.00), STILL HOLDING" in str(bar.render())
        await pilot.press("h")
        await pilot.pause()
        table = terminal.query_one("#positions")
        assert table.has_focus and table.row_count == 1 and table.get_row_at(0)[8].plain == "NOT SOLD"
        assert "Total P&L ₹-" in str(terminal.query_one("#total").render())
    assert len(kite.orders) == 1        # it alerts; it never sells by itself


async def test_quitting_during_a_kite_check_is_clean(terminal):
    async with terminal.run_test(size=(120, 40)) as pilot:
        await until(pilot, lambda: terminal.current)
    for draw in (terminal.show_status, terminal.show_journal, terminal.show_positions, terminal.show_alert, terminal.flash):
        draw()


async def test_terminal_live_delete_rows(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    trade = await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    paper = terminal.desk.paper(build_plan("WEAK", 100, 102, 97, RiskSettings()))
    table = terminal.query_one
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.client.connected and terminal.journal.get(trade.id).order_id)
        await pilot.press("j")
        assert terminal.selected_trade().id == trade.id     # what is pending comes first
        await pilot.press("d")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.press("escape")
        await until(pilot, lambda: not terminal.busy)
        assert terminal.journal.get(trade.id).hidden == 0

        await pilot.press("d")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.press("home", "enter")
        await until(pilot, lambda: not terminal.busy)
        assert terminal.opened[-1].endswith("/order-approvals/c") and terminal.journal.get(trade.id).hidden == 2
        kite.fill(status="CANCELLED", filled=0)
        await until(pilot, lambda: terminal.journal.get(trade.id).hidden == 1, 10)
        await until(pilot, lambda: table("#journal").row_count == 1)

        await pilot.press("d")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.press("home", "enter")
        await until(pilot, lambda: terminal.journal.get(paper.id).hidden == 1 and not terminal.busy)
        assert table("#journal").row_count == 0 and terminal.journal.get(paper.id).open_risk == 0
        await pilot.press("d")


async def test_terminal_live_fill_from_an_earlier_day_is_protected(terminal, kite, monkeypatch):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    kite.fill(average=200.5)
    kite.next_day()
    later(monkeypatch)
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.journal.all()[0].status == PROTECTED, 10)
    assert len(kite.gtts) == 1 and not terminal.opened


async def test_terminal_live_login_that_ends_quietly_is_shown_and_k_starts_a_new_one(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    async with terminal.run_test(size=(80, 24)) as pilot:
        await until(pilot, lambda: terminal.client.connected and terminal.current)
        kite.login_ended = True
        await until(pilot, lambda: "NOT WATCHED" in str(terminal.query_one("#alert").render()), 12)
        kite.login_ended = False
        logins = kite.logins
        await pilot.press("k")
        await until(pilot, lambda: kite.logins == logins + 1 and terminal.client.connected and not terminal.trouble)
        await until(pilot, lambda: not terminal.query_one("#alert").display, 10)


async def test_terminal_live_expired_login_warns_that_nothing_is_watched(terminal, kite):
    kite.remembered = True
    client = KiteClient(browser, kite.url)
    await client.connect()
    await Desk(terminal.journal, client).submit(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
    await client.close()
    kite.tokens.clear()
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: any(n.title == "Kite is disconnected" for n in terminal._notifications), 10)
        assert terminal.unfinished() and not terminal.client.connected
    assert not terminal.opened


async def test_terminal_live_key_repeat_does_not_disturb_a_submission(terminal, kite):
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.current)
        await pilot.press("k")
        await until(pilot, lambda: terminal.client.connected and any(n == "portfolio" for n, _ in kite.requests))
        kite.delay = 1
        await pilot.press("b")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await type_text(pilot, "good")
        await pilot.press("enter")
        await until(pilot, lambda: any(n == "orders" for n, _ in kite.requests))
        await pilot.press("b", "g", "x", "b")
        await until(pilot, lambda: not terminal.busy)
        assert [t.status for t in terminal.journal.all()] == [AWAITING] and len(kite.approvals) == 1


@pytest.mark.parametrize("size", [(80, 24), (170, 46)])
async def test_price_loading_shows_a_progress_bar(terminal, monkeypatch, size):
    import threading
    from textual.widgets import ProgressBar
    from tui import app as module
    load, go = module.load_market, {"stage": threading.Event(), "prices": threading.Event()}

    def slow(universe, extra, refresh, progress, cancelled):
        progress("NSE constituents", 0, 1)
        go["stage"].wait(5)
        progress("Yahoo prices", 200, 500)
        go["prices"].wait(5)
        return load(universe)
    monkeypatch.setattr(module, "load_market", slow)
    try:
        async with terminal.run_test(size=size) as pilot:
            bar, row = terminal.query_one(ProgressBar), terminal.query_one("#loading")
            await until(pilot, lambda: terminal.activity == "Loading")
            assert row.display and bar.percentage is None
            go["stage"].set()
            await until(pilot, lambda: bar.percentage == 0.4)
            await pilot.pause()
            assert str(terminal.query_one("#count").render()) == "200/500"
            assert terminal.query_one("#count").region.right <= size[0] and bar.region.width > 20
            go["prices"].set()
            await until(pilot, lambda: terminal.current)
            assert not row.display
    finally:
        for event in go.values():
            event.set()


async def test_scan_failure_is_visible(terminal, monkeypatch):
    from tui import app as module

    def fail(*_, **__):
        raise desk_module.TradeError("no network")
    monkeypatch.setattr(module, "load_market", fail)
    async with terminal.run_test(size=(120, 40)) as pilot:
        await until(pilot, lambda: "Scan failed: no network" in terminal.activity)
        assert not terminal.query_one("#loading").display


@pytest.mark.parametrize("tag, expected", [("99.0", "99.0"), ("v99.0.1", "v99.0.1"), ("3.0.2", None), ("nightly", None)])
def test_only_a_newer_release_is_announced(monkeypatch, tag, expected):
    from tui import app as module
    monkeypatch.setattr(module.requests, "get", lambda *_, **__: httpx.Response(200, json={"tag_name": tag}))
    assert module.latest_release() == expected


@pytest.mark.parametrize("width", [90, 140, 200])
async def test_terminal_chart_shows_the_bought_trade_and_tables_fit(terminal, width):
    async with terminal.run_test(size=(width, 44)) as pilot:
        await until(pilot, lambda: terminal.current)
        chart = terminal.query_one("#chart")
        assert chart.data.levels[1].price == terminal.plan.stop
        trade = terminal.desk.paper(build_plan("GOOD", 197.5, 200, 190, RiskSettings()))
        terminal.journal.update(trade.id, status=FILLED, filled=trade.quantity, average=201.0)
        terminal.action_journal()
        terminal.show_journal()
        await pilot.pause()
        assert [level.price for level in chart.data.levels] == [trade.target, 190, 201.0]
        assert terminal.query_one("#journal").virtual_size.width <= terminal.query_one("#journal").region.width
        assert chart.region.width >= 40
        assert "of Nifty 500 above 50d" in str(terminal.query_one("#status").render())


def test_only_one_terminal_at_a_time(tmp_path, monkeypatch):
    pytest.importorskip("fcntl")
    from tui.app import only_copy
    monkeypatch.setenv("SCREENIPY_HOME", str(tmp_path))
    first = only_copy()
    with pytest.raises(SystemExit, match="already open"):
        only_copy()
    first.close()
    only_copy().close()


async def test_terminal_live_price_moves_the_last_candle(terminal, kite, monkeypatch):
    from tui import app as module
    monkeypatch.setattr(module, "now_ist", noon)
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.current)
        chart = terminal.query_one("#chart")
        assert "LIVE" not in chart.render().plain           # not connected
        await pilot.press("k")
        kite.price = 198.7
        await until(pilot, lambda: "● LIVE" in chart.render().plain and "C 198.70" in chart.render().plain)
        assert terminal.current.price == 197.5              # the setup and plan stay on the scanned day
        kite.price = 199.1
        await until(pilot, lambda: "C 199.10" in chart.render().plain)
        kite.traded = "2026-12-22"                          # a holiday: Kite repeats the last session
        await until(pilot, lambda: "LIVE" not in chart.render().plain)
        kite.traded = "2026-12-23"
        await until(pilot, lambda: "LIVE" in chart.render().plain)
        monkeypatch.setattr(module, "now_ist", lambda: noon().replace(hour=16))
        await until(pilot, lambda: "LIVE" not in chart.render().plain)
        await pilot.press("i", "left")
        assert chart.has_focus and chart.cursor
        await pilot.press("escape")
        await pilot.pause()
        assert chart.cursor is None and terminal.query_one("#results").has_focus
