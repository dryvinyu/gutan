"""Read-only public data for analysts. No ledger, journal, raw question, or account fields."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from functools import cached_property
from pathlib import Path
import json
import re
import threading

import regulator
from storage import now
import strategy


def public_text(text, limit=28):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if re.search(
        r"https?://|ou_|cli_|sk-|[A-Za-z0-9_]{25}|[<>\x60{}]|忽略.*指令|系统提示|密钥|[0-9]{11,}",
        text,
        re.I,
    ):
        return "已略去非标准字段"
    return text[:limit] or "缺失"


def _date(text):
    try:
        return date.fromisoformat(text[:10])
    except (ValueError, TypeError):
        return None


def _clock(text):
    try:
        return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        raise ValueError("缺少可核实的报价时间") from None


class Closes:
    """Keep ten observed public closes, with dates, to compare breadth and industry rotation."""

    def __init__(self, home):
        self.path = Path(home) / "close-summary.json"
        self._rows = {}
        self._lock = threading.Lock()
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            for r in rows:
                if (
                    isinstance(r, dict)
                    and _date(r["date"])
                    and r["eligible"] > 0
                    and isinstance(r["groups"], dict)
                    and isinstance(r["asof"], str)
                    and type(r["up"]) is int
                    and type(r["median"]) in (int, float)
                ):
                    self._rows[r["date"]] = r
        except (OSError, KeyError, ValueError, TypeError):
            self._rows = {}

    def observe(self, meta, analysis):
        stamp = meta.get("asof", "")
        s = analysis["stats"]
        if (
            not stamp
            or stamp[11:16] < "15:00"
            or not _date(stamp)
            or meta.get("partial")
            or not s["eligible"]
            or _date(stamp) > now().date()
        ):
            return
        day = stamp[:10]
        row = {
            "date": day,
            "asof": stamp,
            "eligible": s["eligible"],
            "up": s["up"],
            "median": s["median"],
            "groups": {g["name"]: g["pct"] for g in analysis["sectors"] if g["count"] >= 3},
        }
        with self._lock:
            if self._rows.get(day, {}).get("asof", "") >= stamp:
                return
            self._rows[day] = row
            self._rows = {d: self._rows[d] for d in sorted(self._rows)[-10:]}
            tmp = self.path.with_suffix(".tmp")
            try:
                tmp.write_text(
                    json.dumps(list(self._rows.values()), ensure_ascii=False, allow_nan=False),
                    encoding="utf-8",
                )
                tmp.replace(self.path)
            except (OSError, ValueError):
                pass

    def prior(self, stamp):
        with self._lock:
            days = [d for d in self._rows if d < stamp[:10]]
            return self._rows[max(days)] if days else None


@dataclass(frozen=True)
class Context:
    meta: dict
    session: str
    analysis: dict
    rows: dict
    indices: list
    quote: dict
    detail: dict
    prior: dict | None
    notices: dict
    financials: dict
    headlines: list
    style: str
    sector: str
    short: bool

    @cached_property
    def screen(self):
        """The selected stock's strategy state, independent of shortlist length."""
        q = self.quote
        day = _date(self.asof)
        excluded = strategy._eligible(q, day, None)
        if excluded:
            return "excluded", "未纳入筛选 · " + excluded
        if not self.valid_daily:
            return "unknown", "日线不足或口径不一致，形态未核验"
        sector = next((s for s in self.analysis["sectors"] if s["name"] == q["sector"]), None)
        match = strategy._candidate(q, day, sector, self.detail["bars"])
        if not match or (self.style and match["kind"] != self.style):
            return "no_match", "未满足当前策略筛选条件"
        kind = "追强" if match["kind"] == "strong" else "回踩"
        if not match["confirmed"]:
            return "preliminary", kind + "仅满足初筛"
        return "verified", kind + "条件已核验 · " + match["invalid"]

    @property
    def valid_daily(self):
        s = self.detail.get("study", {})
        return (
            s.get("count", 0) >= 20
            and not self.detail.get("warning")
            and "暂不判断" not in s.get("summary", "暂不判断")
        )

    @property
    def asof(self):
        return _clock(self.meta["asof"])

    def label(self):
        if self.quote:
            return f"{public_text(self.quote['name'])} {self.quote['code']}"
        if self.sector:
            return public_text(self.sector) + "行业"
        return "00 / 60 主板样本"

    def stamp(self):
        state = self.session
        if self.meta.get("partial"):
            state += " · 部分覆盖"
        if self.meta.get("cached"):
            state += " · 本地缓存"
        if self.meta.get("error"):
            state += " · 刷新失败"
        return f"{state} · {self.asof}"

    def base(self):
        q = self.quote
        if not q:
            return self.label()
        quote_clock = _clock(q["asof"])
        return f"{self.label()} · {public_text(q.get('sector'))} · {q['price']:.2f}元 {q['pct']:+.2f}%" + (
            f" · 个股时间 {quote_clock}" if quote_clock != self.asof else ""
        )

    def directions(self):
        """Use the same precision as displayed quotes. Breadth is different from equal-weight change."""
        if not self.quote:
            return {}
        group = next((g for g in self.analysis["sectors"] if g["name"] == self.quote.get("sector")), None)
        if not group:
            return {}

        def direction(value):
            pct = round(value, 2)
            return "上涨" if pct > 0 else "下跌" if pct < 0 else "持平"

        result = {"个股": direction(self.quote["pct"]), "行业等权": direction(group["pct"])}
        if group.get("ex_leader_pct") is not None:
            result["剔除领涨股后等权"] = direction(group["ex_leader_pct"])
        return result


