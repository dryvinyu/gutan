"""单股历史形态回放。只依赖已提供的日线，不发网络请求，不写入模拟账本。"""

from __future__ import annotations

from math import isfinite
from statistics import median

import strategy


def _rate(value, label):
    x = strategy._number(value)
    if x is None or not 0 <= x < 10_000:
        raise ValueError(f"{label}应为大于等于 0、低于 10000 的基点数")
    return x / 10_000


def _sessions(bars):
    """Keep dated but untradeable rows so a blocked entry never silently rolls forward."""
    calendar = {}
    for bar in bars or ():
        if not isinstance(bar, dict):
            continue
        day = strategy._day(bar.get("date"))
        if day:
            calendar[day] = bar

    sessions = []
    for day, bar in sorted(calendar.items()):
        if bar.get("complete") is False or bar.get("is_complete") is False:
            continue
        valid = strategy._daily([bar])
        if (
            bar.get("halted")
            or bar.get("suspended")
            or "停牌" in str(bar.get("status", ""))
            or bar.get("tradable") is False
        ):
            valid = []
        daily = valid[0] if valid else None
        opening = strategy._number(bar.get("open"))
        buy = sell = False
        if daily:
            _, close, high, low = daily
            if low < high and opening is not None and low <= opening <= high:
                cap = strategy._number(bar.get("limit_up"))
                floor = strategy._number(bar.get("limit_down"))
                buy = not (cap and cap > 0 and opening >= cap)
                sell = not (floor and floor > 0 and close <= floor)
        sessions.append((day.isoformat(), daily, opening, buy, sell))
    return sessions


def _signals(sessions, kind):
    history = []
    for i, (_, bar, _, _, _) in enumerate(sessions):
        if bar is None:
            continue
        _, price, high, low = bar
        if len(history) >= 20:
            pct = round((price / history[-1][1] - 1) * 100, 2)
            if strategy._shape(price, high, low, history[-1][1], pct) == kind and strategy._confirm(
                kind, price, low, history[-20:]
            ):
                yield i
        history.append(bar)


def run(bars, kind, days=5, fee_bps=5, slip_bps=5):
    """Replay completed sessions. Both rates are per side. All output percentages use 1 for 1%."""
    if kind not in ("strong", "pullback"):
        raise ValueError("请选择热点追强或强势回踩")
    length = strategy._number(days)
    if length not in (1, 3, 5, 10):
        raise ValueError("持有期只能是 1、3、5 或 10 个交易日")
    days = int(length)
    fee = _rate(fee_bps, "单边费用")
    slip = _rate(slip_bps, "单边滑点")
    in_factor = (1 + slip) * (1 + fee)
    out_factor = (1 - slip) * (1 - fee)
    sessions = _sessions(bars)
    skipped = dict(overlap=0, blocked=0, incomplete=0)
    trades, returns = [], []
    wealth = peak = 1.0
    drawdown = 0.0
    busy_until = -1
    deferred = 0
    for signal in _signals(sessions, kind):
        # A signal on the exit close may schedule the next open. Never overlap positions.
        if signal < busy_until:
            skipped["overlap"] += 1
            continue
        buy = signal + 1
        if buy >= len(sessions):
            skipped["incomplete"] += 1
            continue
        if not sessions[buy][3]:
            skipped["blocked"] += 1
            continue
        due = buy + days
        sell = due
        while sell < len(sessions) and not sessions[sell][4]:
            sell += 1
        busy_until = sell
        if sell >= len(sessions):
            skipped["incomplete"] += 1
            continue

        opening = sessions[buy][2]
        closing = sessions[sell][1][1]
        entry = opening * in_factor
        exit_price = closing * out_factor
        # Compute end-of-day drawdown only for completed trades. A one-price day can
        # still have a mark. Missing marks carry forward and cannot create a new peak.
        for j in range(buy, sell + 1):
            mark = sessions[j][1]
            if mark:
                value = wealth * (mark[1] * out_factor / entry)
                if not isfinite(value) or value <= 0:
                    raise ValueError("日线价格或计算结果超出可用范围")
                peak = max(peak, value)
                drawdown = max(drawdown, 1 - value / peak)
        factor = exit_price / entry
        if not isfinite(factor * 100) or not isfinite(wealth * factor * 100):
            raise ValueError("净值超出可用范围，请核对日线价格")
        wealth *= factor
        pct = (factor - 1) * 100
        returns.append(pct)
        deferred += int(sell > due)
        trades.append(
            dict(
                signal_date=sessions[signal][0],
                entry_date=sessions[buy][0],
                exit_date=sessions[sell][0],
                open=opening,
                close=closing,
                entry=round(entry, 6),
                exit=round(exit_price, 6),
                pct=round(pct, 2),
                held=sell - buy,
                delay=sell - due,
            )
        )

    n = len(trades)
    return dict(
        n=n,
        win=round(100 * sum(r > 0 for r in returns) / n, 2) if n else 0.0,
        median=round(median(returns), 2) if n else 0.0,
        net=round((wealth - 1) * 100, 2),
        drawdown=round(drawdown * 100, 2),
        skipped=sum(skipped.values()),
        skipped_reasons=skipped,
        signals=n + sum(skipped.values()),
        deferred=deferred,
        trades=trades,
        kind=kind,
        days=days,
        fee_bps=float(fee_bps),
        slip_bps=float(slip_bps),
        through=sessions[-1][0] if sessions else None,
    )
