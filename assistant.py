"""Deterministic private-chat tools. Only explicit commands modify the user's notebook."""

import re
from engine import LABELS, card, pick_fields, snapshot_fields
from strategy import simulate

MENU = [
    ("盘面概览", "市场"),
    ("热点追强", "追强"),
    ("强势回踩", "回踩"),
    ("持仓情况", "持仓"),
    ("研判菜单", "研判菜单"),
]
HELP = """行情与选股
市场 · 板块 · 追强 · 回踩 · 观察名单 · 复盘
输入代码或名称，如「分析 平安银行」「公告 600000」「回测 000001」
情景 000001 · 风险 · 财报 000001 · 回放 000001 追强 5
按行业查询，如「银行板块」「银行 回踩」
也可以直接问「下个交易日哪些票值得关注」，按已有快照查看观察条件。
自选和条件（示例）
关注 000001
提醒 000001 ≥ 15.60
提醒 000001 ≤ 10.20
核验 000001
持仓 000001 12.35 2000 （覆盖成本与股数）
日志 000001 观察板块能否延续
模拟 10 9.8 10.4 2000 （观察价 失效价 目标价 股数）
研判菜单 · 股探状态 · 监管动态 · 研判预览 000001
研判 000001 · 研判 热点 · 研判 复盘 000001
智能解读开启时，直接问问题即可。输入「研判 000001」汇总六个专项。
「报价 000001」「只看数据 市场」直接看数据，跳过 AI 解读。
「本地研判 000001」仅使用已配置的本地模型。
输入「自选」或「持仓」查看记录。仅提供信息和本地记录，不下单。"""


def watch_question(text):
    """Map conversational shortlist requests to observations, never to orders."""
    return bool(
        re.search(
            r"(?:买入?|看好|盯住?|关注|观察|留意|跟踪|选|推荐|值得看|可以看)(?:一下|点|的|几只)?(?:哪[些支只个几一]|那些|什么|啥)"
            r"|(?:哪些|那些|哪几[支只个]|哪[只支个]|什么|有没有|有啥).{0,10}(?:值得关注|可关注|可以买|能买|值得看|可买|适合观察|值得留意|能看|可以关注|值得跟踪)"
            r"|(?:选|筛|推荐|找|挑)(?:一?下|出)?[几两三一二五\d][只支个]?(?:主板|股票|票|股)"
            r"|(?:下个交易日|下周|明天|周[一二三四五]|开盘)(?:重点)?(?:看|盯|关注|留意)(?:什么|哪|啥|的票|的股票)"
            r"|(?:有什么|有没有|有啥|推荐|选几只|挑几只).{0,6}(?:好票|股票|标的|潜力股|强势股|主板票|观察股)",
            re.sub(r"\s+", "", text),
        )
    )


def _stock(e, code):
    r = e.row(code, True)
    h = e.detail(code)
    s = h["study"]
    text = (
        f"{r['price']:.2f} 元  {r['pct']:+.2f}%  ·  {r.get('sector', '未知')}\n"
        f"报价 {r.get('asof') or e.meta['asof']} · {e.session()}\n"
        f"日低 {r['low']:.2f}  日高 {r['high']:.2f}  成交 {r['amount'] / 1e8:.2f} 亿\n\n"
        f"{s['summary']}\n{s['watch']}\n{s['invalid']}\n"
        f"前复权参考截至 {s['through'] or '缺少日线'}\n{h['warning']}"
    )
    return card(
        f"{r['name']} · {code}",
        text.strip(),
        [
            ("核验现价", "核验 " + code),
            ("公告", "公告 " + code),
            ("历史统计", "回测 " + code),
            ("研判菜单", "研判菜单 " + code),
            ("加入自选", "关注 " + code),
        ],
        layout={
            "kind": "quote",
            "stock": snapshot_fields(r),
            "stamp": e.session(),
            "summary": s["summary"],
            "watch": s["watch"],
            "invalid": s["invalid"],
            "through": s["through"],
            "warning": h["warning"],
        },
    )


