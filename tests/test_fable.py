"""Provider, secret-handling and cost tests. The real provider is unreachable in this suite."""

from pathlib import Path
import json
import os
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch

import fable


FAKE = "example-local-fixture-only"


def response(value="摘要"):
    return {
        "content": [{"type": "thinking", "thinking": "not for the user"}, {"type": "text", "text": value}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 17, "output_tokens": 4, "cost": {"amount": "0.00012", "currency": "cny"}},
    }


class ProviderTests(unittest.TestCase):
    def setUp(self):
        td = TemporaryDirectory()
        self.addCleanup(td.cleanup)
        home = Path(td.name)
        self.path = home / ".env"
        self.settings = home / "app" / "fable.json"
        for p in (
            patch.dict(os.environ, {fable.KEY: FAKE, "GUTAN_OFFLINE": "0", "GUTAN_FABLE_ENABLED": "1"}),
            patch.object(fable, "CONFIG", self.settings),
            patch("socket.socket.connect", side_effect=AssertionError("no networking in tests")),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.client = fable.Client()

    def call(self, question="公开资料"):
        return self.client.run("总控", {"市场分析": question}, lambda t: {"总控": t})

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_bind_is_reference_only_isolated_without_shell(self):
        os.environ.pop(fable.KEY)
        self.path.write_text(
            "UNRELATED=value\nDOT=$(touch never)\nexport SKYPRODUCTION_API_KEY = '" + FAKE + "' # test\n"
        )
        self.path.chmod(0o600)
        fable.bind_file(self.path)
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(FAKE, self.settings.read_text())
        self.assertEqual(json.loads(self.settings.read_text()), {"env_file": str(self.path)})
        self.assertEqual(fable._credential(), FAKE)
        self.assertNotIn("UNRELATED", os.environ)
        self.assertNotIn(str(self.path), str(self.client.status()))
        self.path.write_text("SKYPRODUCTION_API_KEY=replaced-value\n")
        self.assertEqual(fable._credential(), "replaced-value")
        self.path.chmod(0o644)
        self.assertFalse(self.client.status()["ready"])
        self.path.unlink()
        self.assertFalse(self.client.status()["ready"])

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_symlink_and_insecure_config_rejected(self):
        os.environ.pop(fable.KEY)
        self.path.write_text("SKYPRODUCTION_API_KEY=" + FAKE)
        self.path.chmod(0o600)
        ref = self.path.with_name("symlink")
        ref.symlink_to(self.path)
        with self.assertRaises(OSError):
            fable.bind_file(ref)
        fable.bind_file(self.path)
        self.settings.chmod(0o640)
        self.assertFalse(self.client.status()["ready"])

    def test_offline_and_disabled_precede_credential_access(self):
        with patch.object(fable, "_private") as read, patch.object(fable, "_post") as http:
            for key, value in [("GUTAN_OFFLINE", "1"), ("GUTAN_FABLE_ENABLED", "0")]:
                with patch.dict(os.environ, {key: value}):
                    os.environ.pop(fable.KEY)
                    self.assertFalse(self.client.status()["ready"])
                    with self.assertRaises(fable.Unavailable):
                        self.call()
            self.assertFalse(self.client.status(True)["ready"])
            read.assert_not_called()
            http.assert_not_called()

    def test_contract_and_receipt(self):
        with patch("fable.http.client.HTTPSConnection") as conn:
            link = conn.return_value
            resp = link.getresponse.return_value
            resp.status = 200
            resp.read.return_value = json.dumps(response()).encode()
            result, usage, cached = self.call()
            self.assertFalse(cached)
            self.assertEqual(result, {"总控": "摘要"})
            self.assertEqual(
                usage, {"input_tokens": 17, "output_tokens": 4, "cost": 0.00012, "currency": "CNY"}
            )
            conn.assert_called_once_with("api-v6.skyproduction.ai", timeout=fable.DEADLINE)
            args, kwargs = link.request.call_args
            self.assertEqual(args[:2], ("POST", "/openapi/v1/messages"))
            sent = json.loads(args[2])
            self.assertEqual(set(sent), {"system", "model", "messages", "max_tokens"})
            self.assertEqual(sent["model"], "sky-llm-4-5.2-fable")
            self.assertEqual(sent["messages"][0]["role"], "user")
            self.assertNotIn(FAKE, str(sent))
            self.assertEqual(kwargs["headers"]["anthropic-version"], "2023-06-01")
            self.assertEqual(kwargs["headers"]["x-api-key"], FAKE)
            self.assertRegex(kwargs["headers"]["Idempotency-Key"], "^[0-9a-f-]{36}$")
            link.close.assert_called_once()
            self.assertTrue(self.client.status()["last"]["ok"])
            self.assertNotIn(FAKE, str(self.client.status()))

    def test_redirect_429_and_large_return_no_retries_no_server_error_text(self):
        for status in [302, 401, 402, 403, 429, 503, 200]:
            with self.subTest(status=status), patch("fable.http.client.HTTPSConnection") as conn:
                reply = conn.return_value.getresponse.return_value
                reply.status = status
                reply.read.return_value = b"x" * (fable.LIMIT + 1)
                with self.assertRaises(fable.Unavailable) as raised:
                    self.call()
                self.assertNotIn(FAKE, str(raised.exception))
                self.assertEqual(conn.return_value.request.call_count, 1)
                if status != 200:
                    reply.read.assert_not_called()

    def test_incomplete_or_untrusted_results_are_not_exposed(self):
        cases = [
            {},
            None,
            {**response(), "stop_reason": "max_tokens"},
            response(""),
            response("<think>private"),
            response("https://untrusted.invalid"),
            response(FAKE),
            {**response(), "content": [{"type": "tool_use", "name": "execute"}]},
        ]
        for item in cases:
            with patch.object(fable, "_post", return_value=item) as provider:
                with self.assertRaises(fable.Unavailable) as info:
                    self.call()
                self.assertNotIn(FAKE, str(info.exception))
                provider.assert_called_once()
        with patch.object(fable, "_post", side_effect=OSError(FAKE)):
            with self.assertRaises(fable.Unavailable):
                self.call()
            self.assertNotIn(FAKE, str(self.client.status()))

    def test_reuse_only_identical_public_facts_and_credential(self):
        with patch.object(fable, "_post", return_value=response()) as provider:
            first, _, _ = self.call()
            first["总控"] = "edited"
            second, _, cached = self.call()
            self.assertTrue(cached)
            self.assertEqual(second["总控"], "摘要")
            self.call("变化")
            os.environ[fable.KEY] = "alternate-fixture"
            self.call()
            self.assertEqual(provider.call_count, 3)
            with patch.object(fable, "CACHE_SECONDS", 0):
                self.call()
                self.assertEqual(provider.call_count, 4)

    def test_concurrent_requests_rejected_while_first_pending(self):
        entered = Event()
        finish = Event()

        def slow(*args):
            entered.set()
            finish.wait(2)
            return response()

        results = []
        with patch.object(fable, "_post", side_effect=slow) as provider:
            t = Thread(target=lambda: results.append(self.call()))
            t.start()
            self.assertTrue(entered.wait(1))
            try:
                with self.assertRaisesRegex(fable.Unavailable, "重复"):
                    self.call()
            finally:
                finish.set()
                t.join(2)
            self.assertEqual(len(results), 1)
            provider.assert_called_once()

    def test_timeout_and_no_implicit_retry(self):
        with (
            patch.object(fable, "DEADLINE", 0.01),
            patch.object(
                fable, "_post", side_effect=lambda *a: (time.sleep(0.05), response())[1]
            ) as provider,
        ):
            with self.assertRaisesRegex(fable.Unavailable, "超时"):
                self.call()
            time.sleep(0.09)
            self.assertFalse(self.client.status()["last"]["ok"])
            self.assertFalse(self.client.status()["busy"])
            provider.assert_called_once()

    def test_incomplete_receipt_kept_without_unverified_text_or_retry(self):
        reply = {**response("partial-proprietary-data"), "stop_reason": "max_tokens"}
        with patch.object(fable, "_post", return_value=reply) as api:
            with self.assertRaisesRegex(fable.Unavailable, "输出上限"):
                self.call()
            last = self.client.status()["last"]
            self.assertEqual(last["usage"]["output_tokens"], 4)
            self.assertEqual(last["max_tokens"], 8192)
            self.assertEqual(last["stop_reason"], "max_tokens")
            self.assertNotIn("partial-proprietary-data", str(last))
            api.assert_called_once()

    def test_smaller_limit_supported_and_overspend_guard(self):
        with patch.object(fable, "_post", return_value=response()) as api:
            for value in ("0", "8193", "unexpected"):
                with (
                    patch.dict(os.environ, GUTAN_FABLE_MAX_TOKENS=value),
                    self.assertRaises(fable.Unavailable),
                ):
                    self.call()
            api.assert_not_called()
            with patch.dict(os.environ, GUTAN_FABLE_MAX_TOKENS="4096"):
                self.call()
                self.assertEqual(json.loads(api.call_args.args[1])["max_tokens"], 4096)

    def test_unknown_currency_not_invented(self):
        self.assertEqual(fable._receipt({"usage": {"cost": "0.41"}}), {"cost": 0.41})
        self.assertEqual(fable._receipt({"usage": {"cost": "nan"}}), {})
        self.assertEqual(fable._receipt({"usage": {"cost": -1, "input_tokens": "bad"}}), {})
        self.assertEqual(
            fable._receipt({"usage": {"cost": 0, "currency": "usd"}}), {"cost": 0.0, "currency": "USD"}
        )