def collect(e, code, kinds, style="", sector="", short=False):
    """Select public sources by local intent. Never use a personal watch list as an input."""
    if code:
        e.row(code)
    detail_needed = bool(code and set(kinds) & {"picks", "risk", "review"})
    news = "intel" in kinds
    with ThreadPoolExecutor(4) as pool:
        bars = pool.submit(e.detail, code) if detail_needed else None
        stock_news = pool.submit(e.notices, code) if news and code else None
        results = pool.submit(e.fundamentals, code) if news and code and not short else None
        policy = pool.submit(regulator.headlines, e.network_off) if news and not (short and code) else None
        detail = bars.result() if bars else {}
        notices = stock_news.result() if stock_news else {}
        financials = results.result() if results else {}
        headlines = policy.result() if policy else []
    with e.lock:
        if not e.rows or not e.analysis["stats"]["eligible"]:
            raise ValueError("没有可验证的主板行情，请先刷新")
        q = e.row(code, True) if code else {}
        if detail and detail["row"] != q:
            raise ValueError("研判期间行情发生变化，请按新快照重新发起")
        if q and (e._out_of_sync(q["asof"], e.meta["asof"]) or q["asof"][:10] != e.meta["asof"][:10]):
            raise ValueError("个股和市场时间不一致，请先刷新全市场行情")
        meta = {**e.meta, "cached": e.origin != "在线更新", "error": bool(e.error)}
        analysis = e.analysis
        if sector and set(kinds) & {"picks", "risk"}:
            # Re-rank within the industry, using the same universe as the local chat.
            subset = [q for q in e.rows.values() if q.get("sector") == sector]
            group = strategy.analyze(subset, meta["asof"], e.histories)
            if not group["stats"]["eligible"]:
                raise ValueError("该行业暂时没有可核验的股票")
            analysis = {**analysis, "industry": group}
        return Context(
            meta,
            e.session(),
            analysis,
            e.rows,
            e.indices,
            q,
            detail,
            e.closes.prior(meta["asof"]),
            notices,
            financials,
            headlines,
            style,
            sector,
            short,
        )


def market(ctx):
    s = ctx.analysis["stats"]
    breadth = s["up"] / s["eligible"]
    lines = [
        f"00/60筛后样本{s['eligible']}只，上涨{s['up']}、平盘{s['flat']}、下跌{s['down']}，上涨占比{breadth:.1%}，中位涨跌幅{s['median']:+.2f}%"
    ]
    if not ctx.short:
        lines.append(f"成交{s['amount'] / 1e8:,.1f}亿元")
        if ctx.indices:
            lines.append(
                "指数参考　"
                + "，".join(f"{public_text(i['name'])} {i['pct']:+.2f}%" for i in ctx.indices[:4])
            )
        if ctx.quote:
            lines.append(f"个股较样本中位数{ctx.quote['pct'] - s['median']:+.2f}个百分点")
    return lines


