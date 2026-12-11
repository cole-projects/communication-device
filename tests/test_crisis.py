#!/usr/bin/env python3
"""
A crisis text always gets a real answer: no paywall, sign-off, delete/cancel prompt or welcome note.

Run: cd "Communication Device" && python3 tests/test_crisis.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BLOOIO_API_KEY", "test-blooio-key")

import crisis  # noqa: E402
import tanya_bot as tb  # noqa: E402

REPLY = "I'm really glad you told me. You can call or text 988 any time."
STATE = ("conversations", "session_numbers", "session_files", "session_profiles", "session_outlines",
         "pending_first_message_opener", "awaiting_contact_save", "awaiting_stripe_confirmation",
         "awaiting_delete_confirmation", "free_trial_user_msg_count", "free_trial_completed",
         "free_trial_90_warned", "paid_tanyatalk_access", "client_names", "awaiting_topup_confirmation")


class Resp:
    def __init__(self, text):
        self.content = [type("B", (), {"text": text})()]
        self.usage = type("U", (), {"input_tokens": 1, "output_tokens": 1,
                                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})()
        self.stop_reason = "end_turn"


class World:
    """One client against the real message code, with a fake Claude, a fake Blooio and a temp database."""

    def __init__(self, phone="+15550009999", picks="Alignment.md", main_fails=False):
        self.phone, self.picks, self.main_fails = phone, picks, main_fails
        self.sent: list[str] = []
        self.main_calls: list[dict] = []
        self.haiku_kinds: list[str] = []

    async def claude(self, **kw):
        system = kw.get("system", "")
        text = kw["messages"][-1]["content"]
        if system == crisis.CLASSIFIER_SYSTEM:
            return Resp("YES" if "DANGER" in text.split("Latest message:")[-1] else "NO")
        if isinstance(system, list):
            if self.main_fails:
                raise RuntimeError("api down")
            self.main_calls.append(kw)
            return Resp(REPLY)
        if "Which 2 frameworks" in text:
            return Resp(self.picks)
        if "yes' or 'no'" in str(system):
            return Resp("yes" if "DANGER" in text else "no")  # worst case: a misfiring cancel/delete check
        return Resp("hello there")

    async def run(self, *texts, setup=None, after=None):
        async def post(url, payload, **kw):
            self.sent.append(payload.get("text", "[card]"))

        with tempfile.TemporaryDirectory() as td:
            vault = Path(td) / "vault"
            (vault / "02-Client-Sessions" / "Client Profiles").mkdir(parents=True)
            fw = vault / "01-Frameworks"
            fw.mkdir()
            (fw / crisis.CRISIS_FRAMEWORK).write_text("HUMAN COACH ONLY")
            (fw / "Alignment.md").write_text("ALIGNMENT NOTE")
            tb.billing_db.configure(Path(td) / "billing.db")
            tb.billing_db._initialized = False
            tb.billing_db._init_lock = asyncio.Lock()
            await tb.billing_db.init_db()
            tb._crisis_flagged_at.clear()
            for d in STATE:
                getattr(tb, d).pop(self.phone, None)
            with patch.object(tb, "VAULT_PATH", str(vault)), \
                 patch.object(tb, "ONBOARDING_CHECKPOINT_PATH", Path(td) / "cp.json"), \
                 patch.object(tb, "PENDING_FINALIZE_PATH", Path(td) / "pf.json"), \
                 patch.object(tb, "_blooio_post", post), \
                 patch.object(tb, "blooio_typing_on", AsyncMock()), \
                 patch.object(tb, "blooio_typing_off", AsyncMock()), \
                 patch.object(tb, "_claude_create", self.claude), \
                 patch.object(tb, "get_stripe_customer_name", AsyncMock(return_value="Client")), \
                 patch.object(tb, "promo_applies", AsyncMock(return_value=False)), \
                 patch.object(tb, "start_cache_warming", lambda *a, **k: None), \
                 patch.object(tb, "record_coaching_usage", lambda *a, **k: None), \
                 patch.object(tb, "update_client_profile", AsyncMock()), \
                 patch.object(tb, "update_vault_index_files", AsyncMock()), \
                 patch.object(tb, "DEBOUNCE_SECONDS", 0.01), \
                 patch.object(tb, "RESPONSE_DELAY_SECONDS", 0), \
                 patch.object(tb, "COACHING_RETRY_DELAY_SEC", 0), \
                 patch.object(tb, "NEW_CLIENT_OPENER_BEAT_SEC", 0):
                if setup:
                    await setup(self)
                for t in texts:
                    await tb.handle_inbound_message(self.phone, t)
                    task = tb._debounce_tasks.get(self.phone)
                    if task:
                        await asyncio.wait([task], timeout=5)
                    else:
                        await asyncio.sleep(0.05)
                self.flagged = await tb._in_crisis(self.phone)
                if after:
                    await after(self)
            for m in (tb.timeout_tasks, tb._typing_tasks):
                t = m.pop(self.phone, None)
                if t:
                    t.cancel()
        return self


async def trial_at_14(w):
    """Mid free trial: the next text is the 15th, which normally gets only the sign-up offer."""
    await tb.begin_session_with_opening(w.phone, "Client", tb.phone_to_hash(w.phone))
    tb.pending_first_message_opener.pop(w.phone, None)
    tb.conversations[w.phone] = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hey"}]
    tb.free_trial_user_msg_count[w.phone] = 14


async def trial_used(w):
    await tb.billing_db.mark_trial_completed(tb.phone_to_hash(w.phone))
    tb.awaiting_stripe_confirmation[w.phone] = True


async def out_of_messages(w):
    tb.paid_tanyatalk_access[w.phone] = True
    tb.billing_db.get_monthly_message_count = AsyncMock(return_value=999)


async def pending_delete(w):
    await trial_at_14(w)
    tb.free_trial_user_msg_count[w.phone] = 3
    tb.awaiting_delete_confirmation[w.phone] = True


class CrisisTests(unittest.TestCase):
    def setUp(self):
        self._count = tb.billing_db.get_monthly_message_count

    def tearDown(self):
        tb.billing_db.get_monthly_message_count = self._count

    def go(self, *texts, setup=None, after=None, **kw):
        return asyncio.run(World(**kw).run(*texts, setup=setup, after=after))

    def assertAnswered(self, w):
        self.assertEqual(w.sent, [REPLY])
        self.assertTrue(w.flagged)

    # --- a crisis text gets past every shortcut ---
    def test_first_text_ever(self):
        self.assertAnswered(self.go("DANGER"))

    def test_15th_free_message(self):
        w = self.go("DANGER", setup=trial_at_14)
        self.assertAnswered(w)

    def test_trial_used_up(self):
        self.assertAnswered(self.go("DANGER", setup=trial_used))

    def test_out_of_monthly_messages(self):
        self.assertAnswered(self.go("DANGER", setup=out_of_messages))

    def test_link_does_not_swallow_it(self):
        self.assertAnswered(self.go("DANGER https://x.com/a"))

    def test_not_taken_as_cancel_or_delete(self):
        self.assertAnswered(self.go("DANGER I want to be gone"))

    def test_does_not_confirm_a_pending_delete(self):
        with patch.object(tb, "delete_client_data", AsyncMock()) as deleted:
            self.assertAnswered(self.go("yes DANGER", setup=pending_delete))
        deleted.assert_not_called()

    def test_follow_up_text_in_the_next_24h_also_gets_past_the_paywall(self):
        w = self.go("DANGER", "I'm scared", "end session", setup=trial_used)
        self.assertEqual(w.sent, [REPLY] * 3)

    def test_explicit_delete_request_still_works_after_a_crisis(self):
        w = self.go("DANGER", "delete my data", setup=trial_at_14)
        self.assertEqual(w.sent, [REPLY, tb.DELETE_CONFIRMATION_PROMPT_TRIAL])

    def test_does_not_use_up_free_messages(self):
        async def check(w):
            self.assertEqual(tb.free_trial_user_msg_count.get(w.phone), 14)
        self.go("DANGER", setup=trial_at_14, after=check)

    # --- what Claude is told ---
    def test_rules_come_first_and_no_coaching_framework(self):
        (call,) = self.go("DANGER").main_calls
        self.assertTrue(call["system"][0]["text"].startswith(crisis.CRISIS_PROMPT))
        text = "\n".join(b["text"] for b in call["system"])
        self.assertIn(crisis.CRISIS_TURN_NOTE, text)
        self.assertNotIn("ALIGNMENT NOTE", text)
        self.assertNotIn("HUMAN COACH ONLY", text)

    def test_framework_index_catches_what_the_first_check_missed(self):
        async def mid(w):
            await trial_at_14(w)
            tb.free_trial_user_msg_count[w.phone] = 3
        w = self.go("something subtle", setup=mid, picks=crisis.CRISIS_FRAMEWORK)
        self.assertTrue(w.flagged)
        self.assertIn(crisis.CRISIS_TURN_NOTE, "\n".join(b["text"] for b in w.main_calls[0]["system"]))

    def test_claude_down_still_gives_988(self):
        w = self.go("DANGER", main_fails=True)
        self.assertEqual(w.sent, [crisis.CRISIS_FALLBACK_REPLY])

    # --- afterwards ---
    def test_no_automatic_follow_up(self):
        async def close(w):
            tb.session_numbers[w.phone] = 2
            with patch.object(tb, "append_follow_up_extraction", AsyncMock()) as ex, \
                 patch.object(tb, "_profile_includes_session", lambda *a, **k: True), \
                 patch.object(tb.tanya_followup, "ensure_follow_up_scheduled") as sched:
                await tb.end_session(w.phone)
            ex.assert_not_called()
            sched.assert_not_called()
        self.go("DANGER", "DANGER", "DANGER", after=close)

    def test_no_sign_off_text_on_timeout(self):
        async def paid(w):
            tb.paid_tanyatalk_access[w.phone] = True

        async def timeout(w):
            w.sent.clear()
            await tb.session_timeout_task(w.phone, delay_seconds=0)
            self.assertEqual(w.sent, [])
        self.go("DANGER", setup=paid, after=timeout)

    def test_flag_survives_a_restart_and_wears_off(self):
        async def check(w):
            tb._crisis_flagged_at.clear()  # restart: memory is gone, the database isn't
            self.assertTrue(await tb._in_crisis(w.phone))
            with patch.object(crisis, "CRISIS_WINDOW_SECONDS", 0):
                self.assertFalse(await tb._in_crisis(w.phone))
        self.go("DANGER", after=check)

    def test_database_problem_does_not_block_anyone(self):
        async def broken(w):
            await trial_at_14(w)
            tb.free_trial_user_msg_count[w.phone] = 3
        boom = AsyncMock(side_effect=RuntimeError("locked"))
        with patch.object(tb.billing_db, "in_recent_crisis", boom), patch.object(tb.billing_db, "mark_crisis", boom):
            self.assertEqual(self.go("work was rough", setup=broken).sent, [REPLY])
            self.assertAnswered(self.go("DANGER", setup=trial_at_14))

    def test_deleting_data_clears_the_flag(self):
        async def check(w):
            await tb._clear_crisis(w.phone)
            self.assertFalse(await tb._in_crisis(w.phone))
        self.go("DANGER", after=check)

    # --- everyone else is unaffected ---
    def test_ordinary_15th_message_still_gets_the_offer(self):
        w = self.go("work was rough", setup=trial_at_14)
        self.assertEqual(w.sent, [tb.free_trial_close_text(False)])
        self.assertFalse(w.flagged)

    def test_ordinary_text_still_gets_frameworks(self):
        async def mid(w):
            await trial_at_14(w)
            tb.free_trial_user_msg_count[w.phone] = 3
        w = self.go("work was rough", setup=mid)
        text = "\n".join(b["text"] for b in w.main_calls[0]["system"])
        self.assertIn("ALIGNMENT NOTE", text)
        self.assertNotIn(crisis.CRISIS_TURN_NOTE, text)

    def test_classifier_outage_uses_phrases_not_everyone(self):
        async def down(**kw):
            raise RuntimeError("down")
        check = lambda t: asyncio.run(crisis.is_crisis_message(down, "m", t))
        self.assertTrue(check("I don’t want to be here anymore"))
        self.assertFalse(check("work was rough"))


if __name__ == "__main__":
    unittest.main()