def answer(e, text):
    compact = re.sub(r"\s+", "", text)
    if not compact or compact in ("你好", "帮助", "指令", "菜单", "功能", "help", "开始"):
        return card("股探 · 使用指南", HELP, MENU, layout={"kind": "help"})
    if (
        text.startswith("研判")
        or compact.startswith("预览研判")
        or text in ("模型状态", "股探状态", "监管动态", "监管要闻", "政策解读")
    ):
        from research import answer as research_answer

        return research_answer(e, text)
    at = e.meta["asof"]
    stamp = f"{e.session()} · {at or '无快照'}"
    stats = e.analysis["stats"]
    rows = e.rows
    sectors = e.analysis["sectors"]
    codes = list(dict.fromkeys(re.findall(r"(?<![\d.])(?:00|60)\d{4}(?!\d)", text)))
    if not codes:
        codes = [c for c, r in rows.items() if r["name"] in compact and len(r["name"]) >= 3]
    c = codes[0] if codes else ""
    if text.startswith("本地研判"):
        if e.network_off:
            raise ValueError("离线测试模式不调用模型")
        from local_model import explain

        data = _stock(e, c) if c else answer(e, "市场")
        report = explain(text[2:242], data["title"] + "\n" + data["body"])
        return card(
            "本地模型解读 · 需核实",
            report[:1300] + "\n\n依据\n" + data["body"],
            [(a["label"], a["text"]) for a in data["actions"]],
        )
    if text.startswith("模拟 "):
        values = text.split()[1:]
        if len(values) != 4:
            raise ValueError("格式示例　模拟 10 9.8 10.4 2000")
        v = simulate(*values, capital=e.store.settings()["capital"])
        weight = f"占权益 {v['weight']}%" if v["weight"] is not None else "权益未设置"
        return card(
            "静态情景测算",
            f"投入 {v['outlay']:,.2f} 元 · {weight}\n"
            f"下行情景 −{v['loss']:,.2f} 元\n上行情景 +{v['gain']:,.2f} 元\n"
            f"收益 / 风险 {v['ratio']:.2f} 倍\n{'，'.join(v['warnings'])}\n"
            "不含费用、滑点及隔夜跳空，实际损失可能更大",
        )
    if c and len(codes) == 1:
        if text.startswith("核验"):
            bits = text.split()
            if len(bits) == 5 and bits[1] == c:
                return e.recheck(c, bits[2], float(bits[3]), bits[4])
            return e.recheck(c)
        r = e.row(c, True)
        label = f"{r['name']} {c}"
        d = {"code": c, "name": r["name"]}
        if re.fullmatch(
            r"(?:查一下|查|看看|看下)?(?:报价|现价|价格|股价|行情)?(?:"
            + c
            + "|"
            + re.escape(r["name"])
            + r")(?:的)?(?:报价|现价|价格|股价|多少钱|行情|现在多少钱|现在什么价|现在价格)?[？?]?",
            compact,
        ) and re.search("报价|现价|价格|股价|多少钱|行情|什么价", compact):
            return card(
                label,
                f"{r['price']:.2f} 元  {r['pct']:+.2f}%  ·  {r['asof']}  ·  {e.session()}\n"
                f"日低 {r['low']:.2f}  日高 {r['high']:.2f}  成交 {r['amount'] / 1e8:.2f} 亿",
                [("核验报价", "核验 " + c), ("查看分析", "分析 " + c)],
                layout={"kind": "price", "stock": snapshot_fields(r), "stamp": e.session()},
            )
        if re.fullmatch(r"(关注|加入自选|盯住)(" + c + "|" + re.escape(r["name"]) + ")", compact):
            e.store.upsert(d)
            return card(
                "已加入自选",
                label + "\n可设置价格提醒，例如「提醒 " + c + " ≥ 15.60」",
                [("查看自选", "自选")],
            )
        if text.startswith("提醒"):
            match = re.fullmatch(
                r"提醒" + c + r"(>=|<=|≥|≤|高于等于|低于等于|到达)(\d+(?:\.\d+)?)元?", compact
            )
            if not match:
                raise ValueError("格式示例　提醒 000001 ≥ 15.60")
            key = "below" if match[1] in ("<=", "≤", "低于等于") else "above"
            e.store.upsert({**d, key: match[2]})
            return card(
                "已保存到价提醒",
                f"{label} {'≥' if key == 'above' else '≤'} {match[2]} 元\n"
                "有新鲜报价时每天首次满足触发。请在网页设置中检查飞书推送状态。",
            )
        m = re.fullmatch(r"持仓\s+" + c + r"\s+(\d+(?:\.\d+)?)\s+(\d+)", text)
        if m:
            e.store.upsert({**d, "cost": m[1], "shares": m[2]})
            return card("持仓记录已更新", f"{label} · 成本 {m[1]} 元 · {m[2]} 股\n仅修改你的本地记录")
        if text.startswith("日志 " + c + " "):
            e.store.log(c, text[10:], r["price"])
            return card("已写入复盘日志", label)
        if "回放" in text:
            match = re.fullmatch(r"回放\s+" + c + r"\s+(追强|回踩)\s+(1|3|5|10)", text)
            if not match:
                raise ValueError("格式示例　回放 000001 追强 5")
            kind = "strong" if match[1] == "追强" else "pullback"
            x = e.replay(c, kind, int(match[2]))
            line = (
                f"完成 {x['n']} 笔，正收益 {x['win']}%，累计 {x['net']:+.2f}%，最大回撤 {x['drawdown']}%"
                if x["n"]
                else "无可完整回放的样本"
            )
            return card(
                label + " · 历史回放",
                f"{x['start']} 至 {x['end']}，已跳过 {x['skipped']} 例\n"
                + line
                + f"\n仅用价格形态。信号后下一开盘进入，再过 {match[2]} 个交易日收盘退出。单边费用与滑点各按 5 个基点估算。样本有限，非真实成交。",
                layout={
                    "kind": "replay",
                    "code": c,
                    "style": kind,
                    "days": int(match[2]),
                    "metrics": {
                        key: x.get(key)
                        for key in ("start", "end", "skipped", "n", "win", "net", "drawdown")
                    },
                },
            )
        if re.search(
            "情景|计划|明天|次日|风险|能不能买|能买吗|能买入吗|值得买吗|可以买|可以入手|适合买", text
        ):
            return scenarios(e, c)
        if "财报" in text or "业绩" in text:
            obj = e.fundamentals(c)

            def money(v):
                return f"{v / 1e8:.2f} 亿" if v is not None else "缺失"

            return card(
                label + " · 累计财报",
                obj.get("error", "")
                + "\n"
                + "\n".join(
                    f"{v['date']}  营收 {money(v.get('revenue'))}  归母净利 {money(v.get('profit'))}"
                    for v in obj["items"][:6]
                )
                + "\n各期年初至报告期末，注意披露日期",
                layout={
                    "kind": "fundamentals",
                    "code": c,
                    "reports": [
                        {k: v.get(k) for k in ("date", "disclosed", "revenue", "profit")}
                        for v in obj["items"][:6]
                    ],
                    "warning": obj.get("error", ""),
                },
            )
        if "公告" in text or "新闻" in text:
            n = e.notices(c)
            items = "\n\n".join(a["date"] + " " + a["title"] + "\n" + a["url"] for a in n["items"][:5])
            return card(
                label + " · 披露公告",
                (
                    n["error"]
                    + "\n"
                    + (items or "未查到公告，不代表没有风险")
                    + "\n东方财富公告索引 · "
                    + n.get("time", "")
                ).strip(),
                layout={
                    "kind": "sources",
                    "code": c,
                    "sources": n["items"][:5],
                    "stamp": n.get("time", ""),
                    "warning": n["error"],
                },
            )
        if "回测" in text or "历史统计" in text:
            obj = e.detail(c)
            lines = [
                f"{LABELS[a['kind']]}  ·  {a['days']} 日  ·  {a['n']} 例\n"
                f"上涨占比 {a['win']}%   中位数 {a['median']:+.2f}%"
                for a in obj["backtest"]
            ]
            return card(
                label + " · 形态样本",
                ("\n".join(lines) or "暂无足够样本")
                + "\n信号收盘到未来收盘的变化，未模拟成交、成本或板块条件，历史不代表未来。",
                layout={
                    "kind": "samples",
                    "code": c,
                    "rows": obj["backtest"],
                    "warning": obj.get("warning", ""),
                },
            )
        return _stock(e, c)
    if len(codes) > 1:
        return card(
            "个股对照 · " + stamp,
            "\n".join(
                f"{rows[x]['name']} {x}  {rows[x]['pct']:+.2f}%  {rows[x]['price']:.2f}元  成交 {rows[x]['amount'] / 1e8:.2f} 亿"
                for x in codes[:8]
                if x in rows
            )
            or "未匹配到有效报价",
            layout={
                "kind": "quotes",
                "comparison": True,
                "title": "个股对照",
                "stamp": stamp,
                "rows": [snapshot_fields(rows[x]) for x in codes[:8] if x in rows],
            },
        )
    if "压力测试" in text or ("风险" in text and not re.search("市场|板块|行业|大盘|主板|盘面", text)):
        return portfolio(e)
    if "持仓" in text or "自选" in text:
        owned = "持仓" in text
        lines = []
        entries = []
        for code, v in e.store.book().items():
            if owned and not v["shares"]:
                continue
            try:
                r = e.row(code, True)
                entry = snapshot_fields(r)
                suffix = f"{r['price']:.2f} 元  {r['pct']:+.2f}%"
                if v["shares"]:
                    entry["pnl"] = (r["price"] - v["cost"]) * v["shares"]
                    suffix += f"  浮盈亏 {entry['pnl']:+,.2f} 元"
            except ValueError:
                suffix = "当前缺少报价"
                entry = {"code": code, "name": v["name"]}
            entries.append(entry)
            lines.append(f"{v['name']} {code}  {suffix}")
        return card(
            ("持仓" if owned else "自选") + " · " + stamp,
            "\n".join(lines[:24]) or "尚未记录，输入「帮助」查看示例",
            layout={
                "kind": "quotes",
                "title": "持仓" if owned else "自选",
                "stamp": stamp,
                "rows": entries[:24],
                "total": len(entries),
            },
        )
    sector = next((s for s in sorted(sectors, key=lambda x: -len(x["name"])) if s["name"] in text), None)
    if (
        not sector
        and re.search(r"[一-龥]{2,}板块", text)
        and not re.search("主线|今天|热门|哪些|热点|当前|什么|市场|最强|看看", text)
    ):
        return card(
            "未匹配到行业",
            "当前只提供行业分类，不会用全市场股票替代未匹配的题材。可输入「板块」查看行业名称。",
        )
    kind = (
        "pullback"
        if re.search("回调|回踩|低吸", text)
        else "strong"
        if re.search("追强|追涨|龙头|突破", text)
        else ""
    )
    if "指数" in text and e.indices:
        return card(
            "指数快照",
            "\n".join(f"{i['name']} {i['price']:.2f}  {i['pct']:+.2f}% · {i['asof']}" for i in e.indices),
            layout={"kind": "indices", "stamp": stamp, "rows": [snapshot_fields(i) for i in e.indices]},
        )
    shortlist = watch_question(text)
    if shortlist and re.search(r"(?<!\d)\d{6}(?!\d)", text):
        return card("请核对股票代码", "仅跟踪行情池内 00、60 开头的六位主板股票代码。", (), "orange")
    if kind or re.search("选股|候选|观察|名单|机会", text) or shortlist:
        picks = e.analysis["picks"]
        if sector:
            # Use the same industry sample but rerank the group separately.
            from strategy import analyze

            picks = analyze([r for r in rows.values() if r["sector"] == sector["name"]], at, e.histories)[
                "picks"
            ]
        picks = [p for p in picks if not kind or p["kind"] == kind]
        layout = {
            "kind": "picks",
            "stamp": stamp,
            "rows": [pick_fields(rows[p["code"]], p) for p in (picks[:5] if shortlist else picks)],
            "shortlist": shortlist,
            "sector": sector["name"] if sector else "",
            "style": kind,
        }
        if shortlist:
            intro = (
                "以下按已有快照列出观察条件，不能预测下一交易日。开盘后请核对新报价、量价和公告。"
                if e.session() != "盘中快照"
                else "以下为当前采样时点的观察条件，后续可能变化，请核对最新行情和公告。"
            )
            notes = []
            for p in picks[:5]:
                row = rows[p["code"]]
                state = "日线已核验" if p["confirmed"] else "仅初筛"
                notes.append(
                    f"{row['name']} {p['code']} · {LABELS[p['kind']]} · {state}\n"
                    f"{p['watch']}\n{p['invalid']}"
                )
            target = (sector["name"] + " " if sector else "") + {"pullback": "回踩", "strong": "追强"}.get(
                kind, "选股"
            )
            return card(
                (sector["name"] + " · " if sector else "") + "观察名单",
                stamp
                + "\n"
                + intro
                + "\n\n"
                + ("\n\n".join(notes) or "当前没有匹配的候选。")
                + "\n\n仅供研究，不构成买卖建议。点击预览可查看研判依据，不调用模型。",
                [(rows[p["code"]]["name"], "情景 " + p["code"]) for p in picks[:3]]
                + [("预览依据", "研判预览 " + target + " 风险"), ("研判菜单", "研判菜单")],
                layout=layout,
            )
        lines = []
        for p in picks:
            r = rows[p["code"]]
            lines.append(f"{r['name']} {p['code']} · {LABELS[p['kind']]}\n{p['reason']}")
        return card(
            (sector["name"] if sector else "") + LABELS.get(kind, "观察名单"),
            stamp
            + "\n\n"
            + ("\n\n".join(lines) or "当前无匹配样本")
            + "\n仅供研究，初筛尚未核实全部日线条件",
            [(rows[p["code"]]["name"], "分析 " + p["code"]) for p in picks[:4]],
            layout=layout,
        )
    if sector:
        selected = sorted(
            (r for r in rows.values() if r["sector"] == sector["name"]), key=lambda r: -r["pct"]
        )[:8]
        return card(
            sector["name"] + " · " + stamp,
            "\n".join(f"{r['name']}  {r['code']}  {r['pct']:+.2f}%" for r in selected),
            layout={
                "kind": "quotes",
                "sector": sector["name"],
                "title": sector["name"],
                "stamp": stamp,
                "rows": [snapshot_fields(r) for r in selected],
            },
        )
    if re.search("行业|板块|热点|主线|题材|轮动|领涨", text):
        return card(
            "行业观察 · " + stamp,
            "\n".join(
                f"{s['name']}  {s['pct']:+.2f}%  上涨 {s['up']}/{s['count']}  领涨 {s['leader']}"
                for s in sectors[:12]
            )
            or "行业样本不足",
            layout={"kind": "sectors", "stamp": stamp, "rows": sectors[:12]},
        )
    if (
        re.search(
            "市场|大盘|主板|复盘|今天|行情|简报|盘面|情绪|赚钱效应|走势|指数|盘前|盘中|收盘|盘后|午评|早评|明天怎么看|下周怎么看|后市怎么看",
            text,
        )
        and rows
    ):
        return card(
            "主板概览",
            f"{stamp}\n纳入 {stats['eligible']} 只 · 成交 {stats['amount'] / 1e8:,.1f} 亿\n"
            f"上涨 {stats['up']}  平盘 {stats['flat']}  下跌 {stats['down']}\n"
            f"涨跌幅中位数 {stats['median']:+.2f}%\n\n行业观察\n"
            + "\n".join(f"{s['name']}  {s['pct']:+.2f}%  上涨 {s['up']}/{s['count']}" for s in sectors[:5])
            + "\n数据来自当前主板样本，非全 A 股",
            MENU[1:],
            layout={"kind": "market", "stamp": stamp, "stats": stats, "rows": sectors[:5]},
        )
    return card("未匹配指令", HELP, MENU, layout={"kind": "help"})


