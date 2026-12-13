"""Deterministic source checks. Dates must come from the article, not the home page."""

from datetime import datetime
import unittest
from unittest.mock import patch

import regulator


PAGE = '<a href="/csrc/c100028/c12345/content.shtml">标题</a><a href="https://outside.test/x">正文</a>政策解读<a href="/csrc/c100028/c23456/content.shtml">标题二</a>'
ARTICLE = '<meta name="ArticleTitle" content="测试 &amp; 信息"/><meta name="PubDate" content="2026-08-01 00:00:00"/>'


class Regulators(unittest.TestCase):
    def setUp(self):
        for p in (
            patch.object(regulator, "_snapshot", ()),
            patch.object(regulator, "_checked", 0.0),
            patch.object(regulator, "now", return_value=datetime(2026, 12, 12)),
            patch("socket.socket.connect", side_effect=AssertionError("offline only")),
        ):
            p.start()
            self.addCleanup(p.stop)

    def test_verified_public_dates_and_cache(self):
        with patch.object(
            regulator, "_page", side_effect=lambda p: PAGE if p == "/csrc/" else ARTICLE
        ) as request:
            rows = regulator.headlines()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["date"], "2026-08-01")
            self.assertEqual(rows[0]["title"], "测试 & 信息")
            self.assertTrue(all(x["url"].startswith("https://www.csrc.gov.cn/csrc/") for x in rows))
            self.assertEqual(regulator.headlines(), rows)
            self.assertEqual(regulator.headlines(True), [])
            self.assertEqual(request.call_count, 3)

    def test_invalid_or_future_articles_ignored(self):
        for body in ("", ARTICLE.replace("2026-08", "2027-08"), ARTICLE.replace("PubDate", "Other")):
            with patch.object(regulator, "_page", return_value=body):
                self.assertIsNone(regulator._published(("/csrc/c100028/c12345/content.shtml", "要闻")))
        for path in (
            "https://outside.test",
            "//example.org",
            "/csrc/../file",
            "/csrc/c1/c2/content.shtml?x=bad",
        ):
            with self.assertRaises(ValueError):
                regulator._page(path)

    def test_unavailable_source_no_invented_story(self):
        with patch.object(regulator, "_page", side_effect=OSError) as request:
            self.assertEqual(regulator.headlines(True), [])
            request.assert_not_called()
            self.assertEqual(regulator.headlines(), [])
            self.assertEqual(regulator.headlines(), [])
            request.assert_called_once()
