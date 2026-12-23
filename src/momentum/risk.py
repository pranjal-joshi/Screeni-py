"""Position sizing and pre-trade limits. Long-only, delivery (CNC) equity."""
import json
import math
import re
from dataclasses import asdict, dataclass, field, fields
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Optional

from momentum.paths import home

LIMIT_BUFFER = 0.005    # a stop-limit buy may fill up to 0.5% above its trigger
GTT_BUFFER = 0.02       # protective sell limit sits 2% under its trigger


@dataclass
class RiskSettings:
    capital: float = 100_000.0
    risk: str = "1%"                # per trade: "1%" of capital or a rupee amount such as "1500"
    max_position_pct: float = 20.0
    max_open_risk_pct: float = 6.0
    max_stop_pct: float = 10.0
    max_orders_per_day: int = 5
    target_r: float = 2.0

    def validate(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name != "risk" and not (math.isfinite(value) and value > 0):
                raise ValueError(f"{item.name.replace('_', ' ')} must be a positive number")
        if self.max_position_pct > 100:
            raise ValueError("max position cannot exceed 100% of capital")
        if self.risk_amount > 0.05 * self.capital:
            raise ValueError("risk per trade is capped at 5% of capital")

    @property
    def risk_amount(self) -> float:
        return parse_amount(self.risk, self.capital)

    def save(self) -> None:
        self.validate()
        (home() / "risk.json").write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls) -> "RiskSettings":
        path = home() / "risk.json"
        if not path.exists():
            return cls()
        stored = json.loads(path.read_text())
        settings = cls(**{f.name: stored[f.name] for f in fields(cls) if f.name in stored})
        settings.validate()
        return settings


def parse_amount(text: str, capital: float) -> float:
    """'1%' of capital, or a rupee amount: '1500', '₹1,500', 'Rs 1500'."""
    cleaned = re.sub(r"^(₹|rs\.?)\s*", "", str(text).strip().lower()).replace(",", "")
    try:
        value = float(cleaned[:-1]) / 100 * capital if cleaned.endswith("%") else float(cleaned)
    except ValueError:
        raise ValueError(f"'{text}' is not an amount. Use 1% or 1500") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError("risk per trade must be more than zero")
    return value


def round_tick(price: float, tick: float, up: bool) -> float:
    step = Decimal(str(tick))
    units = (Decimal(str(round(price, 6))) / step).to_integral_value(ROUND_CEILING if up else ROUND_FLOOR)
    return float(units * step)


def round_trip_costs(buy_value: float, sell_value: float) -> float:
    """Estimated Zerodha delivery charges: STT, exchange, SEBI, GST, stamp duty and DP fee."""
    turnover = buy_value + sell_value
    exchange, sebi = turnover * 0.0000307, turnover * 0.000001
    return turnover * 0.001 + exchange + sebi + 0.18 * (exchange + sebi) + buy_value * 0.00015 + 15.34


@dataclass
class Plan:
    symbol: str
    order_type: str             # "SL" (stop-limit above the market) or "LIMIT"
    entry: float
    limit: float                # worst price the entry order can fill at; sizing uses this
    stop: float
    target: float
    quantity: int
    tick: float
    limited_by: str
    costs: float = 0.0
    blocks: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def value(self) -> float:
        return self.quantity * self.limit

    @property
    def risk(self) -> float:
        return self.quantity * (self.limit - self.stop) + self.costs

    @property
    def reward(self) -> float:
        return self.quantity * (self.target - self.limit) - self.costs

    @property
    def ok(self) -> bool:
        return not self.blocks


def build_plan(symbol: str, price: float, entry: float, stop: float, settings: RiskSettings, *, tick: float = 0.05,
               open_risk: float = 0.0, orders_today: int = 0, turnover: Optional[float] = None,
               cash: Optional[float] = None, target: Optional[float] = None,
               quantity: Optional[int] = None) -> Plan:
    """Size one trade. A manual quantity may reduce the computed size but never exceed it."""
    settings.validate()
    for name, value in (("price", price), ("entry", entry), ("stop", stop), ("tick", tick)):
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"{name} must be a positive number")
    entry = round_tick(entry, tick, up=True)
    stop = round_tick(stop, tick, up=False)
    order_type = "SL" if entry > price else "LIMIT"
    limit = round_tick(entry * (1 + LIMIT_BUFFER), tick, up=True) if order_type == "SL" else entry
    per_share = limit - stop
    if target is None:
        target = limit + settings.target_r * per_share
    target = round_tick(target, tick, up=False)
    plan = Plan(symbol, order_type, entry, limit, stop, target, 0, tick, "")
    if per_share <= 0:
        plan.blocks.append("Stop must be below the entry")
        return plan

    def costs(quantity: int) -> float:
        return round_trip_costs(quantity * limit, quantity * stop) if quantity else 0.0

    caps = {
        "risk per trade": settings.risk_amount / per_share,
        "max position size": settings.capital * settings.max_position_pct / 100 / limit,
        "total open risk": max(0.0, settings.capital * settings.max_open_risk_pct / 100 - open_risk) / per_share,
    }
    if cash is not None:
        caps["available cash"] = max(0.0, cash) / (limit * 1.002)
    if turnover:
        caps["liquidity (1% of daily turnover)"] = 0.01 * turnover / limit
    plan.limited_by = min(caps, key=caps.get)
    size = math.floor(caps[plan.limited_by] + 1e-9)
    # Charges count towards the loss, so shrink until the all-in risk fits both risk budgets.
    budget = min(settings.risk_amount, settings.capital * settings.max_open_risk_pct / 100 - open_risk)
    if size and size * per_share + costs(size) > budget:
        plan.limited_by = "risk per trade" if budget == settings.risk_amount else "total open risk"
        size = max(0, min(size, math.floor((budget - 15.34) / (per_share + (costs(1000) - 15.34) / 1000))))
    if quantity is not None:
        if quantity > size:
            plan.blocks.append(f"Quantity {quantity} exceeds the {size} allowed by {plan.limited_by}")
        elif quantity < size:
            plan.limited_by = "your quantity"
            size = quantity
    plan.quantity = max(0, size)
    plan.costs = costs(plan.quantity)

    stop_pct = per_share / limit * 100
    if plan.quantity < 1:
        plan.blocks.append(f"Size is zero, limited by {plan.limited_by}")
    if stop_pct > settings.max_stop_pct:
        plan.blocks.append(f"Stop is {stop_pct:.1f}% away; your maximum is {settings.max_stop_pct:g}%")
    if stop >= price:
        plan.blocks.append("Price is already at or below the stop")
    if target <= limit:
        plan.blocks.append("Target must be above the entry")
    if orders_today >= settings.max_orders_per_day:
        plan.blocks.append(f"Daily limit of {settings.max_orders_per_day} orders reached")
    if order_type == "LIMIT" and entry > price * 1.02:
        plan.blocks.append("Limit is more than 2% above the price")
    if plan.quantity and plan.reward < plan.risk:
        plan.warnings.append("Reward is smaller than risk after charges")
    if stop_pct < 1.5:
        plan.warnings.append("Stop is within normal daily noise")
    return plan
