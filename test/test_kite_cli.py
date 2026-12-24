"""Zerodha's real Kite CLI program against a local fake of Kite's REST API. No account and nothing real."""
import datetime as dt
import hashlib
import json
import shutil
import subprocess

import pytest
from test_momentum_trading import (age, browser, desk_module, kite, plan, server, terminal,  # noqa: F401 - fixtures
                                   type_text, until)

from momentum import kite_cli
from momentum.desk import LIVE, NOT_SENT, Desk, Refused, TradeError
from momentum.journal import CHECK, FILLED, PROTECTED, WORKING, Journal
from momentum.kite import KiteClient, KiteError, KiteUnavailable
from momentum.kite_cli import CliClient, Connection


@pytest.fixture(scope="session")
def program(tmp_path_factory):
    """The published program, downloaded once and checked the same way as for a user."""
    if not kite_cli.supported():
        pytest.skip("no Kite CLI for this computer")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SCREENIPY_HOME", str(tmp_path_factory.mktemp("program")))
        return kite_cli.install()


@pytest.fixture
def cli(kite, program, tmp_path, monkeypatch):      # noqa: F811
    for name in ("KITE_ACCESS_TOKEN", "KITE_API_KEY", "KITE_USER_ID"):
        monkeypatch.delenv(name, raising=False)
    config = tmp_path / "kite.json"
    monkeypatch.setenv("KITE_CONFIG", str(config))
    monkeypatch.setenv("KITE_API_ROOT", kite.base)
    kite_cli.binary().parent.mkdir()
    shutil.copy(program, kite_cli.binary())
    monkeypatch.setattr(kite_cli, "QUOTE_GAP", 0)
    logins = []

    def sign_in(command):
        """The person typing their password into Kite's program."""
        assert command == [str(kite_cli.binary()), "auth", "login"]
        logins.append(command)
        kite.rest_token = f"cli-{len(logins)}"
        config.write_text(json.dumps({"user_id": "AB1234", "access_token": kite.rest_token}))
        return True
    client = CliClient(sign_in)
    client.logins = logins
    return client


@pytest.fixture
async def desk(cli):
    await cli.connect()
    return Desk(Journal(), cli)


def sent(kite, path):       # noqa: F811
    return [form for name, form in kite.requests if name == path]


async def test_order_fill_and_protection(desk, kite):       # noqa: F811
    trade = await desk.submit(plan())
    assert trade.status == WORKING and trade.order_id == kite.orders[0]["order_id"]
    assert sent(kite, "POST /orders/regular") == [{
        "exchange": "NSE", "tradingsymbol": "SBIN", "transaction_type": "BUY", "order_type": "SL", "product": "CNC",
        "quantity": str(trade.quantity), "price": f"{trade.limit_price:g}", "trigger_price": "102", "validity": "DAY",
        "tag": trade.tag}]
    kite.fill(average=102.3)
    trade = await desk.refresh(trade)
    assert trade.status == FILLED and trade.filled == trade.quantity and trade.average == 102.3
    trade = await desk.protect(trade)
    assert trade.status == PROTECTED and trade.gtt_id == "77" and len(kite.gtts) == 1
    gtt = kite.gtts[0]
    assert gtt["type"] == "two-leg" and gtt["condition"]["trigger_values"] == [trade.stop, trade.target]
    assert [(leg["transaction_type"], leg["order_type"], leg["product"], leg["quantity"]) for leg in gtt["orders"]] == \
        [("SELL", "LIMIT", "CNC", trade.quantity)] * 2
    assert gtt["orders"][0]["price"] < trade.stop and gtt["orders"][1]["price"] == trade.target
    (line,) = await desk.positions()
    assert (line.symbol, line.quantity, line.stop, line.target, line.alarm) == ("SBIN", trade.filled, trade.stop, trade.target, "")


async def test_after_market_order(desk, kite, monkeypatch):     # noqa: F811
    monkeypatch.setattr(desk_module, "order_variety", lambda now=None: "amo")
    trade = await desk.submit(plan())
    assert trade.variety == "amo" and len(sent(kite, "POST /orders/amo")) == 1


