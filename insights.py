"""Select public topics locally. Never use a chat string, a rendered card or the notebook as a prompt."""

from __future__ import annotations

import re

import fable
import research
import research_data as data

# A fixed vocabulary keeps the analysis relevant even when the original question is private.
_PLANS = {
    "indices": (("market",), "指数表现与主板涨跌分布有无背离"),
    "market": (("market", "themes", "risk"), "解释市场强弱、行业分化和需要留意的风险"),
    "sectors": (("themes", "market"), "比较行业广度与龙头集中度，指出轮动证据的局限"),
    "picks": (("picks", "themes", "risk"), "比较名单内的观察条件、强弱差异与需要再核验的风险"),
    "quote": (("picks", "themes", "risk"), "结合行业、日线和成交解释个股强弱及反面证据"),
    "scenarios": (("picks", "themes", "intel", "risk"), "分别说明走强和转弱须复核的条件，避免预测开盘"),
    "sources": (("intel",), "区分公告事实与仍待查证的影响，不得把标题当成全文"),
    "fundamentals": (("intel",), "解释已披露的累计财报，区分可比期间，指出缺失资料"),
    "samples": (("review",), "比较已有形态样本的稳定性与偏差，说明统计局限"),
    "replay": (("review",), "区分带成本回放和形态统计，指出回放区间及样本偏差"),
    "portfolio": (("risk", "market"), "仅解读主板公开环境的风险，禁止推测任何个人持仓"),
    "sector": (("themes", "risk"), "行业内部是否分化，剔除领涨股后表现如何"),
    "compare": (("market", "risk"), "对照指定股票的涨幅、成交额和行业分布，不假设可持续性"),
    "review": (
        ("market", "themes", "review", "risk"),
        "复盘市场广度、行业集中与前次收盘变化，指出下一交易日待验证条件",
    ),
}
_BRIEFS = {
    "08:30": "盘前观察。按上次收盘区分已知信号和开盘后仍需复核的事项",
    "11:35": "午间简报。指出上午的强弱分布及午后需重新核对的条件",
    "15:30": "收盘复盘。概括当日广度、行业分化和相对上次收盘的变化",
    "20:30": "下个交易日观察。对照今日收盘条件，区分跟踪重点与风险",
}
_FOCUS = (
    (r"明天|下周|周[一二三四五]|次日|下[一個个]?交易日|开盘", "列出下一交易日的复核顺序，不预测走势"),
    (r"量能|放量|缩量|成交|换手", "重点解释成交与价格的配合及证据缺口"),
    (r"回踩|低吸|回调|支撑", "重点看回调深度与支撑是否有证据"),
    (r"追强|突破|压力位", "重点比较突破和冲高回落的识别依据"),
    (r"风险|转弱|回撤|危险|跌破", "优先说明转弱风险与反证"),
    (r"业绩|财报|利润", "重点核对披露期和盈利变化"),
    (r"公告|新闻|监管|政策", "区分公司披露与监管背景"),
    (r"分化|轮动|龙头|题材", "区分少数头部拉动和行业内普遍上涨"),
)
_RAW = re.compile(r"^(?:原始数据|原始|只看数据|仅看数据|纯数据|不用\s*AI|跳过\s*AI)[\s：:，,]*", re.I)
_WRITE = re.compile(r"^(?:提醒|关注|加入自选|盯住|日志|持仓\s*\d{6}|本地研判|模拟)")


def split_query(text):
    """An explicit request for raw data never writes notes or calls either model."""
    match = _RAW.match(text)
    if not match:
        return text, False
    body = text[match.end() :].strip() or "市场"
    if _WRITE.match(body):
        raise ValueError("「只看数据」用于查看行情。记录和提醒请单独发送。")
    if body.startswith("研判") and "预览" not in body:
        body = "研判预览 " + body[2:].strip()
    return body, True


def _plan(view, text, brief):
    kind = view.get("kind")
    if kind == "quotes":
        if view.get("sector"):
            kind = "sector"
        elif (
            view.get("comparison")
            and len(view["rows"]) >= 2
            and not re.search("持仓|自选|日志|成本|账户|仓位|本金", text)
        ):
            kind = "compare"
        else:
            return None
    if kind == "market" and re.search("复盘|收盘|盘后|回顾", text):
        kind = "review"
    if kind not in _PLANS:
        return None
    if kind in ("sources", "fundamentals", "samples") and not view.get(
        {"sources": "sources", "fundamentals": "reports", "samples": "rows"}[kind]
    ):
        return None
    if kind in ("picks", "sector", "sectors") and not view.get("rows"):
        return None
    keys, goal = _PLANS[kind]
    keys = set(keys)
    # A screen containing a public stock is eligible for further evidence. No title, button,
    # free-form field or typed question is copied into a model request.
    if brief:
        goal = _BRIEFS[brief]
        if brief in ("08:30", "20:30"):
            keys.update(("market", "intel"))
    elif kind == "picks" and view.get("shortlist"):
        keys.add("market")
    if kind in ("quote", "scenarios", "market", "review", "picks", "sector"):
        if re.search("新闻|政策|监管|情报|公告|基本面|业绩|财报|消息面", text):
            keys.add("intel")
        if re.search("历史|复盘|胜率|样本", text):
            keys.add("review")
        if re.search("市场|指数|大盘|情绪", text):
            keys.add("market")
    if kind == "sources" and not view.get("code"):
        goal = "核对证监会的公开标题与日期，区分政策解读和要闻，不推断个股影响"
    deep = kind in ("quote", "scenarios", "market", "review", "picks") and bool(
        re.search(r"深入|深度|综合(?:分析|研判|解读)|全面(?:分析|研判|解读)|会诊|全景|六个专项", text)
    )
    if deep:
        keys = {r.key for r in research.SPECIALISTS}
    if not brief and kind not in ("portfolio", "compare", "replay"):
        focus = [desc for pattern, desc in _FOCUS if re.search(pattern, text)]
        if focus:
            goal += "。" + "。".join(focus[:2])
    roles = [r for r in research.SPECIALISTS if r.key in keys]
    return kind, roles, goal, deep


