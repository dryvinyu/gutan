"""全部为合成数据，测试不联网，不读取真实行情。"""

import copy
from datetime import date, timedelta
import json
import unittest

import strategy


def day(i):
    return (date(2026, 9, 1) + timedelta(days=i)).isoformat()


def bar(i, close=10, **kw):
    row = dict(
        date=day(i),
        open=close,
        high=round(close + 0.1, 2),
        low=round(close - 0.1, 2),
        close=close,
        amount=1.2e8,
        volume=1e6,
    )
    row.update(kw)
    return row


def quote(code="000001", pct=5, **kw):
    price = round(10 + pct / 10, 2)
    row = dict(
        code=code,
        name="样本" + code,
        price=price,
        pct=pct,
        sector="甲行业",
        high=round(price + 0.1, 2),
        low=round(min(price, 10) - 0.1, 2),
        open=10,
        amount=2e8,
        turnover=3,
        prev=10,
        asof=day(20) + " 11:30:00",
        listed="2010-01-01",
    )
    row.update(kw)
    return row


def bull_group():
    return [quote(), quote("600001", 2), quote("002002", -1)]


def rising():
    return [bar(i, round(8.1 + i * 0.1, 2)) for i in range(20)]


class SnapshotTests(unittest.TestCase):
    def test_sample_coverage(self):
        rows = bull_group() + [quote("603003", 0, sector="未知", asof=None, listed=None)]
        original = copy.deepcopy(rows)
        result = strategy.analyze(rows, day(20))
        self.assertEqual(rows, original)
        self.assertEqual(result["stats"], dict(up=2, down=1, flat=1, median=1, amount=8e8, eligible=4))
        self.assertEqual(len(result["sectors"]), 1)
        sector = result["sectors"][0]
        self.assertEqual((sector["pct"], sector["count"], sector["up"], sector["amount"]), (2, 3, 2, 6e8))
        self.assertTrue(sector["hot"])
        self.assertEqual(sector["leader"], "样本000001")
        self.assertEqual((sector["leader_pct"], sector["ex_leader_pct"]), (5.0, 0.5))
        small = strategy.analyze(bull_group()[:2], day(20))["sectors"][0]
        self.assertIsNone(small["ex_leader_pct"])
        for key in ("unknown_listing", "unknown_time", "unknown_sector"):
            self.assertEqual(result["coverage"][key], 1)
        self.assertTrue(all(not p["confirmed"] for p in result["picks"]))
        json.dumps(result, allow_nan=False)

    def test_filter_and_deduplicate(self):
        rows = [
            quote("688888"),
            quote("300001"),
            quote("001001"),
            quote("0"),
            quote("00a999"),
            quote(name=" ＳＴ 测试"),
            quote(name="*ST样本"),
            quote(name="测试退"),
            quote(listed=day(12)),
            quote(name="N样本"),
            quote(name="C样本"),
            quote(halted=True),
            quote(amount=0),
            quote(price=None),
            quote(pct=float("nan")),
            quote(asof=day(19)),
            quote(asof=day(20) + " 11:33:00"),
            quote(asof="坏数据"),
            quote(asof=day(20) + " 11:30:00"),
            quote(pct=-2, asof=day(20) + " 11:15:00"),
        ]
        result = strategy.analyze(rows, day(20) + " 11:31:00")
        self.assertEqual(result["stats"]["eligible"], 1)
        self.assertEqual(result["stats"]["median"], 5)
        self.assertEqual(result["coverage"]["total"], len(rows))
        self.assertEqual(sum(result["coverage"]["excluded"].values()), len(rows) - 1)

    def test_empty(self):
        result = strategy.analyze([], "")
        self.assertEqual(result["stats"]["eligible"], 0)
        self.assertEqual(result["sectors"], [])
        self.assertEqual(result["picks"], [])
        json.dumps(result, allow_nan=False)

    def test_hot_but_no_daily_is_explicit(self):
        rows = bull_group()
        first = strategy.analyze(rows, day(20))["picks"][0]
        self.assertEqual(first["kind"], "strong")
        self.assertIn("初筛", first["reason"])
        self.assertFalse(first["confirmed"])
        self.assertIn("板块样本不足", strategy.analyze([rows[0]], day(20))["picks"][0]["reason"])
        cold = strategy.analyze([rows[0], quote("600002", -3), quote("600003", -2)], day(20))
        self.assertNotIn("strong", [p["kind"] for p in cold["picks"]])

    def test_confirmed_and_rejected(self):
        history = [bar(i) for i in range(20)]
        rows = bull_group()
        one = strategy.analyze(rows, day(20), {"000001": history})["picks"][0]
        self.assertTrue(one["confirmed"])
        self.assertIn("10.10", one["watch"])
        history += [bar(20, 100), bar(21, 101)]
        self.assertEqual(one, strategy.analyze(rows, day(20), {"000001": history})["picks"][0])
        history[3]["high"] = 11
        rejected = strategy.analyze(rows, day(20), {"000001": history})
        self.assertNotIn("000001", [p["code"] for p in rejected["picks"]])
        history[19] = bar(19, 12)
        mismatch = strategy.analyze(rows, day(20), {"000001": history})["picks"][0]
        self.assertFalse(mismatch["confirmed"])
        self.assertIn("昨收不符", mismatch["reason"])

    def test_pullback(self):
        row = quote(pct=-0.5, low=9.78)
        item = strategy.analyze([row], day(20), {"000001": rising()})["picks"][0]
        self.assertTrue(item["confirmed"])
        self.assertEqual(item["kind"], "pullback")
        self.assertIn("9.80", item["watch"])
        flat = [bar(i) for i in range(20)]
        self.assertFalse(strategy.analyze([row], day(20), {"000001": flat})["picks"])

    def test_no_shape(self):
        for kwargs in (
            dict(high=10.5, low=10.5),
            dict(low=None),
            dict(prev=0),
            dict(amount=2e7),
            dict(high=11.1),
            dict(prev=11),
        ):
            self.assertFalse(strategy.analyze([quote(**kwargs)], day(20))["picks"])

    def test_balance(self):
        many = [quote(f"600{i:03d}", amount=i * 1e8) for i in range(1, 15)]
        result = strategy.analyze(many + [quote(pct=-0.5, low=9.78)], day(20))
        self.assertEqual(len(result["picks"]), 8)
        self.assertEqual(result["picks"][0]["code"], "600014")
        self.assertEqual(result["picks"][1]["kind"], "pullback")
        self.assertEqual(result["coverage"]["matches"], {"strong": 14, "pullback": 1})