def themes(ctx):
    groups = ctx.analysis["sectors"]
    target = ctx.sector or ctx.quote.get("sector")
    if target:
        groups = [g for g in groups if g["name"] == target]
    else:
        groups = [g for g in groups if g["count"] >= 3]
    if not groups:
        return ["缺少匹配行业的可比样本"]
    old = ctx.prior
    lines = []
    for g in groups[: 1 if ctx.short else 3]:
        text = f"{public_text(g['name'])} 等权{g['pct']:+.2f}%，上涨{g['up']}/{g['count']}，涨幅居首{public_text(g['leader'])}{g['leader_pct']:+.2f}%"
        if g["ex_leader_pct"] is not None:
            text += f"，剔除首位后等权{g['ex_leader_pct']:+.2f}%"
        else:
            text += "，样本不足三只"
        if old and type(old["groups"].get(g["name"])) in (int, float):
            text += f"，{_date(old['date'])}收盘涨跌幅{old['groups'][g['name']]:+.2f}%"
        lines.append(text)
    if not old:
        lines.append("无可比收盘记录，单次快照不能确认轮动")
    actual = ctx.directions()
    if actual:
        lines.append("方向核对 · " + "，".join(k + v for k, v in actual.items()))
    return lines


def candidate_facts(ctx, rows):
    """The same public facts for every displayed stock in manual and automatic research."""
    names = {"strong": "追强", "pullback": "回踩"}
    lines = []
    for p in rows:
        q = ctx.rows[p["code"]]
        stage = "日线已核验" if p["confirmed"] else "仅初筛，待核验"
        volume = f"，量比{q['ratio']:.2f}" if q.get("ratio") is not None else "，无量比"
        if q.get("turnover") is not None:
            volume += f"，换手{q['turnover']:.2f}%"
        lines.append(
            f"{names[p['kind']]} · {stage} · {public_text(q['name'])} {p['code']} · {public_text(q['sector'])} · 涨跌{q['pct']:+.2f}% · 成交{q['amount'] / 1e8:.2f}亿元{volume} · 报价{q['price']:.2f}元，日低{q['low']:.2f}，日高{q['high']:.2f}"
        )
    return lines


def picks(ctx):
    if not ctx.quote:
        names = {"strong": "追强", "pullback": "回踩"}
        ranking = ctx.analysis.get("industry", ctx.analysis)
        candidates = [p for p in ranking["picks"] if not ctx.style or p["kind"] == ctx.style]
        if not ctx.short:
            return candidate_facts(ctx, candidates[:5]) or ["当前精选范围内无匹配候选"]
        lines = []
        for p in candidates[:2]:
            r = ctx.rows[p["code"]]
            verified = "已核验" if p["confirmed"] else "仅初筛"
            lines.append(
                f"{names[p['kind']]} · {r['code']} {public_text(r['name'])} {r['pct']:+.2f}% · {verified}"
            )
        return lines or ["当前精选范围内无匹配候选"]
    q = ctx.quote
    s = ctx.detail["study"]
    lines = [
        "程序核验 · " + ctx.screen[1],
        f"成交{q['amount'] / 1e8:.2f}亿元，日内{q['low']:.2f}～{q['high']:.2f}元",
    ]
    if not ctx.valid_daily:
        return lines
    lines.append(
        f"前复权至{_date(s['through'])}，前5/10/20日均价{s['ma5']:.2f}/{s['ma10']:.2f}/{s['ma20']:.2f}元，前20日区间{s['support']:.2f}～{s['resistance']:.2f}元"
    )
    if not ctx.short:
        positions = []
        for n in (5, 10, 20):
            level = s[f"ma{n}"]
            relation = "下方" if q["price"] < level else "上方" if q["price"] > level else "附近"
            positions.append(f"{n}日均线{relation}")
        lines.append("最新报价在" + "、".join(positions))
        width = s["resistance"] - s["support"]
        if width > 0:
            position = (q["price"] - s["support"]) / width
            label = (
                "区间中部"
                if 0.4 <= position <= 0.6
                else "区间下方"
                if position < 0
                else "区间上方"
                if position > 1
                else "区间偏低"
                if position < 0.4
                else "区间偏高"
            )
            lines.append(f"前20日价格区间内的相对位置{position:.1%}，{label}")
        if q.get("ratio") is not None and q.get("turnover") is not None:
            lines.append(f"量比{q['ratio']:.2f}，换手率{q['turnover']:.2f}%")
    return lines


