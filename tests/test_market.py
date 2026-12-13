import json
import unittest
from unittest.mock import patch

import extras
import intraday
import market


def feed(symbol="sz000001", stamp="20240510145501", name="平安银行", price="10.10"):
    fields = [""] * 62
    for key, value in {
        0: "51",
        1: name,
        2: symbol[2:],
        3: price,
        4: "10",
        5: "9.9",
        30: stamp,
        32: "1.00",
        33: "10.30",
        34: "9.8",
        35: "10.10/501/501011",
        36: "501",
        38: "0.99",
        45: "88.32",
        47: "11.00",
        48: "9.00",
        49: "1.22",
        61: "GP-A",
    }.items():
        fields[key] = value
    return ("v_" + symbol + '="' + "~".join(fields) + '";\n').encode("gb18030")


class MarketTests(unittest.TestCase):
    def test_exchange_and_exclusions(self):
        for code in ["000001", "001200", "002002", "003001", "004999"]:
            self.assertEqual(market._symbol(code), "sz" + code)
        for code in ["600000", "601888", "603001", "605001"]:
            self.assertEqual(market._symbol(code), "sh" + code)
        for code in [
            "000000",
            "001001",
            "001199",
            "300001",
            "688123",
            "000001.SZ",
            "sz000001",
            "000001&x=1",
            "900001",
            1,
        ]:
            with self.assertRaises(ValueError):
                market._symbol(code)

    def test_batch_filters_malformed_and_out_of_scope(self):
        raw = (
            feed("sh600000")
            + feed(name="*ST测试")
            + feed(price="NaN")
            + feed(stamp="20990101000000")
            + feed(price="10.01")
            + feed(price="0")
        )
        metadata = {"000001": {"sector": "银行", "listed": "1991-04-03"}}
        with patch.object(market, "_get", return_value=raw):
            result = market._batch(["sz000001"], metadata)
        self.assertEqual(len(result), 1)
        r = result[0]
        self.assertTrue(r["st"])
        self.assertEqual((r["asof"], r["price"], r["sector"]), ("2024-05-10 14:55:01", 10.1, "银行"))
        self.assertEqual((r["amount"], r["volume"], r["cap"]), (501011, 50100, 8832000000))

    def test_mixed_dates_cannot_appear_live(self):
        data = feed() + feed("sz000002", stamp="20240509141359") + feed("sz000006", stamp="20240510145602")
        with (
            patch.object(market, "_metadata", return_value={c: {} for c in ("000001", "000002", "000006")}),
            patch.object(market, "_get", return_value=data),
        ):
            with patch("benchmarks.indices", return_value=[]):
                snap = market.snapshot()
        self.assertFalse(snap["realtime"])
        self.assertTrue(snap["partial"])
        self.assertIn("异日", snap["coverage"])
        self.assertEqual([r["code"] for r in snap["rows"]], ["000001", "000006"])

    def test_outage_never_returns_seed_quotes(self):
        with (
            patch.object(market, "_metadata", side_effect=OSError()),
            patch.object(market, "_local_metadata", return_value={"000001": {}}),
            patch.object(market, "_get", side_effect=OSError()),
        ):
            with self.assertRaises(RuntimeError):
                market.snapshot()

    def test_history_source_validation_and_fallback(self):
        wrong = json.dumps({"data": {"code": "000002", "market": 0}})
        right = json.dumps(
            {
                "data": {
                    "sz000001": {
                        "qfqday": [
                            ["2024-05-10", 10, 11, 12, 9, 501, {}, 1, 50.11],
                            ["2024-05-09", 10, 10, 11, 9, 400, {}, 1, 41],
                        ]
                    }
                }
            }
        )
        with patch.object(market, "_get", side_effect=[wrong, right]):
            bars = market.history("000001")
        self.assertEqual([b["date"] for b in bars], ["2024-05-09", "2024-05-10"])
        self.assertEqual((bars[-1]["volume"], bars[-1]["amount"]), (50100, 501100))
        self.assertEqual(bars[-1]["adjust"], "前复权")

    def test_forward_daily_volume_and_units(self):
        data = {"code": "600000", "market": 1, "klines": ["2024-05-10,10,11,12,9,501,501010.52"]}
        with patch.object(market, "_get", return_value=json.dumps({"data": data})):
            b = market.history("600000")[0]
        self.assertEqual((b["close"], b["volume"], b["amount"]), (11, 50100, 501010.52))

    def test_tencent_trend_cumulative_conversion(self):
        rows = ["0930 10.1 11 11100.01", "0931 10.2 20 20200.05", "1530 10.2 21 21200.05"]
        data = {"sh600000": {"data": {"date": "20240510", "data": rows}}}
        with patch.object(intraday, "_get", side_effect=[OSError(), json.dumps({"data": data})]):
            bars = intraday.trend("600000")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[-1]["time"], "2024-05-10 09:31")
        self.assertEqual((bars[-1]["volume"], bars[-1]["amount"]), (900, 9100.04))

    def test_east_trend_already_incremental(self):
        rows = ["2024-05-10 09:30,10,10,10,10,10,10000", "2024-05-10 09:31,10,11,11,10,5,5500"]
        data = {"code": "000001", "market": 0, "trends": rows}
        with patch.object(intraday, "_get", return_value=json.dumps({"data": data})):
            t = intraday.trend("000001")
        self.assertEqual((t[-1]["price"], t[-1]["amount"], t[-1]["volume"]), (11, 5500, 500))

    def test_fundamentals_only_disclosed_and_matching_periods(self):
        base = dict(
            SECUCODE="000001.SZ",
            NOTICE_DATE="2024-04-20",
            REPORTDATE="2024-03-31",
            SJLTZ=0,
            PARENT_NETPROFIT=-50,
            WEIGHTAVG_ROE=None,
            TOTAL_OPERATE_INCOME=120,
        )
        flow = dict(
            SECUCODE="000001.SZ", NOTICE_DATE="2024-04-20", REPORT_DATE="2024-03-31", NETCASH_OPERATE=-30
        )

        def source(_, cash):
            if cash:
                return [flow, dict(flow, REPORT_DATE="2023-12-31", NETCASH_OPERATE=123)]
            return [
                base,
                dict(base, NOTICE_DATE="2099-01-01", REPORTDATE="2024-06-30"),
                dict(base, UPDATE_DATE="2099-01-01", REPORTDATE="2023-12-31"),
            ]

        with patch.object(extras, "_report", side_effect=source):
            rows = extras.fundamentals("000001")
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(
            (r["revenue"], r["profit"], r["growth"], r["roe"], r["cash"]), (120, -50, 0, None, -30)
        )

    def test_cash_outage_does_not_substitute_zero(self):
        def source(_, cash):
            if cash:
                raise OSError()
            return [dict(SECUCODE="000001.SZ", NOTICE_DATE="2024-04-20", REPORTDATE="2024-03-31")]

        with patch.object(extras, "_report", side_effect=source):
            rows = extras.fundamentals("000001")
        self.assertIsNone(rows[0]["cash"])


if __name__ == "__main__":
    unittest.main()