class HistoryTests(unittest.TestCase):
    def test_insufficient_data(self):
        for n in (0, 4, 5, 10, 19):
            item = strategy.study(quote(), rising()[-n:] if n else [])
            self.assertEqual(item["count"], n)
            for period in (5, 10, 20):
                self.assertEqual(item[f"ma{period}"] is not None, n >= period)
            self.assertIsInstance(item["summary"], str)
        self.assertIsNone(strategy.study(quote(), [])["support"])
        self.assertEqual(strategy.backtest(rising()), [])

    def test_deduplicate_exclude_today_skip_halted_and_bad_bars(self):
        bars = rising() + [bar(19), bar(20, 25), bar(21, 50), bar(-1, 1, volume=0), bar(-2, 1, high=0)]
        study = strategy.study(quote(), bars[::-1])
        self.assertEqual(study["count"], 20)
        self.assertEqual(study["through"], day(19))
        self.assertEqual(study["ma5"], 9.8)
        self.assertEqual(study["ma10"], 9.55)
        self.assertEqual(study["ma20"], 9.05)
        self.assertEqual((study["resistance"], study["support"]), (10.1, 8))
        self.assertIn("缺少行情日期", strategy.study(quote(asof=None), bars)["summary"])

    def test_no_lookahead_and_forward_distribution(self):
        initial = [bar(i) for i in range(20)] + [bar(20, 10.5, low=10)]
        later = [
            bar(21 + i, c)
            for i, c in enumerate([10.5, 10.5, 10.71, 10.5, 10.5, 10.5, 10.5, 10.5, 10.5, 10.29])
        ]
        self.assertEqual(strategy.backtest(initial + later[:2]), [])
        short = strategy.backtest(initial + later[:3])
        self.assertEqual(len(short), 1)
        full = strategy.backtest(initial + later)
        self.assertEqual(short[0], full[0])
        self.assertEqual(
            [(r["days"], r["kind"], r["n"], r["win"], r["median"]) for r in full],
            [(3, "strong", 1, 100, 2), (5, "strong", 1, 0, 0), (10, "strong", 1, 0, -2)],
        )

    def test_pullback_history(self):
        sample = rising() + [bar(20, 9.95, low=9.78)] + [bar(21 + i, 10) for i in range(3)]
        result = strategy.backtest(sample)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["kind"], "pullback")
        self.assertEqual(result[0]["median"], 0.5)


class SimulationTests(unittest.TestCase):
    def test_calculation_and_warnings(self):
        result = strategy.simulate(10, 9.4, 11, "300", 50_000)
        self.assertEqual(result, dict(outlay=3000, gain=300, loss=180, ratio=1.67, weight=6, warnings=[]))
        self.assertIsNone(strategy.simulate(1, 0.99, 1.5, 1)["weight"])
        self.assertEqual(strategy.simulate("1.005", 0.99, 1.5, 1)["outlay"], 1.01)
        self.assertTrue(strategy.simulate(10, 9, 12, 101, 1_000)["warnings"])

    def test_invalid(self):
        for args in [
            (10, 10, 12, 100),
            (10, 9, 10, 100),
            (0, 9, 12, 100),
            (10, 9, 12, 0),
            (10, 9, 12, 1.5),
            (10, 9, 11, 100, 0),
            (10, 9, 12, True),
            ("nan", 8, 12, 10),
            (10, 8, "Infinity", 10),
            (None, 8, 12, 10),
        ]:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "[一-龥]"):
                strategy.simulate(*args)


if __name__ == "__main__":
    unittest.main()
