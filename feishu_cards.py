"""Native Feishu cards. Local presentation only, with no market or model calls."""

from __future__ import annotations

import json
import re

# Leave room for message serialization. Each text element stays under 512 UTF-16 units.
MAX_BYTES = 28_000
SAFE_LABEL = re.compile(r"[\u3400-\u9fffA-Za-z0-9（） %·+.,/，：、\-]{1,55}")
SOURCE = re.compile(
    r"https://(?:data\.eastmoney\.com/notices/detail/(?:00|60)\d{4}/AN\d+\.html"
    r"|www\.csrc\.gov\.cn/csrc/c\d+/c\d+/content\.shtml)"
)


def _plain(value):
    return {"tag": "plain_text", "content": str(value)}


def _div(value, *, size="", color="", align=""):
    t = _plain(value)
    if size:
        t["text_size"] = size
    if color:
        t["text_color"] = color
    if align:
        t["text_align"] = align
    return {"tag": "div", "text": t}


def _blocks(value):
    """Wrap at punctuation, avoiding torn surrogate pairs in long Chinese messages."""
    rest = str(value)
    while len(rest.encode("utf-16-le")) > 880:
        prefix = rest.encode("utf-16-le")[:880].decode("utf-16-le", errors="ignore")
        stop = len(prefix)
        for split in ("\n\n", "\n", " · ", "。", "，", " "):
            at = prefix.rfind(split)
            if at >= len(prefix) // 3:
                stop = at + len(split)
                break
        yield rest[:stop]
        rest = rest[stop:]
    if rest:
        yield rest


def _prose(value, **style):
    return [_div(part, **style) for part in _blocks(value)]


def _note(text, align="", color="grey"):
    return _div(text, size="notation", color=color, align=align)


def _md(markup, align="", size=""):
    # Only for templates and formatted numbers. Free text is rendered with _div.
    m = {"tag": "markdown", "content": markup}
    if align:
        m["text_align"] = align
    if size:
        m["text_size"] = size
    return m


def _heading(text, align=""):
    return _md(f"**{text}**", align) if SAFE_LABEL.fullmatch(text) else _div(text, align=align)


def _ink(n):
    return "red" if n > 0 else "green" if n < 0 else "grey"


def _pct(n, align="right", size="normal"):
    return _md(f"<font color='{_ink(n)}'>**{n:+.2f}%**</font>", align, size)


def _row(*cells, weights=None, space="6px"):
    columns = []
    for idx, cell in enumerate(cells):
        col = {
            "tag": "column",
            "width": "weighted",
            "weight": weights[idx] if weights else 1,
            "vertical_align": "center",
            "elements": cell if isinstance(cell, list) else [cell],
        }
        if len(col["elements"]) > 1:
            col["vertical_spacing"] = "0px"
        columns.append(col)
    return {"tag": "column_set", "horizontal_spacing": space, "columns": columns}


def _metrics(*entries):
    return _row(
        *[
            [_note(label, "center"), _div(value, size="heading-3", color=color, align="center")]
            for label, value, color in entries
        ]
    )


def _panel(title, elements):
    return {
        "tag": "collapsible_panel",
        "expanded": False,
        "header": {
            "title": _plain(title),
            "vertical_align": "center",
            "padding": "7px 10px 7px 10px",
            "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined", "size": "16px 16px"},
            "icon_position": "right",
            "icon_expanded_angle": -180,
        },
        "border": {"color": "grey-200", "corner_radius": "8px"},
        "vertical_spacing": "8px",
        "padding": "2px 10px 10px 10px",
        "elements": elements,
    }


def _button(label, text, style="default", size="small"):
    return {
        "tag": "button",
        "type": style,
        "width": "fill",
        "size": size,
        "text": _plain(label[:24]),
        "behaviors": [{"type": "callback", "value": {"gutan": text}}],
    }


def _actions(message):
    return [
        (a["label"], a["text"])
        for a in (message.get("actions") or [])[:5]
        if isinstance(a, dict)
        and isinstance(a.get("label"), str)
        and a["label"]
        and isinstance(a.get("text"), str)
        and 0 < len(a["text"]) <= 512
    ]


