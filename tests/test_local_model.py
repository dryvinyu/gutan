"""No model, SDK or network required."""

from unittest import TestCase
from unittest.mock import patch
import json
import os
import time
import local_model as lm


MODEL = "test:local"
ITEM = {"name": MODEL, "size": 10**9, "details": {"format": "gguf"}}
TAGS = {"models": [ITEM]}
ANSWER = {"done": True, "message": {"role": "assistant", "content": "信息不足，无法判断"}}


@patch.dict(os.environ, {"GUTAN_MODEL": MODEL})
class LocalModelTests(TestCase):
    @patch("local_model.http.client.HTTPConnection")
    def test_disabled_and_cloud(self, connect):
        for model in ("", "q:cloud", "m-cloud:latest", "https://other"):
            os.environ["GUTAN_MODEL"] = model
            with self.assertRaises(ValueError):
                lm.explain("走势", "昨日行情")
        connect.assert_not_called()

    @patch("local_model.http.client.HTTPConnection")
    def test_success(self, connect):
        conn = connect.return_value
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.side_effect = [json.dumps(TAGS), json.dumps(ANSWER)]
        self.assertEqual(lm.explain("走势", "昨日行情"), "信息不足，无法判断")
        for call in connect.call_args_list:
            self.assertEqual(call.args, ("127.0.0.1", 11434))
            self.assertGreater(call.kwargs["timeout"], 0)
        method, url, payload, _ = conn.request.call_args.args
        self.assertEqual((method, url), ("POST", "/api/chat"))
        self.assertNotIn("tools", json.loads(payload))
        self.assertFalse(json.loads(payload)["stream"])
        self.assertIn("昨日行情", json.loads(payload)["messages"][1]["content"])

    @patch("local_model.http.client.HTTPConnection")
    def test_no_redirect(self, connect):
        connect.return_value.getresponse.return_value.status = 307
        with self.assertRaises(ValueError):
            lm.explain("走势", "昨日行情")
        self.assertEqual(connect.call_count, 1)

    @patch("local_model._request")
    def test_reject_remote_models(self, request):
        for change in ({"remote_host": "https://other"}, {"remote_model": "cloud"}, {"size": 5}):
            request.return_value = {"models": [{**ITEM, **change}]}
            with self.assertRaises(ValueError):
                lm.explain("走势", "昨日行情")
        self.assertEqual(request.call_count, 3)

    @patch("local_model._request")
    def test_reject_advice_and_bad_reply(self, request):
        for response in ({"done": True, "message": {"role": "assistant", "content": "加仓"}}, {}, None):
            request.side_effect = [TAGS, response]
            with self.assertRaises(ValueError):
                lm.explain("走势", "昨日行情")

    @patch("local_model._DEADLINE", 0.03)
    @patch("local_model._request")
    def test_slow_server(self, request):
        request.side_effect = lambda *args: time.sleep(0.15)
        with self.assertRaisesRegex(ValueError, "超时"):
            lm.explain("走势", "昨日行情")
        self.assertTrue(lm._BUSY.acquire(timeout=1))
        lm._BUSY.release()
