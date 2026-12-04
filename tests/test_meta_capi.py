"""Meta "Lead" for every brand-new number: ref code parsing, ad-click endpoint, matching a text to the
one recent ad tap (never a guess), once per number, off unless configured, the code never reaches
Tanya, and the token never leaks."""
import asyncio
import hashlib
import json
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
from fastapi.testclient import TestClient

import billing_db
import meta_capi
import tanya_bot

ENV = {"META_PIXEL_ID": "123", "META_CAPI_TOKEN": "SECRET-TOKEN", "META_TEST_EVENT_CODE": ""}
OFF = {"META_PIXEL_ID": "", "META_CAPI_TOKEN": ""}
CLICK = {"fbc": "fb.1.1700000000000.AbCdEf", "fbp": "fb.1.1700000000000.123", "ip": "1.2.3.4",
         "user_agent": "Mozilla/5.0 (iPhone)", "url": "https://tanya-talk.com/?fbclid=AbCdEf"}
sha = lambda v: hashlib.sha256(v.encode()).hexdigest()


def run(coro):
    return asyncio.run(coro)


class TempDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        billing_db.configure(Path(self.tmp.name) / "billing.db")
        billing_db._initialized = False
        run(billing_db.init_db())

    def tearDown(self):
        billing_db._initialized = False
        self.tmp.cleanup()


class RefCodeTests(unittest.TestCase):
    def test_code_is_pulled_out_and_text_cleaned(self):
        self.assertEqual(meta_capi.extract_ref_code("hey tanya (ref 7KQ2M)"), ("7KQ2M", "hey tanya"))
        self.assertEqual(meta_capi.extract_ref_code("Hey Tanya (Ref 7kq2m)"), ("7KQ2M", "Hey Tanya"))

    def test_normal_messages_are_untouched(self):
        for text in ("hey tanya", "my ref is great", "I need a referee", "ref 12345"):
            self.assertEqual(meta_capi.extract_ref_code(text), (None, text))


class PayloadTests(unittest.TestCase):
    def test_without_a_click_it_is_a_chat_event_with_the_hashed_phone(self):
        ev = meta_capi.build_lead_event("+13175550101", "f" * 64, None, now=1000)
        self.assertEqual(ev["action_source"], "chat")
        self.assertNotIn("event_source_url", ev)
        self.assertEqual(ev["user_data"], {"ph": [sha("13175550101")], "country": [sha("us")]})

    def test_lead_is_a_website_event_tied_to_the_ad_click(self):
        ev = meta_capi.build_lead_event("+1 (317) 555-0101", "abc" * 20, CLICK, now=1000)
        self.assertEqual(ev["event_name"], "Lead")
        self.assertEqual(ev["action_source"], "website")
        self.assertEqual(ev["event_source_url"], CLICK["url"])
        ud = ev["user_data"]
        self.assertEqual(ud["fbc"], CLICK["fbc"])
        self.assertEqual(ud["fbp"], CLICK["fbp"])
        self.assertEqual(ud["client_user_agent"], CLICK["user_agent"])
        self.assertEqual(ud["ph"], [sha("13175550101")])
        self.assertNotIn("3175550101", json.dumps(ev))  # raw number never leaves the bot

    def test_event_id_is_stable_per_number(self):
        a = meta_capi.build_lead_event("+13175550101", "f" * 64, CLICK)
        b = meta_capi.build_lead_event("+13175550101", "f" * 64, CLICK)
        self.assertEqual(a["event_id"], b["event_id"])


class SendTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.transport = httpx.MockTransport(lambda r: (self.seen.append(r), httpx.Response(200, json={"events_received": 1}))[1])

    def test_off_without_settings(self):
        with patch.dict(os.environ, OFF):
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, CLICK, transport=self.transport)))
        self.assertEqual(self.seen, [])

    def test_token_is_in_the_body_never_the_url_or_logs(self):
        with patch.dict(os.environ, ENV), self.assertLogs("meta_capi", level="INFO") as logs:
            self.assertTrue(run(meta_capi.send_lead("+13175550101", "f" * 64, CLICK, transport=self.transport)))
        req = self.seen[0]
        self.assertEqual(req.url.path, "/v21.0/123/events")
        self.assertNotIn("SECRET-TOKEN", str(req.url))
        self.assertNotIn("SECRET-TOKEN", "\n".join(logs.output))
        self.assertNotIn("test_event_code", json.loads(req.content))

    def test_test_event_code_is_passed_through(self):
        with patch.dict(os.environ, {**ENV, "META_TEST_EVENT_CODE": "TEST123"}):
            run(meta_capi.send_lead("+13175550101", "f" * 64, CLICK, transport=self.transport))
        self.assertEqual(json.loads(self.seen[0].content)["test_event_code"], "TEST123")

    def test_meta_or_network_errors_never_raise(self):
        bad = httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"message": "nope"}}))
        def boom(r):
            raise httpx.ConnectError("down")
        with patch.dict(os.environ, ENV):
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, CLICK, transport=bad)))
            self.assertFalse(run(meta_capi.send_lead("+13175550101", "f" * 64, CLICK, transport=httpx.MockTransport(boom))))


class AdOnlyReportTests(TempDB):
    def setUp(self):
        super().setUp()
        self.sent = []

        async def fake_send(phone, ph, click):
            self.sent.append((ph, (click or {}).get("fbc")))
            return True

        self.p = patch.object(meta_capi, "send_lead", fake_send)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def report(self, ph, code, was_new=True, phone="+13175550101"):
        run(tanya_bot.report_ad_text_to_meta(phone, ph, code, was_new))

    def tap(self, code, fbc):
        run(billing_db.save_ad_click(code, fbc, None, "1.2.3.4", "Mozilla/5.0 (iPhone)", "https://tanya-talk.com/"))

    def test_ad_visitor_first_text_is_reported_once(self):
        run(billing_db.save_ad_click("7KQ2M", CLICK["fbc"], CLICK["fbp"], CLICK["ip"], CLICK["user_agent"], CLICK["url"]))
        with patch.dict(os.environ, ENV):
            self.report("hashA", "7KQ2M")
            self.report("hashA", "7KQ2M")
        self.assertEqual(self.sent, [("hashA", CLICK["fbc"])])

    def test_unknown_code_is_reported_by_phone_only(self):
        with patch.dict(os.environ, ENV):
            self.report("hashB", "ZZZZZ")
        self.assertEqual(self.sent, [("hashB", None)])

    def test_new_texter_without_code_matches_the_one_recent_tap(self):
        self.tap("AAAAA", "fb.1.1.one")
        self.tap("BBBBB", "fb.1.1.one")  # same visitor tapped twice
        with patch.dict(os.environ, ENV):
            self.report("hashF", None)
            self.report("hashG", None)  # the tap was used up: next texter is phone only
        self.assertEqual(self.sent, [("hashF", "fb.1.1.one"), ("hashG", None)])

    def test_two_visitors_tapping_at_once_are_never_guessed(self):
        self.tap("AAAAA", "fb.1.1.one")
        self.tap("BBBBB", "fb.1.1.two")
        with patch.dict(os.environ, ENV):
            self.report("hashH", None)
        self.assertEqual(self.sent, [("hashH", None)])

    def test_old_taps_are_not_matched(self):
        self.tap("AAAAA", "fb.1.1.one")
        async def age():
            async with billing_db._conn() as db:
                await db.execute("UPDATE ad_clicks SET created_at = datetime('now', '-20 minutes')")
                await db.commit()
        run(age())
        with patch.dict(os.environ, ENV):
            self.report("hashI", None)
        self.assertEqual(self.sent, [("hashI", None)])

    def test_code_click_is_not_reused_for_the_next_texter(self):
        self.tap("7KQ2M", "fb.1.1.one")
        with patch.dict(os.environ, ENV):
            self.report("hashJ", "7KQ2M")
            self.report("hashK", None)
        self.assertEqual(self.sent, [("hashJ", "fb.1.1.one"), ("hashK", None)])

    def test_email_senders_are_never_reported(self):
        with patch.dict(os.environ, ENV):
            self.report("hashL", None, phone="mike@example.com")
        self.assertEqual(self.sent, [])

    def test_number_that_texted_before_is_not_reported(self):
        run(billing_db.save_ad_click("7KQ2M", CLICK["fbc"], None, None, None, None))
        with patch.dict(os.environ, ENV):
            self.report("hashC", "7KQ2M", was_new=False)
        self.assertEqual(self.sent, [])

    def test_nothing_is_sent_while_meta_is_off(self):
        run(billing_db.save_ad_click("7KQ2M", CLICK["fbc"], None, None, None, None))
        with patch.dict(os.environ, OFF):
            self.report("hashD", "7KQ2M")
        self.assertEqual(self.sent, [])

    def test_click_older_than_7_days_is_not_attached(self):
        run(billing_db.save_ad_click("7KQ2M", CLICK["fbc"], None, None, None, None))
        async def age():
            async with billing_db._conn() as db:
                await db.execute("UPDATE ad_clicks SET created_at = datetime('now', '-8 days')")
                await db.commit()
        run(age())
        with patch.dict(os.environ, ENV):
            self.report("hashE", "7KQ2M")
        self.assertEqual(self.sent, [("hashE", None)])