def _buttons(actions):
    """At most three short labels per row, sized for a phone."""
    if not actions:
        return []
    short = {"现在还成立吗？": "重新核验", "返回研判菜单": "返回菜单", "历史统计": "历史统计"}
    items = []
    for label, cmd in actions:
        style = "primary" if cmd.startswith(("核验 ", "研判菜单", "研判预览")) else "default"
        items.append(_button(short.get(label, label), cmd, style))
    if len(items) == 1:
        return items
    n = 3 if len(items) in (3, 5) else 2
    return [_row(*items[i : i + n]) for i in range(0, len(items), n)]


def _frame(title, items, *, subtitle="", badge="", color="blue", summary="", actions=()):
    header = {"template": color, "title": _plain(title[:100]), "padding": "10px 14px 10px 14px"}
    if subtitle:
        header["subtitle"] = _plain(subtitle[:120])
    if badge:
        header["text_tag_list"] = [{"tag": "text_tag", "color": "neutral", "text": _plain(badge[:16])}]
    return {
        "schema": "2.0",
        "config": {
            "enable_forward": False,
            "update_multi": True,
            "summary": {"content": str(summary or title)[:80]},
        },
        "header": header,
        "body": {
            "padding": "12px 14px 12px 14px",
            "vertical_spacing": "10px",
            "elements": [*items, *_buttons(actions)],
        },
    }


def _stamp(text):
    # Keep the original quote date, session and any coverage/delay qualifications.
    return re.sub(r"(\d{4}-\d\d-\d\d \d\d:\d\d):00\b", r"\1", str(text or ""))


def _quote_line(q):
    return _metrics(
        ("报价 / 元", f"{q['price']:.2f}", ""),
        ("涨跌幅", f"{q['pct']:+.2f}%", _ink(q["pct"])),
        ("成交 / 亿", f"{q['amount'] / 1e8:,.2f}", ""),
    )


def _ticker(q, cmd):
    # Feishu left-aligns primary_text buttons even when the column has extra room.
    return [_button(q["name"], cmd, "primary_text", "tiny"), _note(q["code"], "left")]


def _picks(message, view):
    rows = view["rows"]
    title = message["title"]
    actions = _actions(message)
    if not rows:
        return _frame(
            title,
            [_div("当前没有符合条件的股票"), _note("仅检查 00、60 开头的主板样本")],
            color="turquoise",
            subtitle=_stamp(view["stamp"]),
            actions=actions,
        )
    strong = sum(r["kind"] == "strong" for r in rows)
    verified = sum(r["confirmed"] for r in rows)
    counts = [f"{k} {n} 只" for k, n in (("追强", strong), ("回踩", len(rows) - strong)) if n]
    stage = (
        "全部待核验" if not verified else "日线已核验" if verified == len(rows) else f"已核验 {verified} 只"
    )
    summary = "   ·   ".join(counts + [stage])
    items = [*_insight(message), _note(summary)]
    checks = []
    rest = []
    cmds = {v.split()[-1]: v for _, v in actions if v.startswith(("情景 ", "分析 "))}
    for i, r in enumerate(rows):
        breakout = r["kind"] == "strong"
        key, tone = ("追强", "blue") if breakout else ("回踩", "turquoise")
        ref = f"日高 {r['high']:.2f}" if breakout else f"日低 {r['low']:.2f}"
        if 0 < verified < len(rows):
            ref = "日线已核验" if r["confirmed"] else "仅初筛"
        cmd = cmds.get(r["code"], ("情景 " if view["shortlist"] else "分析 ") + r["code"])
        (items if i < 5 else rest).append(
            _row(
                _ticker(r, cmd),
                [_md(f"<text_tag color='{tone}'>{key}</text_tag>", "center"), _note(ref, "center")],
                [_heading(f"{r['price']:.2f}", "right"), _pct(r["pct"])],
                weights=(4, 4, 3),
            )
        )
        checks.append(_heading(f"{r['name']}  ·  {r['code']}"))
        if len(rows) > 5:
            checks.append(_div("\n".join([r["watch"], r["reason"], r["invalid"]])))
        else:
            checks.extend(
                [_div(r["watch"]), _note(r["reason"]), _div(r["invalid"], color="orange", size="notation")]
            )
    if rest:
        items.append(_panel(f"继续查看  ·  其余 {len(rest)} 只", rest))
    items.append(_panel("逐股依据与失效条件", checks))
    items.append(
        _note(
            "点股名查看详情。开盘后请复核报价和公告。仅供观察。"
            if "休市" in view["stamp"]
            else "点股名查看详情。初筛需核验日线，名单仅供观察。"
        )
    )
    footer = [a for a in actions if not a[1].startswith(("情景 ", "分析 "))]
    if not footer:
        footer = [("主板概览", "市场"), ("研判菜单", "研判菜单")]
    return _frame(
        title,
        items,
        subtitle=_stamp(view["stamp"]),
        badge=f"{len(rows)} 只",
        color="turquoise",
        actions=footer,
        summary=f"{title} · {summary}",
    )