def _public_comparison(ctx, view):
    lines = []
    for row in view["rows"][:8]:
        q = ctx.rows[row["code"]]
        if q["asof"] != row["asof"] or q["price"] != row["price"] or q["pct"] != row["pct"]:
            raise ValueError("报价已刷新")
        lines.append(
            f"{data.public_text(q['name'])} {q['code']} · {data.public_text(q['sector'])} · 涨跌{q['pct']:+.2f}% · 成交{q['amount'] / 1e8:.2f}亿元"
        )
    return lines


def _screened(ctx, view):
    # Use the same number, order, direction and verification state as this specific card.
    ranking = ctx.analysis.get("industry", ctx.analysis)["picks"]
    rows = [p for p in ranking if not ctx.style or p["kind"] == ctx.style]
    rows = rows[:5] if view["shortlist"] else rows
    if [(p["code"], p["kind"], p["confirmed"]) for p in rows] != [
        (p["code"], p["kind"], p["confirmed"]) for p in view["rows"]
    ]:
        raise ValueError("初筛结果已刷新")
    return data.candidate_facts(ctx, rows)


def _analyze(e, view, plan, original_stamp):
    kind, roles, goal, deep = plan
    keys = [r.key for r in roles]
    style = view.get("style", "")
    code = view.get("stock", {}).get("code") or view.get("code", "")
    sector = view.get("sector", "")
    if sector and not any(g["name"] == sector for g in e.analysis["sectors"]):
        raise ValueError("缺少行业依据")
    ctx = data.collect(e, code, keys, style, sector)
    if ctx.meta["asof"] != original_stamp:
        raise ValueError("行情已刷新")
    if view.get("stock") and any(
        ctx.quote[k] != view["stock"][k] for k in ("code", "price", "asof", "pct")
    ):
        raise ValueError("行情已刷新")
    facts = {r.title: r.gather(ctx) for r in roles}
    if kind == "picks":
        facts["选股分析"] = _screened(ctx, view)
    if kind == "compare":
        facts["市场分析"] += _public_comparison(ctx, view)
    if kind == "replay":
        m = view["metrics"]
        facts["复盘研究"].append(
            f"固定成本回放 {data._date(m['start'])} 至 {data._date(m['end'])}，持有{int(view['days'])}个交易日，完成{int(m['n'])}例，跳过{int(m['skipped'])}例。"
            + (
                f"正收益占比{m['win']:.2f}%，累计{m['net']:+.2f}%，最大回撤{m['drawdown']:.2f}%。"
                if m["n"]
                else ""
            )
        )
    if kind in ("sources", "fundamentals"):
        prefix = "累计财报 " if kind == "fundamentals" else "公告标题 " if code else "证监会"
        relevant = [
            v for v in facts["情报研究"] if v.startswith(prefix) and re.search(r"\d{4}-\d\d-\d\d", v)
        ]
        if not relevant:
            raise ValueError("缺少披露依据")
        facts["情报研究"] = relevant + (["来源暂未刷新，仅使用缓存。"] if view["warning"] else [])
    packet = {"范围": ctx.base(), "时间": ctx.stamp(), "分析重点": goal, "公开依据": facts}
    if "themes" in keys and ctx.directions():
        packet["方向核对"] = ctx.directions()
    if style in ("strong", "pullback"):
        packet["筛选方向"] = "追强" if style == "strong" else "回踩"
    screen = ctx.screen[0] if code and "picks" in keys else "shortlist" if kind == "picks" else None
    report, _, cached, error = research.analyze(e, roles, packet, screen=screen, deep=deep)
    sections = [{"name": r.title, "text": report[r.title]} for r in roles if report.get(r.title)]
    result = {
        "model": fable.NAME if report else None,
        "lead": report.get(research.LEAD.title, ""),
        "sections": sections,
        "cached": cached,
        "error": error,
        "stamp": ctx.stamp(),
        "deep": deep,
        "screen": ctx.screen[1] if code and "picks" in keys else "",
        "sources": research._sources(ctx, keys) if kind not in ("sources", "fundamentals") else [],
    }
    if e.meta.get("asof") != ctx.meta["asof"] or (code and e.row(code, True)["asof"] != ctx.quote["asof"]):
        result["error"] = (error + " 快照已更新，解读基于上述时间。").strip()
    return result


def enrich(e, text, message, stamp, brief=""):
    """Return the unchanged local response if no interpretation is useful or available."""
    if e.network_off or "research" in message or not message.get("layout") or not e.store.settings()["ai"]:
        return message
    if re.search("预览|预演", text) or text.startswith(("日志", "提醒", "核验", "研判", "本地研判")):
        return message
    try:
        plan = _plan(message["layout"], text, brief)
        if not plan or not e.fable.status()["ready"]:
            return message
        insight = _analyze(e, message["layout"], plan, stamp)
    except fable.Unavailable as exc:
        insight = {"error": str(exc)}
    except ValueError:
        insight = {"error": "公开资料不足或快照发生变化，先看本次数据。"}
    except Exception:
        insight = {"error": "AI 解读暂不可用，已保留本次数据。"}
    return {**message, "insight": insight}