async def test_cancel(desk, kite):      # noqa: F811
    trade = await desk.submit(plan())
    assert await desk.cancel(trade) is None
    assert (await desk.refresh(trade)).status == "Cancelled"


async def test_kites_reason_is_shown(desk, kite):       # noqa: F811
    kite.refuse = "Insufficient funds. Required margin is 95417.84"
    trade = await desk.submit(plan())
    assert "Insufficient funds" in trade.note and not kite.orders
    assert (await desk.refresh(age(desk, trade))).status == NOT_SENT


async def test_refused_stop_gives_the_reason_and_waits_before_asking_again(desk, kite, monkeypatch):    # noqa: F811
    trade = await desk.submit(plan())
    kite.fill()
    trade = await desk.refresh(trade)
    kite.refuse = "Trigger already met."
    with pytest.raises(Refused, match="Trigger already met"):
        await desk.protect(trade)
    trade = desk.journal.get(trade.id)
    assert trade.auto_protect and "Trigger already met" in trade.note and desk.refused(trade)
    monkeypatch.setattr(desk_module, "RETRY", 0)
    assert not desk.refused(trade)
    kite.refuse = None
    assert (await desk.protect(trade)).status == PROTECTED


async def test_unanswered_order_is_looked_up_and_never_repeated(desk, kite, monkeypatch):       # noqa: F811
    monkeypatch.setattr(kite_cli, "WRITE_TIMEOUT", 1)
    kite.rest_hang = 3
    trade = await desk.submit(plan())
    assert trade.status == CHECK and "Do not resend" in trade.note
    trade = await desk.refresh(trade)
    assert trade.status == WORKING and len(kite.orders) == 1


async def test_unanswered_stop_is_looked_up_and_never_repeated(desk, kite, monkeypatch):        # noqa: F811
    trade = await desk.submit(plan())
    kite.fill()
    trade = await desk.refresh(trade)
    monkeypatch.setattr(kite_cli, "WRITE_TIMEOUT", 1)
    kite.rest_hang = 3
    with pytest.raises(TradeError, match="may or may not"):
        await desk.protect(trade)
    assert not desk.journal.get(trade.id).auto_protect
    assert (await desk.protect(trade)).status == PROTECTED and len(kite.gtts) == 1


async def test_ended_login_is_noticed_and_a_new_one_is_needed(cli, kite):       # noqa: F811
    await cli.connect()
    before = cli.login_id()
    kite.rest_token = "someone else"
    with pytest.raises(KiteUnavailable, match="login has ended"):
        await cli.pages("orders", mode="list")
    assert not cli.connected
    with pytest.raises(KiteUnavailable):
        await cli.connect(interactive=False)
    assert len(cli.logins) == 1             # nothing asked for a password by itself
    await cli.connect()
    assert cli.connected and len(cli.logins) == 2 and cli.login_id() != before


async def test_a_login_made_elsewhere_is_reused(cli, kite):     # noqa: F811
    cli.sign_in([str(kite_cli.binary()), "auth", "login"])
    await cli.connect()
    assert cli.connected and len(cli.logins) == 1


async def test_no_network_leaves_the_outcome_open(desk, kite, monkeypatch):     # noqa: F811
    monkeypatch.setenv("KITE_API_ROOT", "http://127.0.0.1:9")
    with pytest.raises(KiteUnavailable):
        await desk.client.pages("gtt", mode="list")
    assert desk.client.connected            # a dropped connection is not an ended login
    await desk.client.close()
    with pytest.raises(KiteUnavailable):
        await desk.client.connect()
    assert len(desk.client.logins) == 1     # and no reason to ask for the password


async def test_quotes_are_spaced_out(desk, kite, monkeypatch):      # noqa: F811
    monkeypatch.setattr(kite_cli, "QUOTE_GAP", 1.1)
    await desk.quote("SBIN")
    await desk.quote("SBIN")
    assert kite.rest_quotes[-1] - kite.rest_quotes[-2] >= 1