class AdClickEndpointTests(TempDB):
    def setUp(self):
        super().setUp()
        self.client = TestClient(tanya_bot._fastapi_app)  # no `with`: skips the bot's startup work

    def post(self, body, secret="S3CRET"):
        return self.client.post("/meta/ad-click", json=body, headers={"X-Click-Secret": secret})

    def test_registers_a_click_with_the_right_secret(self):
        with patch.dict(os.environ, {"AD_CLICK_SECRET": "S3CRET"}):
            r = self.post({"code": "7kq2m", "fbc": CLICK["fbc"], "fbp": CLICK["fbp"], "url": CLICK["url"]})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(run(billing_db.get_ad_click("7KQ2M"))["fbc"], CLICK["fbc"])

    def test_wrong_secret_is_refused(self):
        with patch.dict(os.environ, {"AD_CLICK_SECRET": "S3CRET"}):
            self.assertEqual(self.post({"code": "7KQ2M", "fbc": CLICK["fbc"]}, secret="nope").status_code, 401)
        self.assertIsNone(run(billing_db.get_ad_click("7KQ2M")))

    def test_endpoint_is_off_without_a_secret(self):
        with patch.dict(os.environ, {"AD_CLICK_SECRET": ""}):
            self.assertEqual(self.post({"code": "7KQ2M", "fbc": CLICK["fbc"]}).status_code, 404)

    def test_bad_code_or_missing_click_id_is_refused(self):
        with patch.dict(os.environ, {"AD_CLICK_SECRET": "S3CRET"}):
            self.assertEqual(self.post({"code": "12345", "fbc": CLICK["fbc"]}).status_code, 400)
            self.assertEqual(self.post({"code": "7KQ2M", "fbc": ""}).status_code, 400)


