"""Synthetic OHLC examples. No network calls, accounts or cached data required."""

from copy import deepcopy
from datetime import date, timedelta
import json
import unittest

import replay


def day(i):
    return str(date(2026, 1, 1) + timedelta(days=i))


def bar(i, close=10, opening=None, **kw):
    opening = close if opening is None else opening
    return dict(
        {
            "date": day(i),
            "open": opening,
            "close": close,
            "high": max(opening, close) + 0.1,
            "low": min(opening, close) - 0.1,
            "amount": 1e8,
            "volume": 1000,
        },
        **kw,
    )


def strong():
    return [bar(i) for i in range(20)] + [bar(20, 10.5)]


def simulate(bars, days=1):
    return replay.run(bars, "strong", days=days, fee_bps=0, slip_bps=0)


class ReplayTest(unittest.TestCase):
    def test_signals_never_enter_on_signal_close(self):
        data = strong() + [bar(21, 10.2, 11), bar(22, 11.22)]
        result = replay.run(data, "strong", days=1)
        self.assertEqual(result["n"], 1)
        trade = result["trades"][0]
        self.assertEqual(
            (trade["signal_date"], trade["entry_date"], trade["exit_date"]), (day(20), day(21), day(22))
        )
        self.assertEqual((trade["open"], trade["close"]), (11, 11.22))
        self.assertEqual(trade["entry"], round(11 * 1.0005**2, 6))
        self.assertEqual(trade["exit"], round(11.22 * 0.9995**2, 6))
        self.assertEqual(trade["pct"], round((11.22 * 0.9995**2 / (11 * 1.0005**2) - 1) * 100, 2))
        self.assertEqual(result["win"], 100)
        self.assertEqual(result["net"], trade["pct"])
        self.assertEqual(simulate(data)["net"], 2)

    def test_holding_days_are_additional_sessions(self):
        data = strong() + [bar(i, 10.5) for i in range(21, 32)]
        for days in (1, 3, 5, 10):
            result = simulate(data, days)
            self.assertEqual(result["trades"][0]["exit_date"], day(21 + days))
            self.assertEqual(result["net"], 0)
            self.assertEqual(result["win"], 0)
        self.assertLess(replay.run(data, "strong")["net"], 0)

    def test_skip_untradeable_entry_never_roll_forward(self):
        for kwargs in (
            dict(low=10.5, high=10.5),
            dict(volume=0),
            dict(amount=0),
            dict(tradable=False),
            dict(suspended=True),
            dict(open=None),
            dict(limit_up=10.5),
        ):
            with self.subTest(kwargs=kwargs):
                data = strong() + [bar(21, 10.5, **kwargs), bar(22, 10.5), bar(23, 10.5)]
                result = simulate(data)
                self.assertEqual(result["n"], 0)
                self.assertEqual(result["skipped_reasons"]["blocked"], 1)

    def test_deferred_exit_with_locked_price_and_daily_drawdown(self):
        data = strong() + [
            bar(21, 10.5),
            bar(22, 9.45, low=9.45, high=9.45),
            bar(23, 9.45, volume=0),
            bar(24, 10.71),
        ]
        result = simulate(data)
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(result["drawdown"], 10)
        self.assertEqual(result["net"], 2)
        trade = result["trades"][0]
        self.assertEqual((trade["exit_date"], trade["held"], trade["delay"]), (day(24), 3, 2))
        data[22] = bar(22, 9.45, limit_down=9.45)
        self.assertEqual(simulate(data)["trades"][0]["delay"], 2)

    def test_unfinished_positions_excluded(self):
        data = strong() + [bar(21, 10.5), bar(22, 9.45, low=9.45, high=9.45)]
        for sample in (data[:-2], data[:-1], data, data + [bar(23, 9.1, complete=False)]):
            result = simulate(sample)
            self.assertEqual((result["n"], result["net"], result["drawdown"]), (0, 0, 0))
            self.assertEqual(result["skipped_reasons"]["incomplete"], 1)

    def test_nonoverlap_and_reinvest_returns(self):
        data = strong() + [bar(21, 11, 10.5), bar(22, 11.55), bar(23, 11.55), bar(24, 10.395)]
        result = simulate(data)
        self.assertEqual(result["n"], 2)
        self.assertEqual(result["signals"], 3)
        self.assertEqual(result["skipped_reasons"]["overlap"], 1)
        self.assertEqual([t["entry_date"] for t in result["trades"]], [day(21), day(23)])
        self.assertEqual([t["pct"] for t in result["trades"]], [10, -10])
        self.assertEqual(result["win"], 50)
        self.assertEqual(result["median"], 0)
        self.assertEqual(result["net"], -1)
        self.assertEqual(result["drawdown"], 10)
        self.assertEqual(simulate(data[:23])["trades"][0], result["trades"][0])

    def test_pullback_and_duplicate_dates(self):
        data = [bar(i, round(8.1 + i * 0.1, 2)) for i in range(20)]
        data += [bar(20, 9.95, low=9.78), bar(21, 10), bar(22, 10.1)]
        copy = deepcopy(data)
        result = replay.run(data, "pullback", days=1)
        self.assertEqual(data, copy)
        self.assertEqual(result["n"], 1)
        self.assertEqual(result, replay.run([bar(22, 2)] + data[::-1], "pullback", days="1"))
        self.assertEqual(simulate(data)["n"], 0)

    def test_invalid_parameters_and_no_samples(self):
        for kwargs in (
            {"days": True},
            {"days": 0},
            {"days": 2},
            {"days": 1.5},
            {"fee_bps": -1},
            {"slip_bps": "NaN"},
            {"fee_bps": 10000},
            {"slip_bps": None},
            {"slip_bps": True},
        ):
            with self.assertRaises(ValueError):
                replay.run([], "strong", **kwargs)
        with self.assertRaises(ValueError):
            replay.run([], "other")
        result = simulate([None, {}, bar(1)])
        self.assertEqual(result["n"], 0)
        self.assertEqual(result["trades"], [])
        json.dumps(result, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
