#!/usr/bin/env python3
"""
Delete-my-data path: one confirmation, then it acts; never loops; deleting writes nothing new.

Run from repo root:
  cd "Communication Device" && python3 tests/test_delete_flow.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BLOOIO_API_KEY", "test-blooio-key")

import tanya_bot as tb  # noqa: E402

PHONE = "+15550002222"


def _classify(text: str) -> str:
    # Haiku is never reached for these; make sure of it.
    with patch.object(tb, "_claude_create", AsyncMock(side_effect=AssertionError("Haiku called"))):
        return asyncio.run(tb.classify_delete_confirmation_intent(text))


def test_yes_variants_are_understood_without_ai() -> None:
    for t in ("Yes", "yes!!", "Yes 👍", "yes please delete it", "Yeah do it", "sí", "Si", "ok go ahead", "YES."):
        assert _classify(t) == "affirmative", t
    for t in ("No", "no thanks", "nope", "No, keep it", "don't", "wait"):
        assert _classify(t) == "negative", t


def test_mixed_reply_is_not_treated_as_yes() -> None:
    with patch.object(tb, "_claude_create", AsyncMock(side_effect=RuntimeError("api down"))):
        assert asyncio.run(tb.classify_delete_confirmation_intent("yes but don't delete my sessions")) == "unclear"


async def _converse(texts: list[str]) -> tuple[list[str], dict]:
    sent: list[str] = []
    seen = {"deleted": 0, "coached": []}

    async def fake_post(url, payload, **kwargs):
        sent.append(payload.get("text", ""))

    async def fake_delete(phone):
        seen["deleted"] += 1

    async def fake_fire(phone, user_name, user_text):
        seen["coached"].append(user_text)

    tb.client_names[PHONE] = "Client"
    tb.awaiting_delete_confirmation.pop(PHONE, None)
    with patch.object(tb, "_blooio_post", fake_post), \
         patch.object(tb, "delete_client_data", fake_delete), \
         patch.object(tb, "create_stripe_portal_url", AsyncMock(return_value=None)), \
         patch.object(tb, "has_tanyatalk_access", AsyncMock(return_value=False)), \
         patch.object(tb, "_fire_coaching_message", fake_fire), \
         patch.object(tb, "_claude_create", AsyncMock(side_effect=RuntimeError("api down"))), \
         patch.object(tb, "blooio_typing_on", AsyncMock()), \
         patch.object(tb, "blooio_typing_off", AsyncMock()), \
         patch.object(tb, "_handle_at_monthly_cap", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_cancel_intent", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_delete_intent", AsyncMock(return_value=False)), \
         patch.object(tb.tanya_followup, "cancel_all_followup_jobs_for_chat", lambda *a, **k: None), \
         patch.object(tb.tanya_followup, "in_mini_session", lambda *a, **k: False):
        for t in texts:
            await tb.handle_inbound_message(PHONE, t)
        await asyncio.sleep(tb.DEBOUNCE_SECONDS + 0.5)
    return sent, seen


def test_delete_then_yes_deletes_once() -> None:
    sent, seen = asyncio.run(_converse(["Delete my data", "Yes"]))
    assert seen["deleted"] == 1, seen
    assert sent[0] == tb.DELETE_CONFIRMATION_PROMPT_TRIAL
    assert sent[1] == tb.DELETE_CONFIRMED_MESSAGE
    assert PHONE not in tb.awaiting_delete_confirmation


def test_the_may_screenshot_case_now_deletes_on_first_yes() -> None:
    # "Yes" with an AI outage (what caused the May loop) still deletes right away.
    sent, seen = asyncio.run(_converse(["Delete my data", "Yes"]))
    assert seen["deleted"] == 1 and len(sent) == 2, (sent, seen)


def test_unclear_replies_never_loop() -> None:
    sent, seen = asyncio.run(_converse(["Delete my data", "😤😤😤", "🧳🏃"]))
    assert seen["deleted"] == 0
    assert sent == [tb.DELETE_CONFIRMATION_PROMPT_TRIAL, tb.DELETE_ASK_AGAIN_MESSAGE, tb.DELETE_LEFT_ALONE_MESSAGE], sent
    assert PHONE not in tb.awaiting_delete_confirmation
    assert seen["coached"] == ["🧳🏃"], seen  # the second unclear text is handled like any message


def test_deleting_writes_nothing_new() -> None:
    with tempfile.TemporaryDirectory() as td:
        vault = Path(td)
        ph = tb.phone_to_hash(PHONE)
        sess = vault / "02-Client-Sessions" / ph
        sess.mkdir(parents=True)
        (sess / "Session 1.md").write_text("**Client:** hi\n", encoding="utf-8")
        prof_dir = vault / "02-Client-Sessions" / "Client Profiles"
        prof_dir.mkdir(parents=True)
        pending = Path(td) / "pending.json"
        pending.write_text(json.dumps({"j1": {"ph": ph, "phone": PHONE}, "j2": {"ph": "other", "phone": "+1"}}))
        checkpoints = Path(td) / "checkpoints.json"
        checkpoints.write_text(json.dumps({ph: {"a": 1}, "other": {"a": 2}}))

        tb.conversations[PHONE] = [{"role": "user", "content": "hi"}]
        tb.session_numbers[PHONE] = 1
        tb.session_files[PHONE] = sess / "Session 1.md"
        with patch.object(tb, "VAULT_PATH", str(vault)), \
             patch.object(tb, "PENDING_FINALIZE_PATH", pending), \
             patch.object(tb, "ONBOARDING_CHECKPOINT_PATH", checkpoints), \
             patch.object(tb, "profile_path_for", lambda h: prof_dir / f"{h}.md"), \
             patch.object(tb, "end_session", AsyncMock(side_effect=AssertionError("end_session called"))), \
             patch.object(tb, "_claude_create", AsyncMock(side_effect=AssertionError("Claude called"))), \
             patch.object(tb.billing_db, "delete_monthly_usage", AsyncMock()), \
             patch.object(tb.tanya_followup, "cancel_all_followup_jobs_for_chat", lambda *a, **k: None):
            asyncio.run(tb.delete_client_data(PHONE))
        assert not sess.exists()
        assert PHONE not in tb.conversations and PHONE not in tb.session_numbers
        assert list(json.loads(pending.read_text())) == ["j2"]
        assert list(json.loads(checkpoints.read_text())) == ["other"]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(f"\n{len(tests)} passed")
