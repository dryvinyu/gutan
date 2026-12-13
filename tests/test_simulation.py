"""模拟账本使用临时库或内存库，不碰个人账本。"""

import concurrent.futures
from pathlib import Path
import tempfile
import unittest

from simulation import Paper


DAY1 = "2026-12-10 15:00:00"
DAY2 = "2026-12-11 10:01:02"
DAY3 = "2026-12-14 10:02:03"
CODE = "600001"


def snapshot(price=10, date=DAY1, code=CODE, **override):
    quote = dict(
        name="模拟样本", code=code, asof=date, amount=100000.2, price=price, limit_up=20, limit_down=5
    )
    quote.update(override)
    return {code: quote}


def order(op="buy", qty=100, **kwargs):
    return {"op": op, "shares": qty, "code": CODE, **kwargs}


class Ledger(unittest.TestCase):
    def setUp(self):
        self.paper = Paper(":memory:")
        self.addCleanup(self.paper.close)

    def init(self, capital=5000):
        return self.paper.apply(dict(op="init", capital=capital), {}, "")

    def test_initialize_once(self):
        self.assertIsNone(self.paper.state({}, "")["capital"])
        with self.assertRaisesRegex(ValueError, "初始资金"):
            self.paper.apply(order(), snapshot(), DAY1)
        for amount in (False, 0, -1, "NaN", "inf", "1.001", None):
            with self.assertRaises(ValueError):
                self.init(amount)
        first = self.init("2500.02")
        self.assertEqual((first["equity"], first["pnl"]), (2500.02, 0))
        with self.assertRaisesRegex(ValueError, "重复"):
            self.init()
        self.assertEqual(first, self.paper.state({}, ""))

    def test_at_snapshot_t1_prices_average_cost_and_flatten(self):
        self.init()
        result = self.paper.apply(order(price=0.1, note="记录理由"), snapshot(), DAY1)
        self.assertEqual(result["cash"], 4000)
        self.assertEqual(result["positions"][0]["available"], 0)
        self.assertEqual(result["trades"][0]["price"], 10)
        self.assertEqual(result["trades"][0]["asof"], DAY1)
        self.assertEqual(result["trades"][0]["note"], "记录理由")
        with self.assertRaisesRegex(ValueError, r"T\+1"):
            self.paper.apply(order("sell"), snapshot(), DAY1)
        self.assertEqual(result, self.paper.state(snapshot(), DAY1))
        morning = self.paper.state(snapshot(12, DAY2), DAY2)
        self.assertEqual(morning["positions"][0]["available"], 100)
        self.assertEqual(morning["pnl"], 200)
        buy = self.paper.apply(order(), snapshot(12, DAY2), DAY2)
        self.assertEqual(buy["positions"][0]["available"], 100)
        self.assertEqual(buy["positions"][0]["cost"], 11)
        self.assertEqual(buy["positions"][0]["pnl"], 200)
        with self.assertRaises(ValueError):
            self.paper.apply(order("sell", 200), snapshot(12, DAY2), DAY2)
        sold = self.paper.apply(order("sell"), snapshot(12, DAY2), DAY2)
        self.assertEqual(sold["cash"], 4000)
        self.assertEqual(sold["positions"][0]["available"], 0)
        self.assertEqual(sold["positions"][0]["pnl"], 100)
        self.assertEqual(sold["pnl"], 200)
        flat = self.paper.apply(order("sell"), snapshot(9.99, DAY3), DAY3)
        self.assertEqual(flat["positions"], [])
        self.assertEqual((flat["equity"], flat["pnl"]), (4999, -1))
        self.assertEqual(flat["trades"][0]["asof"], DAY3)
        with self.assertRaisesRegex(ValueError, "倒填"):
            self.paper.apply(order(), snapshot(), DAY1)

    def test_missing_and_stale_quotes(self):
        self.init()
        self.paper.apply(order(), snapshot(), DAY1)
        for rows in (
            {},
            snapshot(12, DAY1),
            snapshot(0, DAY2),
            snapshot(12, DAY2, amount=0),
            snapshot(12, DAY2, suspended=True),
            snapshot(12, DAY2, asof="??"),
        ):
            lost = self.paper.state(rows, DAY2)
            self.assertIsNone(lost["equity"])
            self.assertIsNone(lost["positions"][0]["price"])
            self.assertIsNone(lost["pnl"])
            self.assertEqual(lost["positions"][0]["available"], 0)
            with self.assertRaises(ValueError):
                self.paper.apply(order("sell"), rows, DAY2)

    def test_validation_no_overdraft_or_limit_crossing(self):
        self.init(1000)
        for bad in (
            "",
            None,
            {},
            order("init2"),
            order("sell"),
            order(qty=200),
            order(qty=30),
            order(qty=0),
            order(qty=-100),
            order(qty=10.5),
            order(qty=True),
            order(code="300001"),
            order(qty=1_000_100),
            order(note="长" * 501),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.paper.apply(bad, snapshot(), DAY1)
        with self.assertRaisesRegex(ValueError, "涨停"):
            self.paper.apply(order(), snapshot(limit_up=10), DAY1)
        buy = self.paper.apply(order(), snapshot(), DAY1)
        self.assertEqual(buy["cash"], 0)
        self.assertEqual(len(buy["trades"]), 1)
        with self.assertRaisesRegex(ValueError, "跌停"):
            self.paper.apply(order("sell"), snapshot(9, DAY2, limit_down=9), DAY2)
        with self.assertRaisesRegex(ValueError, "100股"):
            self.paper.apply(order("sell", 50), snapshot(9, DAY2), DAY2)

    def test_multiple_codes(self):
        self.init()
        self.paper.apply(order(), snapshot(), DAY1)
        second = "000001"
        both = snapshot() | snapshot(11.2, code=second)
        result = self.paper.apply(order(code=second), both, DAY1)
        self.assertEqual((result["cash"], result["equity"]), (2880, 5000))
        self.assertEqual(len(result["positions"]), 2)
        self.assertIsNone(self.paper.state(snapshot(), DAY1)["equity"])

    def test_concurrent_buy_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            p1, p2 = Paper(path), Paper(path)
            try:
                p1.apply({"op": "init", "capital": 1000}, {}, "")

                def attempt(paper):
                    try:
                        paper.apply(order(), snapshot(), DAY1)
                        return 1
                    except ValueError:
                        return 0

                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    self.assertEqual(sum(pool.map(attempt, [p1, p2])), 1)
            finally:
                p1.close()
                p2.close()
            reopened = Paper(path)
            try:
                state = reopened.state(snapshot(), DAY1)
                self.assertEqual(len(state["trades"]), 1)
                self.assertEqual(state["cash"], 0)
            finally:
                reopened.close()


if __name__ == "__main__":
    unittest.main()