def _industry_table(rows):
    widths = (4, 3, 3)
    items = [
        _row(
            _note("行业 / 领涨股"), _note("上涨家数", "center"), _note("等权涨跌", "right"), weights=widths
        )
    ]
    for g in rows:
        items.append(
            _row(
                [_heading(g["name"]), _note(g["leader"])],
                _div(f"{g['up']} / {g['count']}", align="center"),
                _pct(g["pct"]),
                weights=widths,
            )
        )
    return items


def _market(message, view):
    items = _insight(message)
    title = "行业观察" if view["kind"] == "sectors" else message["title"]
    summary = title
    if view["kind"] == "market":
        s = view["stats"]
        items.extend(
            [
                _metrics(
                    ("上涨", f"{s['up']:,}", "red"),
                    ("平盘", f"{s['flat']:,}", "grey"),
                    ("下跌", f"{s['down']:,}", "green"),
                ),
                _row(
                    _div(f"成交 {s['amount'] / 1e8:,.1f} 亿"),
                    _div(f"中位数 {s['median']:+.2f}%", align="right"),
                ),
                {"tag": "hr"},
            ]
        )
        summary += f" · {s['up']} 涨 / {s['down']} 跌"
    rows = view["rows"]
    items.extend(_industry_table(rows[:5]) if rows else [_div("暂时没有可比的行业样本")])
    if len(rows) > 5:
        items.append(_panel(f"更多行业 · {len(rows) - 5} 个", _industry_table(rows[5:])))
    n = view.get("stats", {}).get("eligible")
    items.append(_note(f"00 / 60 主板筛后样本{f' {n:,} 只' if n else ''}，不代表全 A 股"))
    return _frame(
        title,
        items,
        subtitle=_stamp(view["stamp"]),
        color="blue",
        summary=summary,
        actions=_actions(message),
    )


def _source_rows(rows):
    content = []
    for source in rows[:8]:
        url = source.get("url", "")
        if not SOURCE.fullmatch(url):
            continue
        label = source.get("label") or "  ".join(
            v for v in [source.get("date", ""), source.get("section", ""), source.get("title", "")] if v
        )
        content.append(_row(_div(label[:190]), _md(f"[原文]({url})", "right"), weights=(5, 1)))
    return content


def _insight(message):
    info = message.get("insight", {})
    if not info:
        return []
    items = []
    if info.get("lead"):
        items += [_md("<text_tag color='blue'>Fable 5.2</text_tag>  **核心判断**"), _div(info["lead"])]
    if info.get("screen"):
        items.append(
            _note("程序核验  ·  " + info["screen"], color="orange" if "未" in info["screen"] else "grey")
        )
    if info.get("error"):
        items.append(_note(info["error"], color="orange"))
    details = []
    for section in info.get("sections", []):
        details += [_heading(section["name"]), _div(section["text"])]
    sources = _source_rows(info.get("sources", []))
    if sources:
        details.extend([{"tag": "hr"}, *sources])
    if details:
        if info.get("stamp"):
            details.append(_note("公开依据  ·  " + _stamp(info["stamp"])))
        label = "查看专项意见" + ("与原文" if sources else "")
        items.append(_panel(label, details))
    return items


