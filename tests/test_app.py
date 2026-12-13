"""Exercise the actual loopback HTTP handler. Only read the bundled seed; all writes are temporary."""

import csv
import http.client
import io
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import app
import engine


class LocalAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed = json.loads((Path(__file__).resolve().parents[1] / "data/seed.json").read_text("utf-8"))
        seed["rows"] = [r for r in seed["rows"] if r["code"] in {"000001", "600000"}]
        cls.seed = seed

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "quotes.json").write_text(json.dumps(self.seed), encoding="utf-8")
        for p in (
            patch.dict(os.environ, GUTAN_OFFLINE="1", GUTAN_FEISHU_ENABLED="0", GUTAN_MODEL=""),
            patch.object(engine, "ROOT", self.root),
            patch.object(app.Bot, "start", side_effect=AssertionError("must not start bot")),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.server = app.build(self.root, 0)
        self.addCleanup(self.server.engine.store.db.close)
        self.addCleanup(self.server.paper.close)
        self.addCleanup(self.server.server_close)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None, want=200, headers=None, csv_file=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            body = None if data is None else json.dumps(data, ensure_ascii=False).encode()
            hdr = {"X-Gutan": "local", "Content-Type": "application/json"} if body else {}
            conn.request(
                "GET" if body is None else "POST", "/api/" + path, body, {**hdr, **(headers or {})}
            )
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.status, want, raw[:200])
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("X-Frame-Options"), "DENY")
            if csv_file:
                self.assertIn("gutan-book.csv", response.getheader("Content-Disposition"))
                return raw.decode("utf-8-sig")
            return json.loads(raw)
        finally:
            conn.close()

    def test_default_state_no_personal_data_and_revision_delta(self):
        state = self.request("state")
        self.assertTrue(state["meta"]["offline"])
        self.assertEqual(state["meta"]["asof"], self.seed["asof"])
        self.assertFalse(state["bot"]["enabled"])
        self.assertFalse(state["settings"]["push"])
        self.assertTrue(state["settings"]["ai"])
        self.assertIsNone(state["settings"]["capital"])
        self.assertIsNone(state["paper"]["capital"])
        self.assertEqual({r["code"] for r in state["rows"]}, {"000001", "600000"})
        self.request("book", {"code": "000001", "name": "随意名称"})
        delta = self.request("state?revision=" + str(state["revision"]))
        self.assertNotIn("rows", delta)
        self.assertEqual(delta["book"]["000001"]["name"], self.server.engine.rows["000001"]["name"])

    def test_local_request_contract(self):
        for hdr in (
            {"Origin": "https://example.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Host": "example.invalid"},
            {"X-Gutan": ""},
            {"Content-Type": "text/plain"},
        ):
            with self.subTest(headers=hdr):
                self.assertIn("error", self.request("settings", {"push": True}, 403, hdr))
        self.assertFalse(self.request("state")["settings"]["push"])
        self.assertIn("error", self.request("book", ["000001"], 400))
        self.assertIn("error", self.request("invalid-endpoint", want=404))

    def test_external_navigation_only_to_static_shell(self):
        headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "document"}
        self.request("state", want=403, headers=headers)
        self.request("chat", {"text": "研判 市场"}, want=403, headers=headers)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=2)
        self.addCleanup(connection.close)
        connection.request("GET", "/", headers=headers)
        res = connection.getresponse()
        self.assertEqual(res.status, 200)
        self.assertIn(b"<!doctype html>", res.read())
        self.assertEqual(res.getheader("Cross-Origin-Opener-Policy"), "same-origin")

    def test_book_plan_update_validate_and_remove(self):
        plan = {"code": "000001", "entry": 10, "target": 11, "stop": 9, "cost": 10, "shares": 100}
        self.request("book", plan)
        for change in ({"shares": 3.4}, {"target": 8}, {"above": 9, "below": 10}, {"cost": None}):
            self.request("book", {"code": "000001", **change}, 400)
        self.request("book", {"code": "300001"}, 400)
        actual = self.request("state")["book"]["000001"]
        self.assertEqual({k: actual[k] for k in plan}, plan)
        self.request("remove", {"code": "000001"})
        self.assertEqual(self.request("state")["book"], {})

    def test_import_is_atomic_and_csv_export_is_safe(self):
        header = "\ufeff证券代码,成本价,持仓数量,备注\n"
        text = header + "1,10,200,=1+2\n600000,9,500,观察\n"
        self.assertEqual(self.request("import", {"text": text})["count"], 2)
        before = self.request("state")["book"]
        for bad in ("1,9,100,新\n600000,8,-1,错", "1,9,100,新\n000001,8,100,重复", "300001,8,100,超范围"):
            self.request("import", {"text": header + bad}, 400)
            self.assertEqual(self.request("state")["book"], before)
        exported = self.request("book.csv", csv_file=True)
        rows = {r["code"]: r for r in csv.DictReader(io.StringIO(exported))}
        self.assertEqual(rows["000001"]["note"], "'=1+2")
        self.assertEqual(rows["600000"]["shares"], "500")

    def test_offline_no_network_for_refresh_detail_notices_and_trend(self):
        with (
            patch.object(engine.market, "snapshot") as snapshot,
            patch.object(engine.market, "history") as hist,
            patch.object(engine, "fetch_notices") as notices,
        ):
            self.assertFalse(self.request("refresh", {})["started"])
            self.assertTrue(self.request("detail?code=000001")["warning"])
            self.assertTrue(self.request("notices?code=000001")["error"])
            self.request("trend?code=000001", want=400)
            self.request("detail?code=688001", want=400)
            for mock in (snapshot, hist, notices):
                mock.assert_not_called()

    def test_settings_and_scenarios_do_not_inject_capital(self):
        self.request("settings", {"capital": 200000, "radar": True})
        self.assertFalse(self.request("settings", {"ai": False})["ai"])
        self.assertFalse(self.request("state")["settings"]["ai"])
        for bad in (
            {"capital": "NaN"},
            {"capital": -1},
            {"capital": True},
            {"push": "false"},
            {"ai": "true"},
        ):
            self.request("settings", bad, 400)
        trial = {"entry": 10, "stop": 9.8, "target": 10.4, "shares": 2000}
        result = self.request("simulate", trial)
        self.assertEqual(
            (result["weight"], result["loss"], result["gain"], result["ratio"]), (10, 400, 800, 2)
        )
        self.request("simulate", {**trial, "stop": 10}, 400)
        self.assertIsNone(self.request("state")["paper"]["capital"])

    def test_paper_ledger_is_separate_and_rejects_intraday_resale(self):
        self.request("paper", {"op": "init", "capital": 100000})
        trade = {"code": "000001", "shares": 100}
        self.request("paper", {"op": "buy", "price": 0.01, "asof": "2000-01-01 09:30:00", **trade}, 400)
        buy = self.request("paper", {"op": "buy", "price": 0.01, **trade})
        self.assertEqual(buy["positions"][0]["price"], self.server.engine.rows["000001"]["price"])
        self.assertEqual(buy["positions"][0]["available"], 0)
        self.request("paper", {"op": "sell", **trade}, 400)
        state = self.request("state")
        self.assertEqual(state["book"], {})
        self.assertEqual(len(state["paper"]["trades"]), 1)

    def test_chat_and_notes_share_storage(self):
        self.request("chat", {"text": "持仓 000001 10.2 100"})
        self.request("note", {"code": "000001", "note": "观察价格"})
        self.request("note", {"code": "000001", "note": "   "}, 400)
        state = self.request("state")
        self.assertEqual(state["book"]["000001"]["shares"], 100)
        self.assertEqual(len(state["journal"]), 1)
        self.assertEqual(state["journal"][0]["price"], self.server.engine.rows["000001"]["price"])


if __name__ == "__main__":
    unittest.main()