class WebhookTests(TempDB):
    def test_ref_code_is_stripped_before_tanya_sees_the_text(self):
        seen_text, reported = [], []

        async def fake_handle(phone, text):
            seen_text.append(text)

        async def fake_report(phone, ph, code, was_new):
            reported.append((code, was_new))

        payload = {"data": {"sender": "+13175550101", "text": "hey tanya (ref 7KQ2M)"}}
        with patch.dict(os.environ, ENV), \
             patch.object(tanya_bot, "VAULT_PATH", self.tmp.name), \
             patch.object(tanya_bot, "verify_blooio_signature", return_value=True), \
             patch.object(tanya_bot, "handle_inbound_message", fake_handle), \
             patch.object(tanya_bot, "report_ad_text_to_meta", fake_report):
            async def go():
                client = httpx.AsyncClient(transport=httpx.ASGITransport(app=tanya_bot._fastapi_app), base_url="http://bot")
                r = await client.post("/webhook", json=payload, headers={"x-blooio-event": "message.received"})
                await asyncio.sleep(0.05)
                await client.aclose()
                return r
            r = run(go())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen_text, ["hey tanya"])
        self.assertEqual(reported, [("7KQ2M", True)])

    def test_plain_text_from_a_new_number_is_reported_without_a_code(self):
        reported = []

        async def fake_handle(phone, text):
            pass

        async def fake_report(phone, ph, code, was_new):
            reported.append((code, was_new))

        with patch.dict(os.environ, ENV), \
             patch.object(tanya_bot, "verify_blooio_signature", return_value=True), \
             patch.object(tanya_bot, "handle_inbound_message", fake_handle), \
             patch.object(tanya_bot, "VAULT_PATH", self.tmp.name), \
             patch.object(tanya_bot, "report_ad_text_to_meta", fake_report):
            async def go():
                client = httpx.AsyncClient(transport=httpx.ASGITransport(app=tanya_bot._fastapi_app), base_url="http://bot")
                await client.post("/webhook", json={"data": {"sender": "+13175550101", "text": "hey tanya"}},
                                  headers={"x-blooio-event": "message.received"})
                await asyncio.sleep(0.05)
                await client.aclose()
            run(go())
        self.assertEqual(reported, [(None, True)])

    def test_returning_client_is_not_reported(self):
        reported = []

        async def fake_handle(phone, text):
            pass

        async def fake_report(*a):
            reported.append(a)

        ph = tanya_bot.phone_to_hash("+13175550101")
        (Path(self.tmp.name) / "02-Client-Sessions" / ph).mkdir(parents=True)
        with patch.dict(os.environ, ENV), \
             patch.object(tanya_bot, "verify_blooio_signature", return_value=True), \
             patch.object(tanya_bot, "handle_inbound_message", fake_handle), \
             patch.object(tanya_bot, "VAULT_PATH", self.tmp.name), \
             patch.object(tanya_bot, "report_ad_text_to_meta", fake_report):
            async def go():
                client = httpx.AsyncClient(transport=httpx.ASGITransport(app=tanya_bot._fastapi_app), base_url="http://bot")
                await client.post("/webhook", json={"data": {"sender": "+13175550101", "text": "hey tanya"}},
                                  headers={"x-blooio-event": "message.received"})
                await asyncio.sleep(0.05)
                await client.aclose()
            run(go())
        self.assertEqual(reported, [])

    def test_plain_text_is_untouched_and_not_reported_while_meta_is_off(self):
        seen_text, reported = [], []

        async def fake_handle(phone, text):
            seen_text.append(text)

        async def fake_report(*a):
            reported.append(a)

        with patch.dict(os.environ, OFF), \
             patch.object(tanya_bot, "verify_blooio_signature", return_value=True), \
             patch.object(tanya_bot, "handle_inbound_message", fake_handle), \
             patch.object(tanya_bot, "report_ad_text_to_meta", fake_report):
            async def go():
                client = httpx.AsyncClient(transport=httpx.ASGITransport(app=tanya_bot._fastapi_app), base_url="http://bot")
                await client.post("/webhook", json={"data": {"sender": "+13175550101", "text": "hey tanya"}},
                                  headers={"x-blooio-event": "message.received"})
                await asyncio.sleep(0.05)
                await client.aclose()
            run(go())
        self.assertEqual(seen_text, ["hey tanya"])
        self.assertEqual(reported, [])


if __name__ == "__main__":
    unittest.main()