def _research(message, r):
    stock = r.get("stock")
    title = f"{stock['name']}  ·  {stock['code']}" if stock else r["target"]
    badge = (
        "依据预览"
        if r["preview"]
        else r["title"]
        if len(r["sections"]) == 1
        else "综合研判"
        if len(r["sections"]) == 6
        else "联合研判"
    )
    if not r.get("model") and not r["preview"]:
        badge = "本地依据"
    items = [_quote_line(stock)] if stock else []
    if stock and stock.get("asof") and stock["asof"] not in r["stamp"]:
        items.append(_note("个股报价  ·  " + _stamp(stock["asof"])))
    if r.get("direction"):
        items.append(_note("筛选方向  ·  " + r["direction"]))
    if r["preview"]:
        items.append(_note("仅展示公开依据，未调用模型"))
    elif r.get("lead"):
        items += [_md("<text_tag color='blue'>Fable 5.2</text_tag>  **总控判断**"), _div(r["lead"])]
    if r.get("error") and not r["preview"]:
        items.append(_note(r["error"], color="orange"))
    screen = next((line for s in r["sections"] for line in s["facts"] if line.startswith("程序核验")), "")
    if screen:
        items.append(_div(screen, color="orange" if "未" in screen or "不足" in screen else "blue"))
    risk = next((s["text"] for s in r["sections"] if s["name"] == "风险管理"), "")
    if risk and len(r["sections"]) > 1:
        items += [_md("<text_tag color='orange'>风险</text_tag>"), _div(risk)]
    for s in r["sections"]:
        note = [_div(s["text"])] if s.get("text") and (s["text"] != risk or len(r["sections"]) == 1) else []
        evidence = [
            item
            for v in s["facts"]
            if v != screen
            for item in _prose(v, size="normal", color="grey" if note else "")
        ]
        if len(r["sections"]) == 1:
            items += note
            if evidence:
                items += evidence if r["preview"] else [_panel("查看公开依据", evidence)]
        elif r["preview"] or not r.get("model"):
            items += [_heading(s["name"]), *evidence]
        elif r.get("short") and note:
            items += [_row(_heading(s["name"]), note, weights=(2, 5))]
        elif note or evidence:
            items.append(_panel(s["name"] + ("  ·  依据" if not note else ""), note + evidence))
    links = _source_rows(r.get("sources", []))
    if links:
        items.append(_panel("核对原文  ·  公告与监管", links))
    if r.get("local"):
        items += [_heading("本机补充"), *[_div(value) for value in r["local"]]]
    if "快照已更新" in r.get("notice", ""):
        items.append(_note("快照已更新，本次仍以发起时的资料为准", color="orange"))
    items.append(_note("仅供研究。按所列时间核对，筛选以程序结果为准。"))
    return _frame(
        title,
        items,
        subtitle=_stamp(r["stamp"]),
        color="indigo" if r["preview"] or r.get("model") else "orange",
        badge=badge,
        summary=title + " · " + (r.get("lead") or badge),
        actions=_actions(message),
    )


def _menu(message, view):
    if not view["ready"]:
        return _frame("股探研判", [_div(view["detail"])], color="orange", actions=_actions(message))
    code = view.get("code", "")
    suffix = " " + code if code else ""
    pairs = (("市场分析", "热点研究"), ("选股分析", "情报研究"), ("风险管理", "复盘研究"))
    items = [
        _div("六个专项分别分析，总控汇总共识、分歧和待核实的条件。"),
        _button("总控综合", "研判 综合" + suffix, "primary_filled", "medium"),
    ]
    for pair in pairs:
        items.append(_row(*[_button(name, "研判 " + name + suffix) for name in pair]))
    items += [
        {"tag": "hr"},
        _row(
            _button("预览依据", "研判预览" + suffix, "primary_text"),
            _button("股探状态", "股探状态", "primary_text"),
        ),
    ]
    return _frame(
        "股探研判  ·  " + (code or "主板市场"),
        items,
        badge=view["mode"],
        color="indigo",
        subtitle="Fable 5.2",
    )


