"""Local trade journal. It is written before an order is sent, so a crash cannot hide one."""
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Optional

from momentum.data import now_ist
from momentum.paths import home
from momentum.risk import Plan

AWAITING = "Awaiting approval"
CHECK = "CHECK KITE"            # the outcome is unknown; never resubmit from this state
WORKING = "Working"
FILLED = "Filled"
PROTECTED = "Protected"
CLOSED = "Closed"
DEAD = ("Rejected", "Cancelled", "Declined", "Expired", "Not sent")
OPEN_STATES = (AWAITING, CHECK, WORKING, FILLED, PROTECTED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY, tag TEXT UNIQUE NOT NULL, created TEXT NOT NULL, mode TEXT NOT NULL,
    symbol TEXT NOT NULL, order_type TEXT NOT NULL, variety TEXT NOT NULL, quantity INTEGER NOT NULL,
    entry REAL NOT NULL, limit_price REAL NOT NULL, stop REAL NOT NULL, target REAL NOT NULL, tick REAL NOT NULL,
    status TEXT NOT NULL, approval_id TEXT, approval_url TEXT, order_id TEXT, gtt_id TEXT,
    filled INTEGER NOT NULL DEFAULT 0, average REAL, exit_price REAL, note TEXT NOT NULL DEFAULT '',
    auto_protect INTEGER NOT NULL DEFAULT 0,
    held_before INTEGER,
    hidden INTEGER NOT NULL DEFAULT 0
)"""


@dataclass
class Trade:
    id: int
    tag: str
    created: str
    mode: str
    symbol: str
    order_type: str
    variety: str
    quantity: int
    entry: float
    limit_price: float
    stop: float
    target: float
    tick: float
    status: str
    approval_id: Optional[str]
    approval_url: Optional[str]
    order_id: Optional[str]
    gtt_id: Optional[str]
    filled: int
    average: Optional[float]
    exit_price: Optional[float]
    note: str
    auto_protect: int           # 1 while the confirmed stop + target GTT is still to be sent
    held_before: Optional[int]  # shares of this symbol in the account before the order; None if never seen
    hidden: int                 # deleted from view: 0 no, 1 yes, 2 as soon as the order ends unfilled

    @property
    def open_risk(self) -> float:
        if self.status not in OPEN_STATES:
            return 0.0
        price = self.average or self.limit_price
        # Until an order is finished, all of it may still fill.
        units = self.filled if self.status in (FILLED, PROTECTED) else self.quantity
        return max(0.0, price - self.stop) * units


class Journal:
    def __init__(self, path=None):
        self.path = str(path or home() / "journal.db")
        with self._connect() as db:
            db.execute(SCHEMA)
            present = {row["name"] for row in db.execute("PRAGMA table_info(trades)")}
            for name, kind in (("auto_protect", "INTEGER NOT NULL DEFAULT 0"), ("held_before", "INTEGER"),
                               ("hidden", "INTEGER NOT NULL DEFAULT 0")):
                if name not in present:
                    db.execute(f"ALTER TABLE trades ADD COLUMN {name} {kind}")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return _Committing(db)

    def add(self, plan: Plan, mode: str, variety: str, status: str, note: str = "",
            auto_protect: bool = False, held_before: Optional[int] = None) -> Trade:
        tag = "SPY" + secrets.token_hex(6)
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO trades (tag, created, mode, symbol, order_type, variety, quantity, entry, limit_price, stop,"
                " target, tick, status, note, auto_protect, held_before) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tag, now_ist().isoformat(timespec="seconds"), mode, plan.symbol, plan.order_type, variety,
                 plan.quantity, plan.entry, plan.limit, plan.stop, plan.target, plan.tick, status, note,
                 int(auto_protect), held_before))
            key = cursor.lastrowid
        return self.get(key)

    def update(self, trade_id: int, **values) -> Trade:
        allowed = {"status", "approval_id", "approval_url", "order_id", "gtt_id", "filled", "average", "exit_price", "note",
                   "auto_protect", "held_before", "hidden"}
        if not values or not set(values) <= allowed:
            raise ValueError(f"cannot update {set(values) - allowed}")
        if "status" in values and "hidden" not in values:
            before, status = self.get(trade_id), values["status"]
            if status in (*DEAD, CLOSED) and before.hidden == 2:
                values["hidden"] = 1
            elif status in (WORKING, FILLED, PROTECTED) and status != before.status:
                values["hidden"] = 0        # real money is involved after all, so it must be seen
        with self._connect() as db:
            db.execute(f"UPDATE trades SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), trade_id))
        return self.get(trade_id)

    def get(self, trade_id: int) -> Trade:
        with self._connect() as db:
            row = db.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()
        return Trade(**dict(row))

    def all(self, mode: Optional[str] = None) -> list[Trade]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM trades ORDER BY id DESC").fetchall()
        return [Trade(**dict(r)) for r in rows if mode is None or r["mode"] == mode]

    def open_risk(self, mode: str) -> float:
        return sum(t.open_risk for t in self.all(mode))

    def orders_today(self, mode: str) -> int:
        today = now_ist().date().isoformat()
        return sum(t.created.startswith(today) and t.status != "Not sent" for t in self.all(mode))

    def open_trade(self, symbol: str, mode: str) -> Optional[Trade]:
        return next((t for t in self.all(mode) if t.symbol == symbol and t.status in OPEN_STATES), None)


class _Committing:
    """sqlite3's own context manager commits but leaves the connection open."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, kind, *_):
        with closing(self.db):
            self.db.rollback() if kind else self.db.commit()
