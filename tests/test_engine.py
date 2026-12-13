"""Test market transitions and delivery without a network connection or external messages."""

from datetime import datetime, timedelta
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from engine import Engine

CODE = "600006"
AT = datetime(2026, 12, 11, 10, 0, 0)
DAY = str(AT.date())


def quote(t=AT, code=CODE, pct=5):
    price = round(10 + pct / 10, 2)
    return dict(
        code=code,
        name="测试" + code,
        asof=str(t),
        sector="行业甲",
        price=price,
        pct=pct,
        amount=2e8,
        open=10,
        high=10.6,
        low=9.98,
        prev=10,
    )


def batch(t=AT):
    return dict(
        asof=str(t),
        realtime=True,
        partial=False,
        rows=[quote(t), quote(t, "000001", 1), quote(t, "600007", 1)],
    )


def daily():
    return [
        dict(date=str((AT - timedelta(days=i)).date()), close=10, high=10.1, low=9.9)
        for i in reversed(range(21))
    ]


class EngineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.e = Engine(self.home, batch())
        self.e.network_off = False
        self.addCleanup(self.e.store.db.close)
        self.e.store.upsert(dict(code=CODE, above=10.3))
        self.bot = self.e.bot = Mock()
        self.bot.status.return_value = {"connected": True}
        self.bot.send.return_value = True

    def tick(self, seconds=0, pct=5):
        at = AT + timedelta(seconds=seconds)
        return self.e.evaluate([quote(at, pct=pct)], at)

    def wait(self):
        until = time.monotonic() + 3
        while self.e.confirming and time.monotonic() < until:
            time.sleep(0.005)
        self.assertFalse(self.e.confirming)

    def test_off_and_local_no_replay(self):
        self.tick()
        self.e.store.configure({"push": True})
        self.tick(60)
        self.bot.send.assert_not_called()
        self.assertEqual(self.e.store.events()[0]["delivery"], "仅本地")
        with self.assertRaises(ValueError):
            self.e.store.import_csv([], {})

    def test_retry_only_on_new_qualifying_quote_after_disconnect(self):
        self.e.store.configure({"push": True})
        self.bot.status.return_value = {"connected": False}
        self.tick()
        self.assertEqual(self.e.store.events()[0]["delivery"], "飞书未连接")
        self.bot.status.return_value = {"connected": True}
        self.tick()
        self.tick(60, 1)
        self.assertEqual(self.e.evaluate([quote(AT)], AT + timedelta(minutes=5)), 0)
        self.bot.send.assert_not_called()
        self.tick(120)
        self.tick(180)
        self.assertEqual(self.bot.send.call_count, 1)
        event = self.e.store.events()[0]
        self.assertIn("10:02:00", event["content"]["body"])
        self.assertEqual(event["delivery"], "飞书已提交")
        self.assertNotIn("_dedup", event["content"])

    def test_radar_never_retries_with_a_different_stock(self):
        self.e.store.configure({"push": True})
        self.bot.send.return_value = False
        self.e.publish("radar", {"actions": [{"text": "核验 600006"}]}, observed=str(AT))
        self.e.publish(
            "radar", {"actions": [{"text": "核验 000001"}]}, observed=str(AT + timedelta(seconds=30))
        )
        self.assertEqual(self.bot.send.call_count, 1)
        self.e.publish(
            "radar", {"actions": [{"text": "核验 600006"}]}, observed=str(AT + timedelta(seconds=60))
        )
        self.assertEqual(self.bot.send.call_count, 2)

    def test_reject_older_batch_same_date(self):
        revision = self.e.revision
        older = batch(AT - timedelta(seconds=30))
        with patch("market.snapshot", return_value=older):
            self.assertTrue(self.e.refresh(block=True))
        self.assertEqual(self.e.revision, revision)
        self.assertIn("更早", self.e.error)

    def test_bounded_failures_and_same_id(self):
        self.e.store.configure({"push": True})
        self.bot.send.side_effect = [False, RuntimeError("network")]
        for seconds in [0, 0, 60, 120, 180]:
            self.tick(seconds)
        self.assertEqual(self.bot.send.call_count, 2)
        ids = {c.args[0]["_dedup"] for c in self.bot.send.call_args_list}
        self.assertEqual(len(ids), 1)
        self.assertRegex(ids.pop(), r"^[a-f0-9]{32}$")
        self.assertIn("已重试", self.e.store.events()[0]["delivery"])

    def test_recheck_current_changed_old_and_stale(self):
        later = AT + timedelta(seconds=60)
        with patch("engine.now", return_value=later), patch("market.quotes") as quotes:
            self.assertIn("过期", self.e.recheck(CODE, "above", 10.3, "2026-12-10")["title"])
            quotes.assert_not_called()
            quotes.return_value = [quote(later)]
            self.assertEqual(self.e.recheck(CODE, "above", 10.3, DAY)["title"], "仍满足")
            self.assertIn("初筛", self.e.recheck(CODE, "strong", 0, DAY)["title"])
            self.assertIn("修改", self.e.recheck(CODE, "above", 10.2, DAY)["title"])
            quotes.return_value = [quote(later, pct=1)]
            self.assertEqual(self.e.recheck(CODE, "above", 10.3, DAY)["title"], "已失效")
            self.assertEqual(self.e.recheck(CODE, "strong", 0, DAY)["title"], "已失效")
            quotes.return_value = [quote()]
            self.assertIn("无法确认", self.e.recheck(CODE)["title"])
        late = AT + timedelta(minutes=6)
        with patch("engine.now", return_value=late), patch("market.quotes", return_value=[quote(late)]):
            self.assertIn("无法确认", self.e.recheck(CODE, "strong", 0, DAY)["title"])

    def test_detail_uses_new_quote_and_suppresses_cross_day(self):
        with patch.object(self.e, "history", return_value=(daily(), "")):
            self.assertTrue(self.e.detail(CODE)["picks"][0]["confirmed"])
            self.e.hot[CODE] = quote(AT + timedelta(minutes=1), pct=1)
            obj = self.e.detail(CODE)
            self.assertEqual(obj["row"]["price"], 10.1)
            self.assertFalse(obj["picks"])
            self.e.hot[CODE] = quote(AT + timedelta(days=3))
            self.assertIn("跨日", self.e.detail(CODE)["warning"])

    def test_refresh_noon_close_and_partial_retries(self):
        noon = AT.replace(hour=11, minute=35)
        close = AT.replace(hour=15, minute=30)
        with patch.object(self.e, "refresh") as refresh:
            self.e._ensure_coverage(noon)
            self.e._ensure_coverage(noon)
            self.assertEqual(refresh.call_count, 2)
            self.assertEqual(len(self.e.store.events()), 1)
            self.assertIn("延迟", self.e.store.events()[0]["content"]["title"])
            self.e._apply(batch(noon.replace(minute=30)))
            self.e._ensure_coverage(noon)
            self.assertEqual(refresh.call_count, 2)
            self.assertIn("恢复", self.e.store.events()[0]["content"]["title"])
            self.e._ensure_coverage(close)
            self.e._apply({**batch(close), "partial": True})
            self.e._ensure_coverage(close)
            self.assertEqual(refresh.call_count, 4)
            self.e._apply(batch(close))
            self.e._ensure_coverage(close)
            self.assertEqual(refresh.call_count, 4)

    def test_async_confirm_and_no_unexpected_offline_fetch(self):
        self.e.network_off = True
        self.e.histories[CODE] = daily()
        revision = self.e.revision
        with patch("market.history") as fetch:
            self.assertTrue(self.e.confirm())
            self.assertFalse(self.e.confirm())
            self.wait()
            fetch.assert_not_called()
        self.assertEqual(self.e.revision, revision + 1)
        self.assertTrue(self.e.analysis["picks"][0]["confirmed"])
        self.assertFalse(self.e.state()["confirming"])

    def test_old_review_cannot_overwrite_new_batch(self):
        release = threading.Event()
        with patch.object(self.e, "history", side_effect=lambda _: (release.wait(2) and daily(), "")):
            self.assertTrue(self.e.confirm())
            self.assertTrue(self.e.state()["confirming"])
            self.e._apply(batch(AT + timedelta(minutes=5)))
            revision = self.e.revision
            release.set()
            self.wait()
            self.assertEqual(self.e.revision, revision)
            self.assertIn("更新", self.e.confirm_note)
            self.assertFalse(self.e.analysis["picks"][0]["confirmed"])

    def test_fundamentals_cache_offline_and_failure_cooldown(self):
        with patch("extras.fundamentals", return_value=[{"date": "2025-12-31"}]) as fetch:
            first = self.e.fundamentals(CODE)
            self.assertEqual(first, self.e.fundamentals(CODE))
            self.assertEqual(fetch.call_count, 1)
            path = self.home / ("fundamentals-" + CODE + ".json")
            os.utime(path, (1, 1))
            self.e.network_off = True
            cached = self.e.fundamentals(CODE)
            self.assertEqual(cached["items"], first["items"])
            self.assertTrue(cached["error"])
            self.assertEqual(fetch.call_count, 1)
            self.e.network_off = False
            fetch.side_effect = RuntimeError("offline")
            self.assertTrue(self.e.fundamentals(CODE)["error"])
            self.assertTrue(self.e.fundamentals(CODE)["error"])
            self.assertEqual(fetch.call_count, 2)


if __name__ == "__main__":
    unittest.main()