async def test_fallback_is_chosen_only_when_connecting(cli, kite):      # noqa: F811
    link = Connection(KiteClient(browser, kite.url), cli)
    with pytest.raises(KiteUnavailable):
        await link.connect(interactive=False)
    await link.connect(use=link.mcp)
    assert link.label == "MCP" and link.asks_approval
    await link.close()
    await link.connect(interactive=False)           # no CLI login, so the browser one is used
    assert link.label == "MCP"
    await link.close()
    await link.connect(use=cli)
    assert link.label == "CLI" and not link.asks_approval
    kite.refuse = "No"
    asked = len(kite.requests)
    with pytest.raises(KiteError):
        await link.call("orders", mode="place", variety="regular", exchange="NSE", tradingsymbol="SBIN", quantity=1,
                        transaction_type="BUY", product="CNC", order_type="LIMIT", price=100.0, validity="DAY", tag="T1")
    assert len(kite.requests) == asked + 1 and not kite.orders      # refused once, not tried on the other
    await link.close()


async def test_old_browser_login_does_not_stand_in_for_the_cli(cli, kite, monkeypatch):     # noqa: F811
    link = Connection(KiteClient(browser, kite.url), cli)
    await link.connect(use=link.mcp)
    await link.close()
    await link.connect(use=cli)
    await link.close()
    kite.rest_token = None
    monkeypatch.setattr(link.mcp, "fresh_login", lambda: False)
    with pytest.raises(KiteUnavailable, match="login has ended"):
        await link.connect(interactive=False)


def test_fresh_login_is_one_from_after_six(kite, monkeypatch):      # noqa: F811
    import os

    from momentum import kite as module
    client = KiteClient(browser, kite.url)
    client.store._write(tokens={"access_token": "x", "token_type": "Bearer"})
    now = dt.datetime(2026, 12, 24, 9, 30, tzinfo=module.now_ist().tzinfo)
    monkeypatch.setattr(module, "now_ist", lambda: now)
    for stamp, fresh in ((now.replace(hour=0), False), (now.replace(hour=7), True)):
        os.utime(client.store.path, (stamp.timestamp(),) * 2)
        assert client.fresh_login() is fresh


def test_a_changed_download_is_discarded(kite, monkeypatch):        # noqa: F811
    class Reply:
        content = b"not the program"

        def raise_for_status(self):
            pass
    monkeypatch.setattr(kite_cli, "supported", lambda: True)
    monkeypatch.setattr(kite_cli.platform, "system", lambda: "Linux")
    monkeypatch.setattr(kite_cli.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(kite_cli.requests, "get", lambda *_, **__: Reply())
    with pytest.raises(KiteError, match="checksum"):
        kite_cli.install()
    assert not kite_cli.installed()
    assert hashlib.sha256(Reply.content).hexdigest() not in str(kite_cli.ARCHIVES)


async def test_terminal_with_the_cli_from_login_to_protection(terminal, cli, kite, monkeypatch):    # noqa: F811
    from tui import app as module
    monkeypatch.setattr(module.kite_cli, "supported", lambda: True)
    terminal.client.cli.sign_in = cli.sign_in
    async with terminal.run_test(size=(170, 46)) as pilot:
        await until(pilot, lambda: terminal.current)
        await pilot.press("k")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.press("enter")          # the first choice is Kite CLI
        await until(pilot, lambda: terminal.client.connected)
        await pilot.press("b")
        await until(pilot, lambda: len(terminal.screen_stack) == 2)
        await pilot.pause()
        shown = "".join(part.text for strip in terminal.screen._compositor.render_strips() for part in strip)
        assert "KITE ON (CLI)" in shown and "Kite does NOT ask again: confirming here places the buy" in shown
        assert not kite.orders
        await type_text(pilot, "good")
        await pilot.press("enter")
        await until(pilot, lambda: kite.orders)
        kite.fill(average=200.5)
        await until(pilot, lambda: terminal.journal.all(LIVE)[0].status == PROTECTED, 15)
        assert len(kite.gtts) == 1 and len(kite.orders) == 1 and not terminal.opened


def test_program_is_the_pinned_version(program):
    assert subprocess.run([str(program), "--version"], capture_output=True, text=True).stdout.split() == ["kite", kite_cli.VERSION]
