"""Meta "Lead" for brand-new texters: payload shape, once per number, off unless configured, token never logged."""
import asyncio
import hashlib
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("TELEGRAM_TOKEN", "fake-token")
os.environ.setdefault("ANTHROPIC_API_KEY", "fake-key")
os.environ.setdefault("BLOOIO_API_KEY", "fake-blooio-key")

import httpx

import billing_db
import meta_capi

ENV = {"META_PIXEL_ID": "123", "META_CAPI_TOKEN": "SECRET-TOKEN", "META_TEST_EVENT_CODE": ""}
sha = lambda v: hashlib.sha256(v.encode()).hexdigest()


def run(coro):
    return asyncio.run(coro)


class PayloadTests(unittest.TestCase):
    def test_phone_is_hashed_digits_with_country_code(self):
        ev = meta_capi.build_lead_event("+1 (317) 555-0101", "abc" * 20, now=1000)
        self.assertEqual(ev["event_name"], "Lead")
        self.assertEqual(ev["event_time"], 1000)
        self.assertEqual(ev["user_data"]["ph"], [sha("13175550101")])
        self.assertEqual(ev["user_data"]["country"], [sha("us")])
        self.assertNotIn("3175550101", json.dumps(ev))  # raw number never leaves the bot

    def test_ten_digit_number_gets_us_prefix(self):
        self.assertEqual(meta_capi.phone_digits("3175550101"), "13175550101")

    def test_event_id_is_stable_per_number(self):
        a = meta_capi.build_lead_event("+13175550101", "f" * 64)
        b = meta_capi.build_lead_event("+13175550101", "f" * 64)
        self.assertEqual(a["event_id"], b["event_id"])


class SendTests(unittest.TestCase):
    def setUp(self):
        self.seen = []

        def handler(request):
            self.seen.append(request)
            return httpx.Response(200, json={"events_received": 1})

        self.transport = httpx.MockTransport(handler)

    def test_off_without_settings(self):
        with patch.dict(os.environ, {"META_PIXEL_ID": "", "META_CAPI_TOKEN": ""}):
            self.assertFalse(meta_capi.enabled())
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, transport=self.transport)))
        self.assertEqual(self.seen, [])

    def test_posts_to_the_pixel_and_token_stays_out_of_logs(self):
        with patch.dict(os.environ, ENV), self.assertLogs("meta_capi", level="INFO") as logs:
            ok = run(meta_capi.send_lead("+13175550101", "f" * 64, transport=self.transport))
        self.assertTrue(ok)
        self.assertEqual(self.seen[0].url.path, "/v21.0/123/events")
        self.assertNotIn("SECRET-TOKEN", str(self.seen[0].url))
        body = json.loads(self.seen[0].content)
        self.assertEqual(body["data"][0]["event_name"], "Lead")
        self.assertNotIn("test_event_code", body)
        self.assertNotIn("SECRET-TOKEN", "\n".join(logs.output))

    def test_test_event_code_is_passed_through(self):
        with patch.dict(os.environ, {**ENV, "META_TEST_EVENT_CODE": "TEST123"}):
            run(meta_capi.send_lead("+13175550101", "f" * 64, transport=self.transport))
        self.assertEqual(json.loads(self.seen[0].content)["test_event_code"], "TEST123")

    def test_meta_error_returns_false_without_raising(self):
        bad = httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"message": "nope"}}))
        with patch.dict(os.environ, ENV), self.assertLogs("meta_capi", level="WARNING") as logs:
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, transport=bad)))
        self.assertNotIn("SECRET-TOKEN", "\n".join(logs.output))

    def test_network_error_returns_false_without_raising(self):
        def boom(request):
            raise httpx.ConnectError("down")
        with patch.dict(os.environ, ENV):
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, transport=httpx.MockTransport(boom))))


class OncePerNumberTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        billing_db.configure(Path(self.tmp.name) / "billing.db")
        billing_db._initialized = False
        run(billing_db.init_db())

    def tearDown(self):
        billing_db._initialized = False
        self.tmp.cleanup()

    def test_claim_is_true_only_once(self):
        self.assertTrue(run(billing_db.claim_meta_lead("h1")))
        self.assertFalse(run(billing_db.claim_meta_lead("h1")))
        self.assertTrue(run(billing_db.claim_meta_lead("h2")))

    def test_bot_reports_each_number_once(self):
        import tanya_bot
        calls = []

        async def fake_send(phone, ph):
            calls.append(ph)
            return True

        with patch.dict(os.environ, ENV), patch.object(meta_capi, "send_lead", fake_send):
            run(tanya_bot.report_new_texter_to_meta("+13175550101", "hashA"))
            run(tanya_bot.report_new_texter_to_meta("+13175550101", "hashA"))
            run(tanya_bot.report_new_texter_to_meta("+13175550102", "hashB"))
        self.assertEqual(calls, ["hashA", "hashB"])

    def test_bot_does_nothing_when_meta_is_not_configured(self):
        import tanya_bot
        with patch.dict(os.environ, {"META_PIXEL_ID": "", "META_CAPI_TOKEN": ""}):
            run(tanya_bot.report_new_texter_to_meta("+13175550101", "hashC"))
        # nothing claimed, so turning Meta on later still reports this number's first text... (only if new)
        self.assertTrue(run(billing_db.claim_meta_lead("hashC")))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
