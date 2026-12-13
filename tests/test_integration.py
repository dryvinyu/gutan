"""Check integrated workflows with a real historical seed, never network or send a message."""

from datetime import datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine import Engine


class SeedTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, GUTAN_OFFLINE="1"):
            self.e = Engine(Path(tmp.name))
        self.addCleanup(self.e.store.db.close)

    def test_ribbon_is_separate(self):
        state = self.e.state()
        self.assertEqual(4, len(state["indices"]))
        self.assertTrue(all(i["asof"][:10] == state["meta"]["asof"][:10] for i in state["indices"]))
        self.assertIn("上证指数", self.e.handle("指数")["body"])
        self.assertIn("平安银行", self.e.handle("分析 000001")["title"])
        self.assertFalse(set(self.e.rows) & {i["code"] for i in state["indices"]})

    def test_previous_session(self):
        self.assertTrue(self.e.morning_ready(datetime(2026, 12, 14, 8, 30)))
        self.assertFalse(self.e.morning_ready(datetime(2026, 12, 15, 8, 30)))
        self.e.meta["partial"] = True
        self.assertFalse(self.e.morning_ready(datetime(2026, 12, 14, 8, 30)))

    def test_price_plan_and_risk(self):
        self.e.store.upsert(
            {
                "code": "000001",
                "name": "平安银行",
                "entry": 10,
                "target": 12,
                "stop": 9,
                "cost": 10,
                "shares": 100,
            }
        )
        self.assertIn("2.00 倍", self.e.handle("情景 000001")["body"])
        self.assertIn("100.0%", self.e.handle("风险")["body"])
        self.assertIn("3%", self.e.handle("我的持仓风险")["body"])

    def test_historical_replay(self):
        r = self.e.replay("000001", "pullback", "5", "5", "5")
        self.assertGreater(r["n"], 0)
        self.assertEqual(len(r["trades"]), r["n"])
        self.assertIn("回放", self.e.handle("回放 000001 回踩 5")["title"])
        self.assertIn("无可完整回放", self.e.handle("回放 000001 追强 5")["body"])
        with self.assertRaises(ValueError):
            self.e.replay("000001", "strong", 1.5)
        self.assertFalse(self.e.store.book())

    def test_model_explicit_and_offline(self):
        with patch("local_model.explain") as explain:
            self.e.handle("研判 000001")
            self.e.handle("情景 000001")
            self.e.handle("分析 000001")
            explain.assert_not_called()
