"""Private-chat workflows against a temporary notebook, with no Feishu or quote connections."""

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import engine
from storage import Store, fresh


class ConversationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = json.loads((Path(__file__).resolve().parents[1] / "data/seed.json").read_text("utf-8"))
        cls.seed["rows"] = [r for r in cls.seed["rows"] if r["code"] in ("000001", "600000", "600519")]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (
            patch.dict(os.environ, GUTAN_OFFLINE="1", GUTAN_FEISHU_ENABLED="0", GUTAN_MODEL=""),
            patch.object(engine, "ROOT", Path(tmp.name)),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.e = engine.Engine(tmp.name, self.seed)
        self.addCleanup(self.e.store.db.close)
        self.ask = self.e.handle
        self.book = self.e.store.book

    def test_read_only_menu_analysis_and_comparison(self):
        menu = self.ask("帮助")
        self.assertIn("市场", [item["text"] for item in menu["actions"]])
        market = self.ask("市场")
        self.assertIn(self.seed["asof"], market["body"])
        stock = self.ask("分析 平安银行")
        self.assertIn("000001", stock["title"])
        self.assertIn("核验 000001", [a["text"] for a in stock["actions"]])
        compared = self.ask("对比 000001 和 600000")
        self.assertIn("平安银行", compared["body"])
        self.assertIn("浦发银行", compared["body"])
        self.assertFalse(self.book())
        self.assertFalse(self.e.store.journal())

    def test_watchlist_alerts_and_position_merge(self):
        self.ask("关注 平安银行")
        self.ask("提醒 000001 >= 15.60")
        self.ask("提醒 000001 ≤ 9.40")
        self.ask("持仓 000001 10.25 1200")
        self.ask("关注 600000")
        pos = self.book()["000001"]
        self.assertEqual((pos["above"], pos["below"], pos["cost"], pos["shares"]), (15.6, 9.4, 10.25, 1200))
        self.assertIn("600000", self.ask("自选")["body"])
        held = self.ask("持仓")["body"]
        self.assertNotIn("600000", held)
        self.assertIn("浮盈亏", held)
        profit = (self.e.rows["000001"]["price"] - 10.25) * 1200
        self.assertIn(f"{profit:+,.2f}", held)

    def test_invalid_changes_leave_existing_data_intact(self):
        self.ask("持仓 000001 10 300")
        self.ask("提醒 000001 ≥ 11")
        old = self.book()
        for invalid in (
            "提醒 000001 ≤ 12",
            "持仓 000001 8 0",
            "提醒 000001 >= 0",
            "关注 300001",
            "持仓 600000 0 200",
            "关注 600000 000001",
        ):
            self.ask(invalid)
            self.assertEqual(self.book(), old, invalid)

    def test_journal_price_and_notebook_survive_reopen(self):
        self.ask("关注 000001")
        self.ask("日志 000001 复盘，明天检查量能")
        reopened = Store(self.e.home / "gutan.sqlite3")
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.book(), self.book())
        (note,) = reopened.journal()
        self.assertEqual((note["code"], note["note"]), ("000001", "复盘，明天检查量能"))
        self.assertEqual(note["price"], self.e.rows["000001"]["price"])

    def test_offline_never_calls_model_or_announcements(self):
        with patch("local_model.explain") as model, patch.object(engine, "fetch_notices") as notices:
            self.assertIn("离线", self.ask("研判 000001 是否满足条件")["body"])
            self.assertIn("不可用", self.ask("公告 000001")["body"])
            model.assert_not_called()
            notices.assert_not_called()

    def test_expired_and_offline_recheck_never_confirm(self):
        with (
            patch.object(engine, "now", return_value=datetime(2026, 12, 14, 10, 0)),
            patch.object(engine.market, "quotes") as quotes,
        ):
            self.assertIn("过期", self.ask("核验 000001 above 10 2026-12-11")["title"])
            self.assertIn("无法确认", self.ask("核验 000001")["title"])
            quotes.assert_not_called()

    def test_manual_scenario_is_stateless(self):
        self.assertIn("权益未设置", self.ask("模拟 10 9.8 10.4 2000")["body"])
        self.e.store.configure({"capital": 200000})
        card = self.ask("模拟 10 9.8 10.4 2000")
        for value in ("400.00", "800.00", "2.00 倍", "10.0%"):
            self.assertIn(value, card["body"])
        self.assertEqual(self.ask("模拟 10 10 11 2000")["color"], "orange")
        self.assertFalse(self.book())

    def test_stale_future_halted_and_lunch_quotes_do_not_trigger(self):
        at = datetime(2026, 12, 14, 10, 0)
        q = {**self.e.rows["000001"], "asof": "2026-12-14 09:57:00", "price": 12}
        self.assertTrue(fresh(q, at))
        self.ask("提醒 000001 ≥ 11")
        for fields in (
            {"asof": "2026-12-14 09:56:59"},
            {"asof": "2026-12-14 10:00:01"},
            {"suspended": True},
            {"amount": 0},
            {"open": 0},
        ):
            self.assertEqual(self.e.evaluate([{**q, **fields}], at), 0)
        self.assertFalse(fresh({**q, "asof": "2026-12-14 11:30:00"}, datetime(2026, 12, 14, 11, 30)))
        self.assertFalse(self.e.store.events())
        self.assertEqual(self.e.evaluate([q, q], at), 1)
        self.e.evaluate([q], at)
        (item,) = self.e.store.events()
        self.assertIn("核验 000001 above", item["content"]["actions"][0]["text"])
        self.assertEqual(item["delivery"], "仅本地")

    def test_fresh_matching_retry_reuses_token_without_exposing_it_in_history(self):
        self.e.bot = Mock()
        self.e.bot.status.return_value = {"connected": True}
        self.e.bot.send.side_effect = [False, True]
        self.e.store.configure({"push": True})
        message = engine.card("测试", "报价")
        for observed in ("09:45:00", "09:45:00", "09:44:00", "09:46:00", "09:47:00"):
            self.e.publish("test-alert", message, observed="2026-12-14 " + observed)
        calls = self.e.bot.send.call_args_list
        self.assertEqual(len(calls), 2)
        token = calls[0].args[0]["_dedup"]
        self.assertRegex(token, r"^[0-9a-f]{32}$")
        self.assertEqual(calls[1].args[0]["_dedup"], token)
        (row,) = self.e.store.events()
        self.assertEqual(row["delivery"], "飞书已提交")
        self.assertNotIn("_dedup", row["content"])


if __name__ == "__main__":
    unittest.main()
