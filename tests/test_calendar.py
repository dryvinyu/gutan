"""Synthetic exchange months. No requests leave the test process."""

import calendar
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import storage


def sample(year=2027, month=1):
    rows = []
    for i in range(1, calendar.monthrange(year, month)[1] + 1):
        day = date(year, month, i)
        # Day 1 is a synthetic weekday closure used to distinguish the weekday fallback.
        rows.append(
            dict(
                jybz=str(int(i != 1 and day.weekday() < 5)),
                jyrq=day.isoformat(),
                zrxh=(day.weekday() + 1) % 7 + 1,
            )
        )
    return {"nowdate": "2026-12-12", "data": rows}


def body(data):
    return BytesIO(json.dumps(data).encode())


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        cache = patch.object(storage, "_CALENDARS", {})
        cache.start()
        self.addCleanup(cache.stop)
        request = patch("storage.urllib.request.urlopen")
        self.fetch = request.start()
        self.addCleanup(request.stop)
        self.first = date(2027, 1, 1)

    def test_weekdays_and_builtins_do_not_fetch(self):
        self.assertTrue(storage.calendar_known(date(2026, 10, 1)))
        self.assertFalse(storage.trading_day(date(2026, 10, 1)))
        self.assertTrue(storage.trading_day(date(2026, 12, 11)))
        self.assertFalse(storage.calendar_known(self.first))
        self.assertTrue(storage.trading_day(self.first))
        self.assertFalse(storage.trading_day(date(2027, 1, 2)))
        self.assertFalse(storage.load_calendar(None))
        self.assertFalse(storage.load_calendar(date(1, 1, 1)))
        self.fetch.assert_not_called()

    def test_complete_month_cached_including_datetime_input(self):
        data = sample()
        data["data"].reverse()
        self.fetch.return_value = body(data)
        with ThreadPoolExecutor(3) as pool:
            self.assertTrue(all(pool.map(storage.load_calendar, [self.first] * 3)))
        self.assertTrue(storage.calendar_known(datetime(2027, 1, 22, 9, 31)))
        self.assertFalse(storage.calendar_known(date(2027, 2, 1)))
        self.assertFalse(storage.trading_day(self.first))
        self.assertFalse(storage.in_session(datetime(2027, 1, 1, 10, 0)))
        self.assertTrue(storage.in_session(datetime(2027, 1, 4, 10, 0)))
        self.fetch.assert_called_once()
        self.assertTrue(self.fetch.call_args.args[0].full_url.endswith("?month=2027-01"))

    def test_corrupt_or_placeholder_months_rejected_and_retried(self):
        missing = sample()
        missing["data"].pop()
        duplicate = sample()
        duplicate["data"][-1] = duplicate["data"][0]
        values = [missing, duplicate, sample(2027, 3), {"data": {}}, {}, None]
        for index, key, value in [
            (1, "jybz", "1"),
            (3, "jybz", 1),
            (5, "jybz", "2"),
            (15, "jyrq", "2027-02-16"),
            (7, "jyrq", "2027-01-32"),
            (9, "zrxh", 9),
        ]:
            data = sample()
            data["data"][index][key] = value
            values.append(data)
        placeholder = sample()
        for item in placeholder["data"]:
            item["jybz"] = "0"
        values.append(placeholder)
        for data in values:
            self.fetch.return_value = body(data)
            self.assertFalse(storage.load_calendar(self.first))
            self.assertFalse(storage.calendar_known(self.first))
        self.fetch.side_effect = [TimeoutError(), BytesIO(b"x" * 65537), body(sample())]
        self.assertFalse(storage.load_calendar(self.first))
        self.assertFalse(storage.load_calendar(self.first))
        self.assertTrue(storage.load_calendar(self.first))
        self.assertFalse(storage.trading_day(self.first))

    def test_leap_february_and_built_in_priority(self):
        self.fetch.side_effect = [body(sample(2028, 2)), body(sample(2026, 10))]
        self.assertTrue(storage.load_calendar(date(2028, 2, 1)))
        self.assertTrue(storage.trading_day(date(2028, 2, 29)))
        self.assertTrue(storage.load_calendar(date(2026, 10, 1)))
        self.assertFalse(storage.trading_day(date(2026, 10, 2)))


if __name__ == "__main__":
    unittest.main()
