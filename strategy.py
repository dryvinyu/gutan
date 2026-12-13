"""股探的纯计算层。行情时间为中国本地时间，百分数 1 表示 1%。"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from statistics import median

MIN_AMOUNT = 100_000_000
MIN_AGE = 30  # 自然日，策略过滤器
MAX_PICKS = 8
HORIZONS = (3, 5, 10)


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _day(value):
    s = str(value or "").strip()
    try:
        if len(s) == 8 and s.isdigit():
            return date(int(s[:4]), int(s[4:6]), int(s[6:]))
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _clock(value):
    s = str(value or "").strip()
    if len(s) < 16:
        return None
    try:
        return datetime.fromisoformat(s).time()
    except ValueError:
        return None


def _eligible(row, batch_day, batch_clock):
    code = str(row.get("code", "")).strip()
    if not re.fullmatch(r"(?:00|60)[0-9]{4}", code) or "001001" <= code <= "001199":
        return "非目标代码"
    name = unicodedata.normalize("NFKC", str(row.get("name") or "")).upper()
    name = re.sub(r"\s+", "", name)
    if (
        not name
        or row.get("st") is True
        or name.startswith(("*ST", "ST", "S*ST", "SST", "退"))
        or name.endswith("退")
    ):
        return "简称缺失或风险警示"
    day, clock = _day(row.get("asof")), _clock(row.get("asof"))
    if row.get("asof") and not day:
        return "行情日期无效"
    if batch_day and day and (day != batch_day or (batch_clock and clock and clock > batch_clock)):
        return "行情时间不匹配"
    listed = _day(row.get("listed"))
    if name.startswith(("N", "C")) or (
        listed and (day or batch_day) and ((day or batch_day) - listed).days < MIN_AGE
    ):
        return "新股或上市日期异常"
    price, amount, pct = (_number(row.get(k)) for k in ("price", "amount", "pct"))
    if row.get("halted") or row.get("suspended") or "停牌" in str(row.get("status", "")):
        return "停牌或无成交"
    if (
        (amount or 0) <= 0
        or (price or 0) <= 0
        or (row.get("volume") is not None and (_number(row["volume"]) or 0) <= 0)
    ):
        return "停牌或无成交"
    if pct is None or pct <= -100:
        return "涨跌幅无效"
    high, low = _number(row.get("high")), _number(row.get("low"))
    if (high and price > high) or (low and price < low):
        return "日内价格矛盾"
    return None


def _daily(bars, before=None):
    """仅使用有效且可区分的交易日期。同日修正记录以最后一条有效记录为准。"""
    result = {}
    for bar in bars or ():
        day = _day(bar.get("date"))
        if not day or (before and day >= before):
            continue
        close, high, low = (_number(bar.get(k)) for k in ("close", "high", "low"))
        if not (close and high and low and 0 < low <= close <= high):
            continue
        if any(bar.get(k) is not None and (_number(bar[k]) or 0) <= 0 for k in ("volume", "amount")):
            continue
        result[day] = (day, close, high, low)
    return sorted(result.values())


def _levels(history):
    window = history[-20:]
    levels = {
        "support": min((b[3] for b in window), default=None),
        "resistance": max((b[2] for b in window), default=None),
    }
    for length in (5, 10, 20):
        levels[f"ma{length}"] = (
            math.fsum(b[1] for b in window[-length:]) / length if len(window) >= length else None
        )
    return levels


def _shape(price, high, low, previous, pct):
    """快照和历史形态共用判断。阈值由产品定义，不推算涨跌停。"""
    if not (
        price
        and high
        and low
        and previous
        and 0 < low <= price <= high
        and low < high
        and previous > 0
        and pct is not None
    ):
        return None
    if 4 <= pct <= 10.5 and price >= high * 0.98:
        return "strong"
    if -4 <= pct <= 2 and low <= previous * 0.99 and price >= low * 1.01:
        return "pullback"
    return None


def _confirm(kind, price, low, previous_bars):
    """返回形态成立时的参照名称、价格。所有均线均截至信号前一日。"""
    if len(previous_bars) < 20:
        return None
    levels = _levels(previous_bars)
    if kind == "strong":
        if price >= levels["resistance"]:
            return "前20日高点", levels["resistance"]
    elif kind == "pullback" and levels["ma5"] > levels["ma10"] > levels["ma20"]:
        for period in (5, 10):
            ref = levels[f"ma{period}"]
            if ref * 0.98 <= low <= ref * 1.02 and price >= ref:
                return f"前{period}日均价", ref
    return None


def _history_issue(history, day, previous):
    if not day:
        return "缺少行情日期"
    if not history:
        return "暂无此前日线"
    if (day - history[-1][0]).days > 14:
        return "日线距行情超过14天"
    if previous and abs(history[-1][1] - previous) > max(0.011, previous * 0.005):
        return "日线末收与昨收不符"
    return None


def _sector_stats(groups):
    sectors = []
    for name, members in groups.items():
        changes = [r["pct"] for r in members]
        n = len(changes)
        up = sum(x > 0 for x in changes)
        avg = math.fsum(changes) / n
        leader = max(members, key=lambda r: (r["pct"], r["amount"], r["code"]))
        sectors.append(
            dict(
                name=name,
                count=n,
                up=up,
                pct=round(avg, 2),
                amount=round(math.fsum(r["amount"] for r in members), 2),
                leader=leader["name"],
                leader_code=leader["code"],
                leader_pct=leader["pct"],
                ex_leader_pct=(
                    round(math.fsum(r["pct"] for r in members if r is not leader) / (n - 1), 2)
                    if n >= 3
                    else None
                ),
                hot=n >= 3 and up / n >= 0.6 and avg >= 0.8,
            )
        )
    return sorted(sectors, key=lambda s: (-s["hot"], -s["pct"], -s["amount"], s["name"]))


def _candidate(row, day, sector, bars):
    price, pct, amount = row["price"], row["pct"], row["amount"]
    high, low, prev = (_number(row.get(k)) for k in ("high", "low", "prev"))
    kind = _shape(price, high, low, prev, pct)
    if not kind or amount < MIN_AMOUNT:
        return None
    # 昨收和涨幅口径有冲突时保留原始行情广度，跳过个股信号。
    if abs(100 * (price / prev - 1) - pct) > 0.1:
        return None
    enough_sector = sector and sector["count"] >= 3
    if kind == "strong" and enough_sector and not sector["hot"]:
        return None
    prior = _daily(bars, day) if day else []
    issue = _history_issue(prior, day, prev)
    if not issue and len(prior) < 20:
        issue = f"仅{len(prior)}根此前日线"
    match = _confirm(kind, price, low, prior) if not issue else None
    if not issue and not match:
        return None
    notes = []
    if issue:
        notes.append(issue)
    if kind == "strong" and not enough_sector:
        notes.append("板块样本不足")
    facts = [f"{pct:+.2f}%", f"成交{amount / 1e8:.2f}亿"]
    if kind == "strong":
        facts.append(f"距日高{100 * (1 - price / high):.2f}%")
        if enough_sector:
            facts.append(f"{sector['name']}上涨{sector['up']}/{sector['count']}家")
        watch = f"关注能否守住高位并测试日高 {high:.2f}"
        invalid = "涨幅低于4%或距日高超过2%"
    else:
        facts.append(f"自日低反弹{100 * (price / low - 1):.2f}%")
        watch = f"关注反弹能否延续，日低 {low:.2f}"
        invalid = "自日低反弹不足1%或涨跌幅移出[-4%, 2%]"
    if match:
        label, ref = match
        facts.append(
            f"达到{label} {ref:.2f} 或以上"
            if kind == "strong"
            else f"均线多头排列，回到{label} {ref:.2f} 及以上"
        )
        watch = f"关注能否守住{label} {ref:.2f}"
        invalid += f"或跌破 {ref:.2f}"
    if notes:
        facts.insert(0, "初筛（" + "、".join(notes) + "）")
    return dict(
        code=row["code"],
        kind=kind,
        reason="，".join(facts),
        watch=watch,
        invalid=invalid + "，需重新核验",
        confirmed=not notes,
        asof=row.get("asof") or None,
    )


def analyze(rows, asof: str, histories=None):
    """按快照日期分析。未提供行业时不把所有未知股假设为同一个板块。"""
    batch_day, batch_clock = _day(asof), _clock(asof)
    exclusions = Counter()
    accepted = {}
    for row in rows:
        problem = _eligible(row, batch_day, batch_clock)
        if problem:
            exclusions[problem] += 1
            continue
        code = str(row["code"]).strip()
        if code in accepted:
            exclusions["重复代码"] += 1
            if str(row.get("asof") or "") < str(accepted[code].get("asof") or ""):
                continue
        accepted[code] = dict(
            row,
            code=code,
            price=float(row["price"]),
            pct=float(row["pct"]),
            amount=float(row["amount"]),
            sector=str(row.get("sector") or "").strip(),
        )
    groups = defaultdict(list)
    for row in accepted.values():
        if row["sector"] not in ("", "未知", "其他", "-", "--", "未分类"):
            groups[row["sector"]].append(row)
    sectors = _sector_stats(groups)
    by_name = {s["name"]: s for s in sectors}
    members = list(accepted.values())
    changes = [r["pct"] for r in members]
    stats = dict(
        up=sum(p > 0 for p in changes),
        down=sum(p < 0 for p in changes),
        flat=changes.count(0),
        median=round(median(changes), 2) if changes else 0.0,
        amount=round(math.fsum(r["amount"] for r in members), 2),
        eligible=len(members),
    )
    candidates = {"strong": [], "pullback": []}
    for row in members:
        pick = _candidate(
            row,
            _day(row.get("asof")) or batch_day,
            by_name.get(row["sector"]),
            (histories or {}).get(row["code"]),
        )
        if pick:
            candidates[pick["kind"]].append(pick)

    def order(pick):
        source = accepted[pick["code"]]
        return -pick["confirmed"], -source["amount"], -source["pct"], pick["code"]

    # 各取前四名，空位由另一组递补；组内优先完整验证的候选。
    for group in candidates.values():
        group.sort(key=order)
    picks = []
    for i in range(MAX_PICKS):
        for group in candidates.values():
            if len(group) > i:
                picks.append(group[i])
    coverage = dict(
        total=len(members) + sum(exclusions.values()),
        excluded=dict(exclusions),
        unknown_sector=len(members) - sum(s["count"] for s in sectors),
        unknown_listing=sum(not _day(r.get("listed")) for r in members),
        unknown_time=sum(not _clock(r.get("asof")) for r in members),
        matches={k: len(v) for k, v in candidates.items()},
    )
    return dict(stats=stats, sectors=sectors, picks=picks[:MAX_PICKS], coverage=coverage)


def study(row, bars):
    """近期高低点、均线和观察条件。无法定日时只描述所给日线。"""
    day = _day(row.get("asof"))
    prior = _daily(bars, day)
    levels = _levels(prior)
    result = {k: round(v, 4) if v is not None else None for k, v in levels.items()}
    previous = _number(row.get("prev"))
    price = _number(row.get("price"))
    issue = _history_issue(prior, day, previous)
    result.update(count=len(prior), through=prior[-1][0].isoformat() if prior else None)
    if issue or not price or price <= 0:
        result.update(
            summary=(issue or "当前价缺失") + "，暂不判断走势",
            watch="核对行情日期、昨收和日线口径",
            invalid="日线核验前不使用形态信号",
        )
        return result
    support, resistance = levels["support"], levels["resistance"]
    if len(prior) < 20:
        summary = f"仅{len(prior)}根此前日线，仅展示已有区间"
    elif price >= resistance:
        summary = "现价达到或超过前20日高点"
    elif price < support:
        summary = "现价低于前20日低点"
    elif levels["ma5"] > levels["ma10"] > levels["ma20"]:
        summary = "此前5、10、20日均价由高到低排列"
    else:
        summary = "现价在前20日区间内，短中期均线未呈多头排列"
    if price >= resistance:
        watch, invalid = f"观察能否守住前高 {resistance:.2f}", f"回到 {resistance:.2f} 下方，突破条件失效"
    elif price < support:
        watch, invalid = f"观察能否重回前低 {support:.2f}", f"未收复 {support:.2f} 前，原区间支撑已失效"
    else:
        watch, invalid = f"观察接近前高 {resistance:.2f} 时的表现", f"跌破前低 {support:.2f}，区间条件失效"
    result.update(summary=summary, watch=watch, invalid=invalid)
    return result


def backtest(bars):
    """按单只股票历史形态分组，比较信号日和之后第 N 根有效日线收盘。"""
    history = _daily(bars)
    samples = defaultdict(list)
    for i in range(20, len(history) - min(HORIZONS)):
        _, price, high, low = history[i]
        prev = history[i - 1][1]
        pct = round((price / prev - 1) * 100, 2)
        kind = _shape(price, high, low, prev, pct)
        if kind and _confirm(kind, price, low, history[i - 20 : i]):
            for days in HORIZONS:
                if i + days < len(history):
                    samples[kind, days].append((history[i + days][1] / price - 1) * 100)
    return [
        dict(
            kind=kind,
            days=days,
            n=len(values),
            win=round(100 * sum(r > 0 for r in values) / len(values), 2),
            median=round(median(values), 2),
            worst=round(min(values), 2),
            best=round(max(values), 2),
        )
        for (kind, days), values in sorted(samples.items())
    ]


def _positive(value, name):
    try:
        x = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name}必须为正数") from None
    if not x.is_finite() or x <= 0 or x.adjusted() > 18 or x.adjusted() < -8 or x.as_tuple().exponent < -12:
        raise ValueError(f"{name}必须为合理的有限正数")
    return x


def simulate(entry, stop, target, shares, capital=None):
    """仅计算给定三个价格的静态情景，忽略费用及成交限制。"""
    entry, stop, target = (
        _positive(v, k) for v, k in ((entry, "参考价"), (stop, "止损价"), (target, "目标价"))
    )
    shares = _positive(shares, "股数")
    if shares != shares.to_integral_value():
        raise ValueError("股数必须是正整数")
    if not stop < entry < target:
        raise ValueError("价格顺序应为止损价 < 参考价 < 目标价")
    capital = _positive(capital, "总资金") if capital is not None else None

    def rounded(x):
        return float(x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

    with localcontext() as context:
        context.prec = 64
        outlay, loss, gain = entry * shares, (entry - stop) * shares, (target - entry) * shares
        warnings = ["参考金额超过总资金"] if capital and outlay > capital else []
        return dict(
            outlay=rounded(outlay),
            loss=rounded(loss),
            gain=rounded(gain),
            ratio=rounded(gain / loss),
            weight=rounded(100 * outlay / capital) if capital else None,
            warnings=warnings,
        )