def _status(message, view):
    items = [
        _metrics(
            (
                "飞书单聊",
                "在线" if view["connected"] else "未连接",
                "blue" if view["connected"] else "orange",
            ),
            ("主动推送", "开启" if view["push"] else "关闭", ""),
            ("模型请求", f"{view['requests']:,}", ""),
        ),
        _heading("Fable 5.2"),
        _div(view["model"]),
    ]
    if view["receipt"]:
        items.extend(_prose(view["receipt"].strip()))
    items.append(_note("统计从本次启动开始。SkyProduction 额度以服务商账单为准。"))
    return _frame(
        "股探  ·  服务状态",
        items,
        subtitle=_stamp(view["stamp"]),
        badge=view["mode"],
        actions=_actions(message),
    )


def _help(message, view):
    label = "股探  ·  使用指南" if "指南" in message["title"] else "试试这样问"
    items = [
        _div("直接发股票名称或代码，也可以问「明天哪些票值得关注」。"),
        _row(
            _button("主板概览", "市场", "primary"),
            _button("行业排行", "板块"),
            _button("观察名单", "观察名单"),
        ),
        _row(_button("强势回踩", "回踩"), _button("热点追强", "追强"), _button("收盘复盘", "复盘")),
        _panel(
            "个股、财报和历史",
            [_div("分析 平安银行\n情景 000001\n公告 600000\n财报 600000\n回测 000001\n回放 000001 追强 5")],
        ),
        _panel(
            "自选、持仓和到价提醒",
            [
                _div(
                    "关注 000001\n提醒 000001 ≥ 15.60\n核验 000001\n持仓 000001 12.35 2000\n日志 000001 观察板块能否延续"
                ),
                _note("持仓指令会覆盖本机记录的成本和股数。仅记录，不下单。"),
            ],
        ),
        _panel(
            "模拟与研判",
            [
                _div("模拟 10 9.8 10.4 2000\n按观察价、失效价、目标价、股数测算。"),
                _div(
                    "研判 000001\n研判 热点\n研判 复盘 000001\n研判预览 000001\n报价 000001\n只看数据 市场"
                ),
            ],
        ),
        _note("输入「只看数据」加查询内容可直接查看原始数据。"),
    ]
    return _frame(
        label,
        items,
        subtitle="沪深主板  ·  00 / 60",
        actions=[("查看自选", "自选"), ("研判菜单", "研判菜单"), ("服务状态", "股探状态")],
    )


def _quote(message, view):
    q = view["stock"]
    content = [_quote_line(q)]
    if view["kind"] in ("price", "quote"):
        content.append(_note(f"日低  {q['low']:.2f}      ·      日高  {q['high']:.2f}", "center"))
    content += _insight(message)
    if view["kind"] == "quote":
        content += [_heading("量价与形态"), _div(view["summary"])]
        for label, key in [("观察条件", "watch"), ("失效条件", "invalid")]:
            if view[key]:
                content += [_heading(label), _div(view[key], color="orange" if key == "invalid" else "")]
        content.append(_note("前复权参考  ·  " + (view["through"] or "缺少日线")))
        if view["warning"]:
            content.append(_note(view["warning"], color="orange"))
    elif view["kind"] == "scenarios":
        content += [_heading("观察情景")]
        plan = []
        for v in view["notes"]:
            if plan or v.startswith(("按已存计划", "可用「模拟")):
                plan.append(_div(v))
            elif v.startswith(("走强", "回踩", "转弱")):
                content.append(_row(_heading(v[:2]), _div(v[2:].strip(" ·")), weights=(1, 5)))
            else:
                content.append(_note(v))
        if plan:
            content.append(_panel("本机计划测算", plan))
    title = q["name"] + "  ·  " + q["code"]
    return _frame(
        title,
        content,
        subtitle=_stamp(view["stamp"] + " · " + q["asof"]),
        badge=q.get("sector", ""),
        summary=f"{title} · {q['price']:.2f} 元  {q['pct']:+.2f}%",
        actions=_actions(message),
    )