def scenarios(e, code):
    detail = e.detail(code)
    r = detail["row"]
    s = detail["study"]
    p = e.store.book().get(code) or {}
    head = f"{r['name']} · 观察情景"
    text = [f"{r['asof']} · {r['price']:.2f} 元 · {e.session()}"]
    if s["count"] >= 20 and not detail["warning"] and "暂不判断" not in s["summary"]:
        high, low = s["resistance"], s["support"]
        text.extend(
            [
                f"前 20 日价格区间 {low:.2f} 至 {high:.2f} 元",
                f"走强 · 若收盘站上 {high:.2f}，再核对行业上涨家数与成交额，冲高回落不算站稳。",
                f"回踩 · 前 5 日均价 {s['ma5']:.2f}，前 10 日 {s['ma10']:.2f}。观察缩量回调后能否收复均线。",
                f"转弱 · 跌破 {low:.2f} 时，原区间支撑已失效。留意隔夜跳空和流动性。",
            ]
        )
    else:
        text.append(detail["warning"] or s["summary"])
    sector = next((x for x in e.analysis["sectors"] if x["name"] == r["sector"]), None)
    if sector:
        text.append(f"{r['sector']} · {sector['up']}/{sector['count']} 上涨，等权 {sector['pct']:+.2f}%")
    entry = p.get("entry") or p.get("cost")
    if all([entry, p.get("stop"), p.get("target"), p.get("shares")]) and p["stop"] < entry < p["target"]:
        v = simulate(entry, p["stop"], p["target"], p["shares"], e.store.settings()["capital"])
        text.extend(
            [
                f"按已存计划 {entry:g} 元 × {p['shares']} 股",
                f"若到 {p['stop']:g} 元，变动 −{v['loss']:,.2f} 元。若到 {p['target']:g} 元，变动 +{v['gain']:,.2f} 元。",
                f"收益风险比 {v['ratio']:.2f} 倍，未计交易成本及无法成交的风险。",
            ]
        )
    else:
        text.append("可用「模拟 参考价 失效价 目标价 股数」对比计划盈亏。")
    return card(
        head,
        "\n\n".join(text),
        [
            ("最新公告", "公告 " + code),
            ("财报", "财报 " + code),
            ("核验报价", "核验 " + code),
            ("预览依据", "研判预览 " + code),
            ("研判菜单", "研判菜单 " + code),
        ],
        layout={"kind": "scenarios", "stock": snapshot_fields(r), "stamp": e.session(), "notes": text[1:]},
    )