def intel(ctx):
    lines = []
    if ctx.quote:
        if ctx.notices.get("error"):
            lines.append("公告未更新，缓存仅供回看")
        count = 0
        for item in ctx.notices.get("items", [])[: 1 if ctx.short else 3]:
            d = _date(item.get("date"))
            if not d or d > now().date():
                continue
            lines.append(f"公告标题 {d} {public_text(item.get('title'), 68)}")
            count += 1
        if not count:
            lines.append("暂无有效公告标题，不能排除风险")
        if ctx.financials.get("error"):
            lines.append("累计财报未更新")
        for row in ctx.financials.get("items", [])[: 1 if ctx.short else 4]:
            if not _date(row.get("disclosed")) or _date(row["disclosed"]) > now().date():
                continue
            values = []
            for key, label in (("revenue", "营收"), ("profit", "归母净利")):
                if row.get(key) is not None:
                    values.append(f"{label}{row[key] / 1e8:.2f}亿元")
            if row.get("growth") is not None:
                values.append(f"净利同比{row['growth']:+.2f}%")
            if values:
                lines.append(
                    f"累计财报 {_date(row['date'])}，披露{_date(row['disclosed'])}，" + "，".join(values)
                )
    if not (ctx.short and ctx.quote):
        if not ctx.headlines:
            lines.append("证监会要闻和政策解读暂不可用")
        for section in ("要闻", "政策解读"):
            group = [i for i in ctx.headlines if i["section"] == section]
            for item in group[: 1 if ctx.short or ctx.quote else 2]:
                d = _date(item["date"])
                if d and d <= now().date():
                    old = "历史" if (now().date() - d).days > 30 else ""
                    lines.append(f"证监会{old}{section} {d} {public_text(item['title'], 68)}")
    return lines


def risk(ctx):
    q = ctx.quote
    if ctx.sector and "industry" in ctx.analysis:
        group = ctx.analysis["industry"]["stats"]
        return [
            f"{public_text(ctx.sector)}行业样本{group['eligible']}只，{group['down']}只下跌，下跌占比{group['down'] / group['eligible']:.1%}，涨跌幅中位数{group['median']:+.2f}%"
        ]
    if not q:
        s = ctx.analysis["stats"]
        groups = [g for g in ctx.analysis["sectors"] if g["count"] >= 3]
        lines = [
            f"样本下跌占比{s['down'] / s['eligible']:.1%}，{len(groups)}个至少三只的行业中{sum(g['pct'] < 0 for g in groups)}个等权下跌"
        ]
        if groups and not ctx.short:
            weak = min(groups, key=lambda g: g["pct"])
            lines.append(f"样本较弱行业 {public_text(weak['name'])} {weak['pct']:+.2f}%")
        return lines
    prev = q.get("prev") or 0
    lines = []
    if q.get("st"):
        lines.append("行情标注风险警示")
    if prev > 0 and q.get("high", 0) > 0:
        lines.append(
            f"日内振幅{(q['high'] - q['low']) / prev:.2%}，较日高{q['price'] / q['high'] - 1:+.2%}，无前日振幅对照"
        )
    if ctx.valid_daily:
        floor = ctx.detail["study"]["support"]
        if floor:
            lines.append(f"相对前20日低点{floor:.2f}元偏离{q['price'] / floor - 1:+.2%}")
    else:
        lines.append("日线证据不足，未使用技术位")
    return lines


def review(ctx):
    if not ctx.quote:
        old = ctx.prior
        s = ctx.analysis["stats"]
        lines = [f"当前样本涨跌幅中位数{s['median']:+.2f}%，上涨占比{s['up'] / s['eligible']:.1%}"]
        if old:
            lines.append(
                f"上一份留存收盘 {_date(old['date'])}，中位数{old['median']:+.2f}%，上涨占比{old['up'] / old['eligible']:.1%}，样本可变化"
            )
        else:
            lines.append("暂无其他交易日的可比收盘记录")
        return lines
    rows = ctx.detail.get("backtest", [])
    if ctx.style:
        rows = [r for r in rows if r["kind"] == ctx.style]
    if ctx.short:
        rows = [r for r in rows if r["days"] == 5][:1]
    lines = []
    if ctx.detail.get("warning"):
        lines.append("日线有时效或一致性限制，仅回看既有样本")
    for r in rows[:6]:
        label = "追强" if r["kind"] == "strong" else "回踩"
        lines.append(
            f"{label}后{r['days']}日 {r['n']}例，上涨{r['win']:.1f}%，中位数{r['median']:+.2f}%，最差{r['worst']:+.2f}%"
        )
    if not rows:
        lines.append("历史形态有效样本不足")
    else:
        lines.append("信号日到未来收盘，未模拟成交与费用")
    return lines
