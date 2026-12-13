import json
from pathlib import Path
import unittest
from unittest.mock import patch

import benchmarks


def line(
    symbol="sh000001",
    name="上证指数",
    date="20240510150002",
    kind="ZS",
    value="3015.00",
    amount="123456789.00",
):
    fields = [""] * 62
    fields[1:5] = [name, symbol[2:], value, "3000.00"]
    fields[30], fields[32], fields[35], fields[61] = date, "0.50", f"{value}/1000/{amount}", kind
    return (f'v_{symbol}="' + "~".join(fields) + '";\n').encode("gb18030")


class BenchmarksTests(unittest.TestCase):
    def test_verified_order_and_volume_units(self):
        data = (
            line("sh000852", "中证 1000")
            + line("sz399001", "深证成指")
            + line()
            + line("sh000300", "沪深300")
        )
        with patch.object(benchmarks, "_get", return_value=data) as http:
            result = benchmarks.indices()
            http.assert_called_once()
        self.assertEqual([x["code"] for x in result], ["sh000001", "sz399001", "sh000300", "sh000852"])
        self.assertEqual(result[0]["amount"], 123456789)
        self.assertEqual(result[0]["pct"], 0.5)
        self.assertEqual(result[0]["asof"], "2024-05-10 15:00:02")

    def test_never_confuses_equity_with_index(self):
        data = line("sz000001", "平安银行", kind="GP-A") + line(kind="GP-A") + line(name="平安银行")
        with patch.object(benchmarks, "_get", return_value=data):
            self.assertEqual(benchmarks.indices(), [])

    def test_bad_rows_and_mixed_dates(self):
        data = (
            line(value="NaN")
            + line(value="500")
            + line(amount="-1")
            + line(date="20991231151000")
            + line(date="")
            + line()
            + line("sh000300", "沪深300", "20240509150001")
            + line(date="20240510151234")
        )
        with patch.object(benchmarks, "_get", return_value=data):
            result = benchmarks.indices()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["asof"], "2024-05-10 15:12:34")

    def test_no_seed_prices_on_network_error(self):
        with patch.object(benchmarks, "_get", side_effect=OSError()):
            self.assertEqual(benchmarks.indices(), [])

    def test_same_date_as_stock_seed(self):
        folder = Path(__file__).resolve().parents[1] / "data"
        quotes = json.loads((folder / "indices.json").read_text(encoding="utf-8"))
        stocks = json.loads((folder / "seed.json").read_text(encoding="utf-8"))
        self.assertEqual(set(r["asof"][:10] for r in quotes), {stocks["asof"][:10]})
        self.assertEqual(len(quotes), 4)
        self.assertFalse(set(r["code"] for r in quotes) & set(r["code"] for r in stocks["rows"]))


if __name__ == "__main__":
    unittest.main()