def portfolio(e):
    lines = []
    total = 0
    groups = {}
    missing = 0
    count = 0
    for c, v in e.store.book().items():
        if not v["shares"]:
            continue
        count += 1
        try:
            r = e.row(c, True)
        except ValueError:
            missing += 1
            lines.append(v["name"] + " 缺少行情，暂时无法判断")
            continue
        value = r["price"] * v["shares"]
        total += value
        groups[r["sector"]] = groups.get(r["sector"], 0) + value
        alerts = []
        if r.get("st"):
            alerts.append("风险警示")
        if not v.get("stop"):
            alerts.append("未设计划失效价")
        for k in ("stop", "below"):
            if v.get(k) and r["price"] <= v[k]:
                alerts.append(f"已到或低于 {v[k]:g}")
        if alerts:
            lines.append(r["name"] + " · " + "，".join(alerts))
    if not count:
        return card(
            "持仓风险",
            "暂无手工持仓，先在「自选持仓」中填写成本与数量。",
            layout={
                "kind": "portfolio",
                "stamp": f"{e.session()} · {e.meta['asof']}",
                "count": 0,
                "metrics": [],
                "issues": [],
                "issue_count": 0,
            },
        )
    base = [f"{e.session()} · {e.meta['asof']}"]
    if total and not missing:
        group = max(groups, key=groups.get)
        base += [
            f"最大行业占比　{group} {groups[group] / total:.1%}",
            f"若全部持仓同时下跌 3%，静态市值减少约 {total * 0.03:,.2f} 元。",
        ]
    return card(
        "持仓压力测试",
        "\n".join(base + lines[:25] + ["假设冲击仅作情景计算，未包含全部公告及流动性风险。"]),
        [("查看持仓", "持仓")],
        layout={
            "kind": "portfolio",
            "stamp": base[0],
            "count": count,
            "metrics": base[1:],
            "issues": lines[:25],
            "issue_count": len(lines),
        },
    )
