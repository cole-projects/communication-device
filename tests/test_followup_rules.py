#!/usr/bin/env python3
"""
Who gets the follow-up text: anyone who sent at least 2 texts, in any session including the first.

Run: cd "Communication Device" && python3 tests/test_followup_rules.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BLOOIO_API_KEY", "test-blooio-key")

import tanya_bot as tb  # noqa: E402
import tanya_followup as tf  # noqa: E402

PHONE = "+15550008888"
EXTRACTION = "\n\n## Follow-Up Extraction\n\n- **Commitments:** call mom\n"


def U(text):
    return {"role": "user", "content": text}


TANYA = {"role": "assistant", "content": "tell me more"}


def scheduled(history, session_num=1, is_dabble=False, crisis=False) -> bool:
    """Run the real end-of-session code and report whether a follow-up got scheduled."""
    async def extract(path, *a):
        path.write_text(path.read_text() + EXTRACTION)

    async def run():
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / f"Session {session_num}.md"
            path.write_text("# Session\n")
            scheduler = MagicMock()
            with patch.object(tf, "_scheduler", scheduler), \
                 patch.object(tb, "VAULT_PATH", td), \
                 patch.object(tb, "PENDING_FINALIZE_PATH", Path(td) / "pf.json"), \
                 patch.object(tb, "_in_crisis", AsyncMock(return_value=crisis)), \
                 patch.object(tb, "_profile_includes_session", lambda *a, **k: True), \
                 patch.object(tb, "append_follow_up_extraction", extract), \
                 patch.object(tb, "update_vault_index_files", AsyncMock()), \
                 patch.object(tb, "_immediate_vault_push", AsyncMock()), \
                 patch.object(tb, "mark_vault_dirty", lambda: None):
                await tb._finalize_session_writes(
                    PHONE, "hash", "Client", history, session_num, path, is_dabble=is_dabble,
                )
            return scheduler.add_job.called
    return asyncio.run(run())


class FollowUpRules(unittest.TestCase):
    def test_two_texts_in_the_first_session(self):
        self.assertTrue(scheduled([U("hi"), TANYA, U("work is rough"), TANYA]))

    def test_free_trial_that_went_quiet(self):
        self.assertTrue(scheduled([U("hi"), TANYA, U("work is rough"), TANYA], is_dabble=True))

    def test_later_sessions_too(self):
        self.assertTrue(scheduled([U("hi"), TANYA, U("work is rough"), TANYA], session_num=4))

    def test_one_text_is_not_enough(self):
        self.assertFalse(scheduled([U("hi"), TANYA]))

    def test_two_quick_texts_count_as_two(self):
        self.assertTrue(scheduled([U("hi\n\nwork is rough"), TANYA]))

    def test_end_session_is_not_a_message(self):
        self.assertFalse(scheduled([U("hi"), TANYA, U("end session"), TANYA]))

    def test_never_after_a_crisis(self):
        self.assertFalse(scheduled([U("hi"), TANYA, U("work is rough"), TANYA], crisis=True))

    def test_first_session_follow_up_actually_sends(self):
        async def run():
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "Session 1.md"
                path.write_text("# Session" + EXTRACTION)
                send = AsyncMock()
                with patch.object(tf, "_send_message", send), \
                     patch.object(tf, "_check_monthly_cap_cb", None), \
                     patch.object(tf, "_persist_followup_state", lambda: None), \
                     patch.object(tf, "_generate_follow_up_message", AsyncMock(return_value="Did you call your mom?")):
                    await tf.followup_job_fire(PHONE, str(path), "Client", session_num=1)
                tf._post_fu1.pop(PHONE, None)
                send.assert_awaited_once_with(PHONE, "Did you call your mom?")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
