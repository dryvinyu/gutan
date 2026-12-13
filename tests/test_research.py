"""The API never sees Feishu text, journal entries, account numbers, or ledger contents."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import bot
from engine import Engine, ROOT
import fable
import research
from research_data import Closes


def model(key, body):
    assert key == "not-real-fable"
    wire = json.loads(body)
    labels = wire["system"].split("全部键依次为")[1].split("。")[0].split("、")
    obj = {name: "对照各项证据复核趋势。" if name == "总控" else "当前证据仍需核验。" for name in labels}
    return {
        "content": [{"type": "text", "text": json.dumps(obj, ensure_ascii=False)}],
        "stop_reason": "end_turn",
    }


class Analysts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = json.loads((ROOT / "data/seed.json").read_text())

    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for p in (
            patch.dict(
                os.environ,
                {
                    "GUTAN_OFFLINE": "0",
                    "GUTAN_FABLE_ENABLED": "1",
                    "GUTAN_FEISHU_ENABLED": "0",
                    "GUTAN_MODEL": "",
                    "SKYPRODUCTION_API_KEY": "not-real-fable",
                },
            ),
            patch("socket.socket.connect", side_effect=AssertionError("no network")),
            patch(
                "regulator.headlines",
                return_value=[
                    {
                        "date": "2024-03-05",
                        "section": "要闻",
                        "title": "公开要闻",
                        "url": "https://www.csrc.gov.cn/csrc/c100028/c12345/content.shtml",
                    }
                ],
            ),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.e = Engine(d.name, self.seed)
        self.addCleanup(self.e.store.db.close)
        self.e.notices = Mock(
            return_value={
                "items": [
                    {
                        "date": "2026-01-01",
                        "title": "公开公告",
                        "url": "https://data.eastmoney.com/notices/detail/000001/AN00001234.html",
                    }
                ],
                "error": "",
            }
        )
        self.e.fundamentals = Mock(
            return_value={
                "items": [{"date": "2025-12-31", "disclosed": "2026-04-01", "profit": 100000000}],
                "error": "",
            }
        )
        self.ask = self.e.handle
        provider = patch.object(fable, "_post", side_effect=model)
        self.provider = provider.start()
        self.addCleanup(provider.stop)

    def test_six_analysts_each_use_model_with_coordinator(self):
        self.assertEqual([r["model"] for r in research.status(self.e)["roles"]], [fable.MODEL] * 7)
        for role in research.SPECIALISTS:
            with self.subTest(role=role.title):
                result = self.ask("研判 " + role.title + " 000001")
                self.assertIn("Fable 5.2", result["title"], result)
                obj = result["research"]
                self.assertEqual(obj["model"], "Fable 5.2")
                self.assertTrue(obj["lead"])
                self.assertEqual(len(obj["sections"]), 1)
                self.assertEqual(obj["sections"][0]["name"], role.title)
                wire = json.loads(self.provider.call_args.args[1])
                public = json.loads(wire["messages"][0]["content"])
                self.assertEqual(list(public["公开依据"]), [role.title])
                self.assertEqual(wire["model"], fable.MODEL)
                self.assertIn(role.task, wire["system"])
                self.assertIn(research.LEAD.task, wire["system"])
        self.assertEqual(self.provider.call_count, 6)
        self.e.notices.assert_called_once()
        self.e.fundamentals.assert_called_once()

    def test_composite_uses_six_independent_inputs_then_coordinator(self):
        c = self.ask("研判 平安银行")
        self.assertIn("综合研判", c["title"])
        self.assertIn(self.e.meta["asof"], c["body"])
        self.assertEqual(
            [s["name"] for s in c["research"]["sections"]], [r.title for r in research.SPECIALISTS]
        )
        self.assertIn("前复权", c["body"])
        self.assertIn("公告标题", c["body"])
        self.assertIn("信号日", c["body"])
        self.assertEqual(len(c["research"]["sources"]), 2)
        self.assertNotIn("本地持仓", c["body"])
        self.assertLess(len(c["body"]), 4000)
        card = bot._card(c)
        elements = card["body"]["elements"]
        self.assertEqual(elements[-1]["tag"], "column_set")
        panels = [v["header"]["title"]["content"] for v in elements if v["tag"] == "collapsible_panel"]
        self.assertTrue(all(any(v.startswith(r.title) for v in panels) for r in research.SPECIALISTS))
        self.assertIn("总控判断", str(elements))
        self.assertIn("仅供研究", str(elements))
        self.assertEqual(self.e.fable.status()["requests"], 7)
        payloads = [
            json.loads(json.loads(c.args[1])["messages"][0]["content"])
            for c in self.provider.call_args_list
        ]
        self.assertEqual(len(payloads), 7)
        keys = {r.title for r in research.SPECIALISTS}
        self.assertEqual({next(iter(p["公开依据"])) for p in payloads[:6]}, keys)
        self.assertTrue(all(len(p["公开依据"]) == 1 and "专项意见" not in p for p in payloads[:6]))
        self.assertEqual(set(payloads[-1]["专项意见"]), keys)
        for p in payloads[:6]:
            self.assertEqual("方向核对" in p, "热点研究" in p["公开依据"])
        self.assertIn("方向核对", payloads[-1])
        self.assertTrue(self.ask("研判 000001")["research"]["cached"])
        self.assertEqual(self.provider.call_count, 7)

    def test_one_short_request_all_roles_no_full_news_pull(self):
        m = self.ask("研判 速览 000001")
        self.assertEqual(len(m["research"]["sections"]), 6)
        self.assertIn("Fable", m["title"])
        self.e.fundamentals.assert_not_called()
        self.provider.assert_called_once()
        wire = json.loads(self.provider.call_args.args[1])
        self.assertLess(len(wire["messages"][0]["content"]), 900)
        self.assertIn("程序核验 · 未满足当前策略筛选条件", m["body"])
        self.assertIn("剔除首位后等权", m["body"])
        self.assertEqual(wire["max_tokens"], fable.MAX_TOKENS)
        self.assertIn("十六字以内", wire["system"])

    def test_auto_selects_specialists_for_real_questions(self):
        self.assertTrue(research.status(self.e)["auto"])
        for text, role in [
            ("市场", "市场分析"),
            ("指数", "市场分析"),
            ("复盘", "复盘研究"),
            ("大盘风险", "风险管理"),
            ("回踩", "选股分析"),
            ("银行板块", "热点研究"),
            ("000001", "选股分析"),
            ("平安银行明天走势", "风险管理"),
            ("风险", "风险管理"),
            ("公告 000001", "情报研究"),
            ("财报 000001", "情报研究"),
            ("监管动态", "情报研究"),
            ("回测 000001", "复盘研究"),
            ("回放 000001 追强 5", "复盘研究"),
            ("对比 000001 600000", "市场分析"),
        ]:
            with self.subTest(text=text):
                response = self.ask(text)
                info = response["insight"]
                self.assertEqual(info["model"], "Fable 5.2")
                self.assertIn(role, [s["name"] for s in info["sections"]])
                self.assertTrue(info["lead"])
                self.assertIn("核心判断", str(bot._card(response)))
                self.assertNotIn("额度", response["body"])
        self.assertEqual(self.provider.call_count, 15)

    def test_auto_shortlists_only_use_the_actual_public_match_and_intent(self):
        for text in ("周一哪些票值得关注", "观察名单", "银行板块回踩"):
            with self.subTest(text=text):
                m = self.ask(text)
                self.assertEqual(m["layout"]["kind"], "picks")
                if not m["layout"]["rows"]:
                    self.assertNotIn("insight", m)
                    continue
                self.assertIn("lead", m["insight"])
                wire = json.loads(self.provider.call_args.args[1])
                packet = json.loads(wire["messages"][0]["content"])
                scope = packet["公开依据"]["选股分析"]
                self.assertEqual(len(scope), len(m["layout"]["rows"]))
                for q, item in zip(m["layout"]["rows"], scope):
                    self.assertIn(q["code"], item)
                    self.assertIn(q["name"], item)
                    self.assertIn("日线已核验" if q["confirmed"] else "仅初筛", item)
                if "周一" in text:
                    self.assertNotIn(text, str(wire))
                    self.assertIn("下一交易日", packet["分析重点"])

    def test_auto_never_shares_notes_private_book_or_free_text(self):
        self.e.store.configure({"capital": 153216.78})
        self.e.store.upsert(
            {
                "code": "000001",
                "name": "备注不能泄露",
                "note": "私人笔记",
                "cost": 20.75,
                "entry": 20.75,
                "stop": 12.52,
                "target": 51.62,
                "shares": 78660,
            }
        )
        self.e.store.log("000001", "隐私日志", 53.06)
        risk = self.ask("我的持仓风险")
        self.assertIn("100.0%", risk["body"])
        self.assertNotIn("000001", self.provider.call_args.args[1].decode())
        scenario = self.ask("情景 000001 私密称呼不是公开信息")
        self.assertIn("78660", scenario["body"])
        self.assertIn("lead", scenario["insight"])
        for result in (risk, scenario):
            self.assertNotIn("78660", str(result["insight"]))
        self.ask("复盘 私人笔记")
        for c in self.provider.call_args_list:
            wire = c.args[1].decode()
            for private in [
                "私密称呼",
                "备注不能泄露",
                "隐私日志",
                "私人笔记",
                "153216.78",
                "78660",
                "20.75",
                "12.52",
                "51.62",
            ]:
                self.assertNotIn(private, wire)

    def test_local_commands_never_generate_an_automatic_request(self):
        for text in (
            "报价 000001",
            "000001多少钱",
            "平安银行现价",
            "只看数据 000001",
            "只看数据 市场",
            "原始 研判 000001",
            "研判预览",
            "预览研判 000001",
            "研判菜单",
            "帮助",
            "股探状态",
            "关注 000001",
            "自选",
            "持仓 000001 10.1 100",
            "日志 000001 明天关注上证指数",
            "提醒 000001 ≥ 23.1",
            "持仓",
            "核验 000001",
            "模拟 10 9.8 10.4 2000",
            "我的持仓对比 000001 600000",
            "300001能买吗",
            "688001明天重点看哪几只",
        ):
            with self.subTest(text=text):
                self.assertNotIn("insight", self.ask(text))
        self.ask("只看数据 关注 600000")
        self.assertNotIn("600000", self.e.store.book())
        self.provider.assert_not_called()

    def test_four_briefs_independent_of_alerts_and_no_duplicate_billing(self):
        for slot, cmd, label in [
            ("08:30", "观察名单", "盘前"),
            ("11:35", "市场", "午间"),
            ("15:30", "复盘", "收盘"),
            ("20:30", "观察名单", "下个交易日"),
        ]:
            tag = "2026-12-11:" + slot
            self.e._brief(tag, label, cmd, slot)
            content = self.e.store.events()[0]["content"]
            self.assertTrue(content["insight"]["lead"])
            self.assertIn(label, self.provider.call_args.args[1].decode())
            self.assertEqual(content["title"], label)
            self.assertIn("核心判断", str(bot._card(content)))
            self.e._brief(tag, label, "板块", slot)
        self.assertEqual(self.provider.call_count, 4)
        self.assertEqual(len(self.e.store.events()), 4)
        self.e.store.configure({"briefs": False})
        self.e._brief("later", "午间", "市场", "11:35")
        self.assertEqual(len(self.e.store.events()), 4)

    def test_interpretation_failure_preserves_program_output(self):
        self.provider.side_effect = OSError("private-error-never-print")
        result = self.ask("市场")
        self.assertTrue(result["insight"]["error"])
        self.assertNotIn("private-error", str(result))
        self.assertIn("涨跌幅中位数", result["body"])
        self.assertEqual(result["layout"]["kind"], "market")
        self.e.store.configure({"ai": False})
        self.assertNotIn("insight", self.ask("市场"))
        self.provider.assert_called_once()

    def test_deep_question_no_invalid_summary_input(self):
        def partial(key, body):
            payload = json.loads(json.loads(body)["messages"][0]["content"])
            if list(payload["公开依据"]) == ["情报研究"]:
                return {
                    "content": [{"type": "text", "text": json.dumps({"情报研究": "保证盈利且立即下单"})}],
                    "stop_reason": "end_turn",
                }
            return model(key, body)

        self.provider.side_effect = partial
        result = self.ask("深度分析一下平安银行")
        info = result["insight"]
        self.assertTrue(info["deep"])
        self.assertTrue(info["lead"])
        self.assertEqual(len(info["sections"]), 5)
        self.assertIn("情报研究", info["error"])
        self.assertNotIn("保证盈利", str(result))
        last = json.loads(json.loads(self.provider.call_args.args[1])["messages"][0]["content"])
        self.assertNotIn("情报研究", last["专项意见"])
        self.assertEqual(self.provider.call_count, 7)

    def test_only_malformed_specialist_gets_a_new_format_request(self):
        seen = []

        def repair(key, body):
            msg = json.loads(body)
            packet = json.loads(msg["messages"][0]["content"])
            names = list(packet["公开依据"])
            value = model(key, body)
            value["usage"] = {"cost": 0.01, "currency": "USD"}
            if names == ["情报研究"]:
                seen.append(msg)
                if len(seen) == 1:
                    value["content"][0]["text"] = '{"情报研究":"不可复述的数字1234"}'
            return value

        self.provider.side_effect = repair
        report = self.ask("研判 000001")["research"]
        self.assertFalse(report["error"])
        self.assertEqual(len(seen), 2)
        self.assertNotIn("不可复述", str(seen))
        self.assertNotIn("不可复述", str(report))
        self.assertEqual(seen[0]["messages"], seen[1]["messages"])
        self.assertNotEqual(seen[0]["system"], seen[1]["system"])
        self.assertTrue(self.ask("研判 000001")["research"]["cached"])
        self.assertEqual(self.provider.call_count, 8)
        state = research.status(self.e)
        self.assertEqual(state["costs"], {"USD": 0.08})
        self.assertEqual(state["corrections"], 1)
        self.assertIn("情报研究", state["issue"])
        self.assertIn("已通过格式复核", self.ask("股探状态")["body"])

    def test_malformed_correction_is_bounded_and_fails_closed(self):
        self.provider.return_value = {
            "content": [{"type": "text", "text": "{}"}],
            "stop_reason": "end_turn",
        }
        self.provider.side_effect = None
        result = self.ask("市场")
        self.assertNotIn("lead", result["insight"])
        self.assertIn("角色格式不完整", result["insight"]["error"])
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(self.e.fable.status()["unpriced"], 2)
        self.assertFalse(self.e.fable.status()["busy"])

    def test_card_payload_limit_native_callbacks_and_no_external_markup(self):
        for query in (
            "帮助",
            "股探状态",
            "研判菜单 000001",
            "观察名单",
            "全面分析观察名单",
            "板块",
            "市场",
            "情景 000001",
            "研判预览 000001",
            "研判 000001",
        ):
            with self.subTest(query=query):
                result = self.ask(query)
                card = bot._card(result)
                payload = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
                self.assertEqual(card["schema"], "2.0")
                self.assertLessEqual(len(payload.encode()), 28000)
                self.assertLessEqual(payload.count('"tag":'), 200)
                self.assertFalse(card["config"]["enable_forward"])
                self.assertNotIn("每次最多", payload)
                if "名单" in query:
                    self.assertIn("逐股依据与失效条件", payload)
                    tickers = [
                        elem
                        for elem in card["body"]["elements"]
                        if elem.get("tag") == "column_set" and len(elem["columns"]) == 3
                    ]
                    self.assertEqual(len(tickers), 5)
                    for ticker in tickers:
                        name, code = ticker["columns"][0]["elements"]
                        self.assertEqual(name["tag"], "button")
                        self.assertEqual(code["text"]["text_align"], "left")
                    for row in result["layout"]["rows"]:
                        self.assertIn('"gutan":"分析 ' + row["code"] + '"', payload)
        result = self.ask("市场")
        malicious = "<at id=all></at> [URL](https://untrusted.invalid)"
        result["insight"]["lead"] = malicious
        card = bot._card(result)
        self.assertIn(
            {"tag": "div", "text": {"tag": "plain_text", "content": malicious}}, card["body"]["elements"]
        )

    def test_optional_manual_mode_and_web_or_bot_menu(self):
        self.e.store.configure({"ai": False})
        for t in (
            "市场",
            "复盘",
            "情景 000001",
            "观察名单",
            "风险",
            "回踩",
            "追强",
            "分析 000001",
            "研判",
            "研判菜单",
            "研判更多",
            "研判 帮助",
            "研判 菜单 000001",
            "研判：更多 600000",
            "研判 帮助 000001",
            "监管动态",
            "股探状态",
            "模型状态",
            "研判错误的名称",
            "日志 000001 研判 市场",
            "本地研判 000001",
        ):
            self.ask(t)
        self.provider.assert_not_called()
        a = self.ask("研判菜单 000001")
        b = self.ask("研判更多 000001")
        labels = [x["label"] for x in a["actions"] + b["actions"]]
        self.assertTrue(all(any(r.title in v for v in labels) for r in research.ROLES))
        self.assertTrue(all(x["text"].endswith("000001") for x in a["actions"] + b["actions"]))
        self.assertNotIn("额度", a["body"])
        self.provider.assert_not_called()

    def test_no_real_profile_leak_and_local_notes_not_cached(self):
        self.e.store.configure({"capital": 234567.89})
        self.e.store.upsert(
            {"code": "600000", "name": "记录秘密", "cost": 55.55, "shares": 77777, "note": "绝密备注"}
        )
        self.e.store.log("600000", "绝密日志", 34.56)
        res = self.ask("研判 风险 我的持仓，原始消息私人昵称")
        self.assertIn("本地持仓", res["body"])
        self.assertIn("记录市值", res["body"])
        self.assertFalse(res["research"]["cached"])
        self.e.store.remove("600000")
        second = self.ask("研判 风险")
        self.assertTrue(second["research"]["cached"])
        self.assertIn("没有匹配", second["body"])
        self.assertEqual(self.provider.call_count, 1)
        review = self.ask("研判 复盘 日志 原始消息私人昵称")
        self.assertIn("本地复盘", review["body"])
        self.assertEqual(self.provider.call_count, 2)
        for call in self.provider.call_args_list:
            wire = call.args[1].decode()
            for private in (
                "原始消息私人昵称",
                "234567.89",
                "55.55",
                "77777",
                "记录秘密",
                "绝密备注",
                "绝密日志",
                "600000",
                "not-real-fable",
                "open_id",
                "app_secret",
                "研判 风险 我的持仓",
            ):
                self.assertNotIn(private, wire)

    def test_unsupported_targets_no_request_or_cross_market_substitution(self):
        for t in (
            "研判 688001",
            "研判 300001",
            "研判 000001 600000",
            "研判 12345",
            "研判 未知行业板块",
            "研判 000000",
        ):
            with self.subTest(q=t):
                self.assertEqual(self.ask(t)["color"], "orange")
        self.provider.assert_not_called()

    def test_wrong_time_and_warning_no_spurious_confirmation(self):
        q = self.e.rows["000001"]
        self.e.hot["000001"] = {**q, "asof": "2026-12-12 15:00:00"}
        self.assertIn("时间不一致", self.ask("研判 风险 000001")["body"])
        self.provider.assert_not_called()
        self.e.hot.clear()
        with patch.object(self.e, "history", return_value=([], "日线不可用")):
            result = self.ask("研判 选股 000001")
            self.assertIn("形态未核验", result["body"])
            self.assertNotIn("前20日区间", result["body"])

    def test_model_unavailable_still_shows_public_evidence_no_chained_call(self):
        self.provider.side_effect = OSError("DO_NOT_LEAK")
        result = self.ask("研判 风险 000001")
        self.assertIn("本地依据", result["title"])
        self.assertNotIn("DO_NOT_LEAK", str(result))
        self.assertIn("日内振幅", result["body"])
        self.assertIsNone(result["research"]["model"])
        self.provider.assert_called_once()

    def test_no_unsupported_model_actions_or_invented_values(self):
        roles = research.ROLES[:2]
        for text in [
            "{}",
            '{"总控":"xx","市场分析":"xx","伪造":"xx"}',
            '{"总控":"xx","市场分析":"xx","总控":"xx"}',
            '{"总控":"xx","市场分析":"现在买入"}',
            '{"总控":"xx","市场分析":"立即加仓"}',
            '{"总控":"xx","市场分析":"收益百分比为99%"}',
            '{"总控":[],"市场分析":"有风险"}',
        ]:
            with self.assertRaises(fable.Unavailable):
                research._parse(text, roles)
        result = research._parse(
            "\x60\x60\x60json\n" + '{"总控":"核验","市场分析":"谨慎核实"}' + "\n\x60\x60\x60", roles
        )
        self.assertEqual(result["总控"], "核验")

    def test_no_inference_on_missing_or_offline_data(self):
        self.e.network_off = True
        self.assertIn("离线", self.ask("研判 000001")["body"])
        self.e.network_off = False
        self.e.notices.return_value = {"items": [], "error": "没有数据"}
        self.e.fundamentals.return_value = {"items": [], "error": "没有数据"}
        with patch("regulator.headlines", return_value=[]):
            self.assertIn("没有可核实", self.ask("研判 情报 000001")["body"])
        self.provider.assert_not_called()

    def test_model_cannot_upgrade_program_screen(self):
        def inaccurate(key, body):
            data = model(key, body)
            payload = json.loads(data["content"][0]["text"])
            payload["选股分析"] = "初筛待日线验证 失守短期均价即形态失效"
            data["content"][0]["text"] = json.dumps(payload)
            data["usage"] = {"cost": "0.02", "input_tokens": 19, "output_tokens": 23}
            return data

        self.provider.side_effect = inaccurate
        out = self.ask("研判 速览 000001")
        self.assertIsNone(out["research"]["model"])
        self.assertIn("筛选状态冲突", out["body"])
        self.assertNotIn("服务回执", out["body"])
        self.assertEqual(out["research"]["usage"]["output_tokens"], 23)
        self.assertIn("本次没有产生选股信号", json.loads(self.provider.call_args.args[1])["system"])
        self.assertNotIn("初筛待日线验证", str(out))
        self.assertIn("未满足当前策略筛选条件", out["body"])
        info = self.ask("股探状态")["body"]
        self.assertIn("0.02", info)
        self.assertIn("19 / 输出 23", info)
        self.assertIn("币种未返回", info)
        self.provider.assert_called_once()

    def test_stock_and_sector_direction_are_separate_from_breadth(self):
        directions = {"个股": "上涨", "行业等权": "下跌", "剔除领涨股后等权": "下跌"}
        for phrase in (
            "个股随板块小幅收升",
            "个股与行业同步上涨",
            "该股小幅收跌",
            "行业等权微涨",
            "剔除首位即转跌",
        ):
            with self.subTest(phrase=phrase), self.assertRaises(fable.FormatError):
                research._check_directions(phrase, directions)
        for phrase in (
            "个股小幅上涨，行业等权微跌。",
            "行业上涨过半，剔除首位后跌幅扩大。",
            "个股未随板块下跌",
            "若个股随板块下跌，需复核。",
            "该股涨幅弱于行业龙头",
        ):
            research._check_directions(phrase, directions)
        self.ask("平安银行")
        packet = json.loads(json.loads(self.provider.call_args.args[1])["messages"][0]["content"])
        self.assertEqual(packet["方向核对"], directions)

    def test_manual_and_automatic_lists_share_public_volume_facts(self):
        preview = self.ask("研判预览 选股")["research"]["sections"][0]["facts"]
        self.ask("周一哪些票值得关注")
        packet = json.loads(json.loads(self.provider.call_args.args[1])["messages"][0]["content"])
        self.assertEqual(packet["公开依据"]["选股分析"], preview)
        self.assertTrue(all("量比" in v and "日高" in v and "日低" in v for v in preview))
        self.assertIn("20日均线下方", self.ask("研判预览 000001")["body"])

    def test_unsupported_comparisons_are_not_published(self):
        for line in (
            "说明下跌集中于权重",
            "权重股拖累指数",
            "净利同比增速逐季收窄",
            "振幅收窄",
            "仍在区间偏上位置",
        ):
            with self.subTest(line=line), self.assertRaises(fable.FormatError):
                research._check_comparisons(line, "当前位置49.4%，区间中部")
        for line in (
            "缺少权重股数据，无法判断振幅收窄",
            "个股微升，股价位于区间中部",
            "振幅偏窄，较日高小幅回落",
        ):
            research._check_comparisons(line, "当前位置49.4%，区间中部")

    def test_screen_caveats_are_allowed(self):
        for text in (
            "未通过初筛",
            "没有满足策略条件",
            "形态未确认",
            "不符合初筛条件",
            "尚未确认突破",
            "缺乏依据，不能确认形态",
        ):
            research._check_screen(text, "no_match")
        for text in ("已通过初筛", "已入选", "突破已经成立", "信号已触发", "已通过日线核验"):
            with self.subTest(text=text), self.assertRaises(fable.Unavailable):
                research._check_screen(text, "no_match")
        research._check_screen("仅满足初筛，日线仍待核验", "preliminary")
        research._check_screen("形态已确认，仍需观察延续性", "verified")
        with self.assertRaises(fable.Unavailable):
            research._check_screen("未入选", "verified")

    def test_regular_cards_allow_disabling_auto_analysis(self):
        self.e.store.configure({"ai": False})
        for msg in ("分析 000001", "帮助", "市场", "观察名单"):
            self.assertFalse([x for x in self.ask(msg)["actions"] if x["text"].startswith("研判 ")])
        self.provider.assert_not_called()

    def test_natural_watch_questions_in_optional_manual_mode(self):
        self.e.store.configure({"ai": False})
        for question in (
            "你觉得周一可以买那些",
            "明天有哪些票值得关注？",
            "下周重点看哪几只",
            "请帮我挑三只主板票",
            "推荐一下什么股票",
            "周一能买哪些股票",
        ):
            with self.subTest(question=question):
                response = self.ask(question)
                self.assertIn("观察名单", response["title"])
                self.assertIn("核对新报价", response["body"])
                self.assertIn("仅初筛", response["body"])
                self.assertTrue(all(not a["text"].startswith("研判 ") for a in response["actions"]))
        self.assertIn("观察情景", self.ask("000001能买吗")["title"])
        self.assertEqual(self.ask("300001可以买哪些")["color"], "orange")
        self.assertFalse(self.e.store.book())
        self.assertFalse(self.e.store.journal())
        preview = self.ask("研判预览 银行板块哪些票值得关注")
        self.assertEqual(
            [s["name"] for s in preview["research"]["sections"]], ["热点研究", "选股分析", "风险管理"]
        )
        self.assertIn("银行行业样本", preview["body"])
        self.provider.assert_not_called()
        review = self.ask("研判 周一可以买那些")
        self.assertEqual([s["name"] for s in review["research"]["sections"]], ["选股分析", "风险管理"])
        self.provider.assert_called_once()
        self.assertNotIn("周一可以买那些", self.provider.call_args.args[1].decode())

    def test_preview_shows_only_public_facts_including_offline(self):
        self.e.store.upsert({"code": "000001", "name": "保密测试", "shares": 3511, "cost": 43.12})
        for t in (
            "研判预览 000001",
            "预览研判 风险 000001",
            "研判预览 市场",
            "研判预览",
            "研判 预览 000001",
            "研判 000001 预览",
            "预览 研判 000001",
        ):
            result = self.ask(t)
            self.assertTrue(result["research"]["preview"])
            self.assertIn("未调用模型", result["body"])
            self.assertFalse(result["research"]["local"])
            self.assertNotIn("保密测试", str(result))
            self.assertNotIn("3511", str(result))
        self.e.network_off = True
        self.assertIn("预览", self.ask("研判预览 市场")["title"])
        self.provider.assert_not_called()

    def test_preview_matches_public_evidence(self):
        for query in ("速览 000001", "选股 回踩", "情报 000001", "银行板块"):
            with self.subTest(query=query):
                preview = self.ask("研判预览 " + query)
                self.ask("研判 " + query)
                wire = json.loads(self.provider.call_args.args[1])
                packet = json.loads(wire["messages"][0]["content"])
                summary = preview["research"]
                self.assertEqual(packet["范围"], summary["target"])
                self.assertEqual(packet["时间"], summary["stamp"])
                self.assertEqual(packet.get("筛选方向", ""), summary["direction"])
                self.assertEqual(packet["公开依据"], {r["name"]: r["facts"] for r in summary["sections"]})
                for facts in packet["公开依据"].values():
                    for line in facts:
                        self.assertIn(line, preview["body"])
        self.assertEqual(self.provider.call_count, 4)

    def test_compound_intent_and_industry(self):
        both = self.ask("研判 000001 量价和风险")
        self.assertEqual([s["name"] for s in both["research"]["sections"]], ["选股分析", "风险管理"])
        sector = self.ask("研判 银行板块")
        self.assertIn("银行行业", sector["research"]["target"])
        self.assertEqual(len(sector["research"]["sections"]), 1)
        self.assertIn("热点研究", sector["title"])

    def test_coordinator_without_stock_does_not_select_the_industry_named_composite(self):
        for command in ("研判预览", "研判预览 综合", "研判预览 总控"):
            report = self.ask(command)["research"]
            self.assertEqual(report["target"], "00 / 60 主板样本")
            self.assertEqual(len(report["sections"]), 6)
        specific = self.ask("研判预览 综合板块")["research"]
        self.assertEqual(specific["target"], "综合行业")
        self.assertEqual([s["name"] for s in specific["sections"]], ["热点研究"])
        self.provider.assert_not_called()
        menu = bot._card(self.ask("研判菜单"))
        command = next(
            b["behaviors"][0]["value"]["gutan"] for b in menu["body"]["elements"] if b["tag"] == "button"
        )
        self.assertEqual(len(self.ask(command)["research"]["sections"]), 6)
        self.assertEqual(self.provider.call_count, 7)

    def test_closes_require_distinct_complete_days(self):
        c = Closes(self.e.home)
        meta = dict(self.e.meta, asof="2026-06-02 15:10:00", partial=True)
        c.observe(meta, self.e.analysis)
        self.assertIsNone(c.prior("2026-06-03 10:00:00"))
        c.observe({**meta, "partial": False, "asof": "2026-06-02 10:00:00"}, self.e.analysis)
        self.assertIsNone(c.prior("2026-06-03 10:00:00"))
        c.observe({**meta, "partial": False}, self.e.analysis)
        c = Closes(self.e.home)
        self.assertEqual(c.prior("2026-06-03 10:00:00")["date"], "2026-06-02")
        self.assertIsNone(c.prior("2026-06-02 18:00:00"))
        raw = (Path(self.e.home) / "close-summary.json").read_text()
        self.assertNotIn("shares", raw)
        self.assertNotIn("app_secret", raw)
        self.assertNotIn("cost", raw)
