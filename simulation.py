"""本机模拟账本，只记录已知快照价格，无下单接口。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import sqlite3
import threading


def _positive(value, label):
    try:
        x = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label}需要有效数字") from None
    if not x.is_finite() or x <= 0 or x > 10**12 or x < Decimal("0.01"):
        raise ValueError(f"{label}须为有效正数且不超过一万亿")
    return x


def _cents(value, label):
    x = _positive(value, label)
    if x != x.quantize(Decimal(".01")):
        raise ValueError(f"{label}最多两位小数")
    return int(x * 100)


def _stamp(value):
    try:
        if not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d(?::\d\d)?)?", str(value)):
            raise ValueError()
        stamp = datetime.fromisoformat(value)
        return stamp.isoformat(sep=" ") if len(value) > 10 else stamp.date().isoformat()
    except (TypeError, ValueError):
        raise ValueError("缺少有效行情时间，暂不能模拟记账") from None


def _quote(code, rows, asof):
    r = rows.get(code)
    if (
        not r
        or r.get("code", code) != code
        or r.get("halted")
        or r.get("suspended")
        or "停牌" in str(r.get("status", ""))
    ):
        raise ValueError("没有该股的有效快照，暂不能模拟记账")
    stamp, batch = _stamp(r.get("asof")), _stamp(asof)
    if stamp[:10] != batch[:10] or (len(batch) > 10 and stamp > batch):
        raise ValueError("个股行情与快照日期或时间不匹配")
    _positive(r.get("amount"), "快照成交额")
    return r, stamp, _cents(r.get("price"), "快照价格")


def _yuan(cents):
    return float((Decimal(cents) / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


class Paper:
    """所有资金均为虚拟资金。买卖流水是唯一账本，交易和重算在同一事务内完成。"""

    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=8)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS paper_account (
                id INTEGER PRIMARY KEY CHECK(id=1), capital INTEGER NOT NULL CHECK(capital>0)
            );
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY, op TEXT NOT NULL CHECK(op IN ('buy','sell')),
                code TEXT NOT NULL, name TEXT NOT NULL, shares INTEGER NOT NULL CHECK(shares>0),
                cents INTEGER NOT NULL CHECK(cents>0), asof TEXT NOT NULL, note TEXT NOT NULL
            );
        """)

    def close(self):
        with self.lock:
            self.db.close()

    def _ledger(self):
        account = self.db.execute("SELECT capital FROM paper_account WHERE id=1").fetchone()
        capital = account[0] if account else None
        cash = capital or 0
        holdings, trades = {}, []
        for t in self.db.execute("SELECT * FROM paper_trades ORDER BY id"):
            code, qty, price = t["code"], t["shares"], t["cents"]
            pos = holdings.setdefault(code, dict(shares=0, cost=Decimal(0), locked=0, asof=""))
            if pos["asof"][:10] != t["asof"][:10]:
                pos["locked"] = 0
            pos.update(asof=t["asof"], name=t["name"])
            if t["op"] == "buy":
                cash -= qty * price
                pos["cost"] = (pos["cost"] * pos["shares"] + qty * price) / (pos["shares"] + qty)
                pos["shares"] += qty
                pos["locked"] += qty
            else:
                cash += qty * price
                pos["shares"] -= qty
            trades.append(
                dict(
                    id=t["id"],
                    op=t["op"],
                    code=code,
                    name=t["name"],
                    shares=qty,
                    price=price / 100,
                    asof=t["asof"],
                    note=t["note"],
                    amount=qty * price / 100,
                )
            )
        return capital, cash, holdings, trades

    def _state(self, rows, asof):
        capital, cash, holdings, trades = self._ledger()
        equity = cash if capital is not None else None
        positions = []
        for code, p in sorted(holdings.items()):
            if p["shares"] <= 0:
                continue
            price = pnl = stamp = None
            available = 0
            name = p["name"]
            try:
                row, stamp, cents = _quote(code, rows, asof)
                if stamp < p["asof"] or (trades and stamp[:10] < trades[-1]["asof"][:10]):
                    raise ValueError("持仓价格早于账本")
            except ValueError:
                equity = None
                stamp = None
            else:
                if equity is not None:
                    equity += p["shares"] * cents
                name = row.get("name") or name
                price = cents / 100
                pnl = _yuan((cents - p["cost"]) * p["shares"])
                available = p["shares"] - (p["locked"] if stamp[:10] == p["asof"][:10] else 0)
            positions.append(
                dict(
                    code=code,
                    name=name,
                    shares=p["shares"],
                    available=available,
                    cost=round(float(p["cost"] / 100), 4),
                    price=price,
                    pnl=pnl,
                    asof=stamp,
                )
            )
        return dict(
            capital=capital / 100 if capital is not None else None,
            cash=cash / 100,
            equity=equity / 100 if equity is not None else None,
            pnl=(equity - capital) / 100 if equity is not None else None,
            positions=positions,
            trades=trades[::-1],
            asof=asof,
            label="模拟账本 · 按行情快照记账，未计税费和滑点",
        )

    def state(self, rows, asof):
        with self.lock, self.db:
            self.db.execute("BEGIN")
            return self._state(rows, asof)

    def apply(self, data, rows, asof):
        if not isinstance(data, dict) or data.get("op") not in ("init", "buy", "sell"):
            raise ValueError("不支持该模拟操作")
        op = data["op"]
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            capital, cash, holdings, trades = self._ledger()
            if op == "init":
                if capital is not None:
                    raise ValueError("模拟账户已初始化，不能重复注资")
                capital = _cents(data.get("capital"), "初始资金")
                self.db.execute("INSERT INTO paper_account VALUES (1,?)", (capital,))
                return self._state(rows, asof)
            if capital is None:
                raise ValueError("请先设置模拟账户的初始资金")
            code = data.get("code")
            if (
                not isinstance(code, str)
                or not re.fullmatch(r"(?:00|60)[0-9]{4}", code)
                or "001001" <= code <= "001199"
            ):
                raise ValueError("请输入 00 或 60 开头的六位主板 A 股代码")
            row, stamp, cents = _quote(code, rows, asof)
            pos = holdings.get(code, dict(shares=0, locked=0, asof=""))
            if stamp < pos["asof"] or (trades and stamp[:10] < trades[-1]["asof"][:10]):
                raise ValueError("快照早于已记账行情，不能倒填")
            qty = _positive(data.get("shares"), "股数")
            if qty != qty.to_integral_value() or qty > 1_000_000:
                raise ValueError("单笔模拟数量应为不超过100万股的正整数")
            qty = int(qty)
            note = data.get("note", "")
            if not isinstance(note, str) or len(note) > 500:
                raise ValueError("模拟备注应为500字以内的文字")
            if op == "buy":
                if qty % 100:
                    raise ValueError("模拟买入数量必须为100股的整数倍")
                if row.get("limit_up") and cents >= _cents(row["limit_up"], "涨停价"):
                    raise ValueError("快照已达涨停价，模拟账本不假设可以买入")
                if qty * cents > cash:
                    raise ValueError("模拟可用资金不足")
            else:
                if row.get("limit_down") and cents <= _cents(row["limit_down"], "跌停价"):
                    raise ValueError("快照已达跌停价，模拟账本不假设可以卖出")
                if qty > pos["shares"]:
                    raise ValueError("模拟持仓数量不足")
                available = pos["shares"] - (pos["locked"] if stamp[:10] == pos["asof"][:10] else 0)
                if qty > available:
                    raise ValueError(f"T+1 限制，当前快照可售 {available} 股")
                if qty % 100 and qty != pos["shares"]:
                    raise ValueError("模拟卖出需按100股的整数倍或一次清仓")
            self.db.execute(
                "INSERT INTO paper_trades(op,code,name,shares,cents,asof,note) VALUES (?,?,?,?,?,?,?)",
                (op, code, row.get("name") or code, qty, cents, stamp, note.strip()),
            )
            return self._state(rows, asof)