def _alert(message, view):
    q = view["stock"]
    if view["kind"] == "threshold":
        condition = ("≤ " if view["under"] else "≥ ") + f"{view['level']:g}"
        items = [
            _metrics(("报价 / 元", f"{q['price']:.2f}", ""), ("提醒条件", condition, "orange")),
            _note("报价已触发条件。仅当日有效，请重新核验。"),
        ]
        color = "red" if view["under"] else "blue"
        badge = view["label"]
    else:
        items = [_quote_line(q), _div(q["reason"]), _div(q["invalid"], color="orange")]
        color = "turquoise"
        badge = message["title"]
    title = q["name"] + "  ·  " + q["code"]
    return _frame(
        title,
        items,
        subtitle=_stamp(q["asof"]),
        badge=badge,
        color=color,
        summary=f"{title}  {badge} · {q['price']:.2f} 元",
        actions=_actions(message),
    )


def _quotes(message, view):
    rows = view["rows"]
    indices = view["kind"] == "indices"
    title = "指数快照" if indices else view["title"]
    items = _insight(message)
    if not rows:
        items.append(_div(message["body"]))
    for q in rows[:6]:
        label = _heading(q["name"]) if indices else _ticker(q, "分析 " + q["code"])
        if q.get("price") is None:
            items.append(_row(label, _note("缺少报价", "right"), weights=(2, 3)))
            continue
        mid = [_heading(f"{q['price']:,.2f}", "right")]
        if indices:
            mid.append(_note(_stamp(q["asof"])[11:], "right"))
        elif "pnl" in q:
            mid.append(_note(f"浮盈亏 {q['pnl']:+,.2f}", "right", _ink(q["pnl"])))
        elif "amount" in q:
            mid.append(_note(f"成交 {q['amount'] / 1e8:,.2f} 亿", "right"))
        items.append(_row(label, mid, _pct(q["pct"]), weights=(4, 5, 3)))
    if len(rows) > 6:
        rest = []
        for q in rows[6:]:
            line = f"{q['name']}  {q['code']}"
            if q.get("price") is None:
                line += "  ·  缺少报价"
            else:
                line += f"    {q['price']:.2f} 元    {q['pct']:+.2f}%"
                if "pnl" in q:
                    line += f"\n浮盈亏 {q['pnl']:+,.2f} 元"
                elif "amount" in q:
                    line += f"    成交 {q['amount'] / 1e8:.2f} 亿"
            rest.append(_div(line))
        items.append(_panel(f"其余 {len(rows) - 6} 只", rest))
    if view.get("total", 0) > len(rows):
        items.append(_note(f"共 {view['total']} 只，此处显示前 {len(rows)} 只。"))
    return _frame(
        title,
        items,
        subtitle=_stamp(view["stamp"]),
        badge=f"{len(rows)} 只" if rows and not indices else "",
        actions=_actions(message),
    )


def _sources(message, view):
    items = _insight(message)
    if view["warning"]:
        items.append(_note(view["warning"], color="orange"))
    if not view["sources"]:
        items.append(_div("暂时没有可核对的标题，不能排除风险。"))
    for row in view["sources"][:8]:
        if not SOURCE.fullmatch(row.get("url", "")):
            items.append(_div(f"{row.get('date', '')}  {row.get('title', '')}"))
            continue
        date = "  ·  ".join(v for v in [row.get("date"), row.get("section"), row.get("flag")] if v)
        items += [
            _div(row["title"]),
            _row(_note(date), _md(f"[查看原文]({row['url']})", "right", "notation"), weights=(4, 2)),
        ]
    if view["sources"]:
        items.append(_note("以上为公开标题，请以原文和披露时间为准。"))
    return _frame(
        message["title"],
        items,
        subtitle=_stamp(view.get("stamp")),
        color="orange" if message["color"] == "orange" else "indigo",
        actions=_actions(message),
    )


