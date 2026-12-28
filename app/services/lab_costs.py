"""量化实验室沪深股票和场内 ETF 交易费模型。金额单位为元，费率单位为万分之一。"""
from dataclasses import asdict, dataclass, fields
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
BPS = Decimal("0.0001")
LOT = 100  # 当前实验室股票池为沪深普通股票和场内 ETF。
COST_MODEL = "cn_cash_v1"


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class LabCosts:
    initial_cash: float = 100_000
    commission_bps: float = 5
    min_commission: float = 5
    slippage_bps: float = 10
    transfer_included: str = "none"

    def __post_init__(self):
        for name, number, lo, hi, digits in (
            ("模拟本金", self.initial_cash, 1, 1_000_000_000, 2),
            ("全佣率", self.commission_bps, 0, 30, 4),
            ("单笔最低佣金", self.min_commission, 0, 10_000, 2),
            ("单边滑点", self.slippage_bps, 0, 100, 4),
        ):
            if (type(number) not in (int, float) or not lo <= number <= hi
                    or Decimal(str(number)).as_tuple().exponent < -digits):
                raise ValueError(f"{name}应在 {lo} 至 {hi} 之间，最多 {digits} 位小数")
        if self.transfer_included not in ("none", "sh", "sz", "both"):
            raise ValueError("请选择佣金已含过户费的市场")

    @classmethod
    def from_request(cls, data):
        if not isinstance(data, dict) or set(data) - {f.name for f in fields(cls)}:
            raise ValueError("请检查交易费用设置")
        return cls(**data)


@dataclass(frozen=True)
class Fill:
    quantity: int
    amount: Decimal
    commission: Decimal
    stamp_tax: Decimal
    transfer_fee: Decimal
    slippage: Decimal

    @property
    def fees(self):
        return self.commission + self.stamp_tax + self.transfer_fee

    def record(self):
        return {
            "quantity": self.quantity,
            "price": float(self.amount / self.quantity),
            "amount": float(self.amount),
            "commission": float(self.commission),
            "stamp_tax": float(self.stamp_tax),
            "transfer_fee": float(self.transfer_fee),
            "slippage": float(self.slippage),
            "fees": float(self.fees),
        }


class CashMarket:
    """每只标的独立计费。佣金已含规费，过户费按配置判断是否另收。"""

    def __init__(self, code: str, settings: LabCosts):
        self.instrument = "etf" if code.startswith(("5", "15", "16")) else "stock"
        market = "sh" if code.startswith(("5", "6", "9")) else "sz"
        self.charge_transfer = self.instrument == "stock" and settings.transfer_included not in (market, "both")
        self.initial_cash = Decimal(str(settings.initial_cash))
        self.minimum = Decimal(str(settings.min_commission))
        self.rate = Decimal(str(settings.commission_bps)) * BPS
        self.slip = Decimal(str(settings.slippage_bps)) * BPS

    def fill(self, day: date, price: Decimal, quantity: int, *, sell: bool) -> Fill:
        # 滑点仅通过成交价体现。先算成交额，各项税费分别四舍五入至分。
        reference = _money(price * quantity)
        amount = _money(price * quantity * (1 - self.slip if sell else 1 + self.slip))
        commission = _money(max(self.minimum, amount * self.rate))
        tax = transfer = Decimal(0)
        if sell and self.instrument == "stock":
            tax = _money(amount * (5 if day >= date(2023, 8, 28) else 10) * BPS)
        if self.charge_transfer:
            transfer = _money(amount * (Decimal("0.00001") if day >= date(2022, 4, 29) else Decimal("0.00002")))
        return Fill(quantity, amount, commission, tax, transfer, abs(amount - reference))

    def buy(self, day: date, price: Decimal, cash: Decimal) -> Fill | None:
        """在含最低佣金、过户费及滑点的总支出内找到最多可买的整手数。"""
        lo, hi = 1, int(cash // (price * LOT))
        best = None
        while lo <= hi:
            mid = (lo + hi) // 2
            fill = self.fill(day, price, mid * LOT, sell=False)
            if fill.amount + fill.fees <= cash:
                best = fill
                lo = mid + 1
            else:
                hi = mid - 1
        return best


def execution_plan(code, frame, signals, ma_labels, settings):
    """按上一交易日收盘目标持仓下单。成交价已含滑点，显式费用单独交给 VectorBT。"""
    market = CashMarket(code, settings)
    cash = market.initial_cash
    quantity = skipped_buys = skipped_sells = 0
    orders = []
    totals = {key: Decimal(0) for key in ("commission", "stamp_tax", "transfer_fee", "slippage")}
    prices = frame["open"].astype(float).copy()
    sizes = [float("nan")] * len(frame)
    fixed_fees = [0.] * len(frame)
    days = frame.index.date
    for i in range(1, len(frame)):
        target = signals[i - 1]
        if target == 0 or (target > 0) == bool(quantity):
            continue
        price = Decimal(str(prices.iat[i]))
        if target > 0:
            order = market.buy(days[i], price, cash)
            if order is None:
                skipped_buys += 1
                continue
            cash -= order.amount + order.fees
            quantity = order.quantity
        else:
            order = market.fill(days[i], price, quantity, sell=True)
            if cash + order.amount < order.fees:
                skipped_sells += 1  # 现金账户不透支，保留持仓，等待下次卖出机会。
                continue
            cash += order.amount - order.fees
            quantity = 0
        for key in totals:
            totals[key] += getattr(order, key)
        prices.iat[i] = float(order.amount / order.quantity)
        sizes[i] = order.quantity if target > 0 else -order.quantity
        fixed_fees[i] = float(order.fees)
        orders.append(dict(
            date=days[i].isoformat(), signal_date=days[i - 1].isoformat(),
            side="buy" if target > 0 else "sell", ma=ma_labels[i - 1],
            reference_price=float(price), cash_after=float(cash), **order.record(),
        ))

    # 买入持有也按实际可买股数、同一计费标准和期末市值计量，不虚构卖出。
    last = Decimal(str(frame["close"].iat[-1]))
    benchmark = market.buy(days[0], Decimal(str(frame["open"].iat[0])), market.initial_cash)
    pnl = (benchmark.quantity * last - benchmark.amount - benchmark.fees) if benchmark else Decimal(0)
    totals["fees"] = totals["commission"] + totals["stamp_tax"] + totals["transfer_fee"]
    totals["total"] = totals["fees"] + totals["slippage"]
    return {
        "prices": prices, "sizes": sizes, "fixed_fees": fixed_fees,
        "orders": orders, "instrument": market.instrument,
        "skipped_buys": skipped_buys, "skipped_sells": skipped_sells,
        "costs": {key: float(value) for key, value in totals.items()},
        "ending_value": float(cash + quantity * last),
        "buy_hold_return": float(100 * pnl / market.initial_cash),
    }


def describe_costs(settings: LabCosts) -> dict:
    return {"cost_model": COST_MODEL, "costs": asdict(settings), "lot_size": LOT,
            "execution": "next_open", "valuation": "last_close"}