def _fundamentals(message, view):
    def money(n):
        return "—" if n is None else f"{n / 1e8:,.2f}"

    items = _insight(message)
    if view["warning"]:
        items.append(_note(view["warning"], color="orange"))
    if view["reports"]:
        items.append(
            _row(
                _note("报告期"), _note("营收 / 亿", "right"), _note("净利 / 亿", "right"), weights=(4, 3, 3)
            )
        )
    for r in view["reports"]:
        label = [_div(r["date"])]
        if r.get("disclosed"):
            label.append(_note("披露 " + r["disclosed"]))
        items.append(
            _row(
                label,
                _div(money(r["revenue"]), align="right"),
                _div(money(r["profit"]), align="right"),
                weights=(4, 3, 3),
            )
        )
    items.append(_note("年初至报告期末的累计口径，净利为归母净利润。"))
    return _frame(
        message["title"],
        items,
        actions=[("查看公告", "公告 " + view["code"]), ("个股分析", "分析 " + view["code"])],
    )


def _samples(message, view):
    rows = view["rows"]
    items = _insight(message)
    if view["warning"]:
        items.append(_note(view["warning"], color="orange"))
    if not rows:
        items.append(_div("暂无足够样本"))
    for kind, name in (("strong", "追强"), ("pullback", "回踩")):
        selected = [r for r in rows if r["kind"] == kind]
        if not selected:
            continue
        items += [
            _heading(name),
            _row(_note("周期 / 样本"), _note("上涨占比", "center"), _note("中位涨跌", "right")),
        ]
        for r in selected:
            items.append(
                _row(
                    _div(f"{r['days']} 日  /  {r['n']} 例"),
                    _div(f"{r['win']}%", align="center"),
                    _pct(r["median"]),
                )
            )
    items.append(_note("以信号日到未来收盘的变化计算。未模拟成交、成本或板块条件。历史不代表未来。"))
    return _frame(
        message["title"],
        items,
        color="indigo",
        actions=[("复盘研究", "研判 复盘 " + view["code"]), ("查看分析", "分析 " + view["code"])],
    )


def _portfolio(message, view):
    items = []
    if view.get("count"):
        items += [_note(f"本机记录 {view['count']} 只  ·  需检查 {view['issue_count']} 只")]
        items += [_div(v) for v in view["metrics"]]
        if view["issues"]:
            items.append(_panel("查看逐项提示", [_div(v) for v in view["issues"]]))
        items.append(_note("静态测算未覆盖全部公告与流动性风险。"))
    else:
        items += [_div(message["body"])]
    if message.get("insight"):
        items += [{"tag": "hr"}, _heading("主板公开风险"), *_insight(message)]
    return _frame(
        message["title"], items, subtitle=_stamp(view["stamp"]), color="orange", actions=_actions(message)
    )


def _simple(message, view):
    title = str(message.get("title") or "股探")
    body = str(message.get("body") or "暂无内容").strip() or "暂无内容"
    color = message.get("color")
    if len(body) > 4000:
        body = body[:3990] + "…（已截断）"
    return _frame(
        title,
        [*_insight(message), *_prose(body)],
        color=color if color in ("blue", "green", "red", "orange") else "blue",
        actions=_actions(message),
    )


_LAYOUTS = {
    "picks": _picks,
    "market": _market,
    "sectors": _market,
    "quote": _quote,
    "scenarios": _quote,
    "price": _quote,
    "quotes": _quotes,
    "indices": _quotes,
    "portfolio": _portfolio,
    "threshold": _alert,
    "signal": _alert,
    "sources": _sources,
    "samples": _samples,
    "fundamentals": _fundamentals,
    "status": _status,
    "help": _help,
    "menu": _menu,
}


def render(message):
    """Render the original data and local callbacks, with plain card fallbacks for old events."""
    view = message.get("layout") or {}
    try:
        value = (
            _research(message, message["research"])
            if "research" in message
            else _LAYOUTS.get(view.get("kind"), _simple)(message, view)
        )
        payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(payload.encode()) <= MAX_BYTES and payload.count('"tag":') <= 200:
            return value
    except (ValueError, TypeError, AttributeError, IndexError, KeyError, OverflowError):
        pass
    # Keep the fallback small even for a long notebook and preserve all original alert buttons.
    info = message.get("insight") or {}
    body = "\n\n".join(s for s in [info.get("lead"), info.get("error"), message.get("body")] if s)
    return _simple({**message, "body": body, "insight": None}, {})
