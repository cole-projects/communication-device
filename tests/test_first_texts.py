#!/usr/bin/env python3
"""
First texts a brand-new client gets: contact card, the one-time free-messages note, then the opener.

Run from repo root:
  cd "Communication Device" && python3 tests/test_first_texts.py
"""
from __future__ import annotations

import asyncio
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


class _Resp:
    def __init__(self, text):
        self.content = [type("B", (), {"text": text})()]
        self.usage = type("U", (), {"input_tokens": 1, "output_tokens": 1,
                                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})()
        self.stop_reason = "end_turn"


async def _first_text(phone: str, text, *, returning: bool = False) -> tuple[list[str], int, int]:
    """Run one first message through the real first-contact code. Returns (texts sent, vcards, ft count)."""
    sent: list[str] = []
    vcards = []

    async def fake_post(url, payload, **kwargs):
        if "attachments" in payload:
            vcards.append(1)
        else:
            sent.append(payload.get("text", ""))

    with tempfile.TemporaryDirectory() as td:
        vault = Path(td) / "vault"
        (vault / "02-Client-Sessions" / "Client Profiles").mkdir(parents=True)
        tb.billing_db.configure(Path(td) / "billing.db")
        tb.billing_db._initialized = False  # fresh database per test
        tb.billing_db._init_lock = asyncio.Lock()
        await tb.billing_db.init_db()
        for d in (tb.conversations, tb.session_numbers, tb.session_files, tb.pending_first_message_opener,
                  tb.awaiting_contact_save, tb.free_trial_user_msg_count, tb.free_trial_completed):
            d.pop(phone, None)
        with patch.object(tb, "VAULT_PATH", str(vault)), \
             patch.object(tb, "ONBOARDING_CHECKPOINT_PATH", Path(td) / "cp.json"), \
             patch.object(tb, "PENDING_FINALIZE_PATH", Path(td) / "pf.json"), \
             patch.object(tb, "_blooio_post", fake_post), \
             patch.object(tb, "blooio_typing_on", AsyncMock()), \
             patch.object(tb, "blooio_typing_off", AsyncMock()), \
             patch.object(tb, "_claude_create", AsyncMock(return_value=_Resp("Hola! Qué gusto saludarte. ¿Qué tienes en mente hoy?"))), \
             patch.object(tb, "is_returning_client", lambda ph: returning), \
             patch.object(tb, "RESPONSE_DELAY_SECONDS", 0), \
             patch.object(tb, "NEW_CLIENT_OPENER_BEAT_SEC", 0), \
             patch.object(tb, "has_tanyatalk_access", AsyncMock(return_value=False)), \
             patch.object(tb, "start_cache_warming", lambda *a, **k: None, create=True):
            for t in ([text] if isinstance(text, str) else text):
                await tb._fire_coaching_message(phone, "Client", t)
            count = tb.free_trial_user_msg_count.get(phone, 0)
            for t in list(tb.timeout_tasks.values()):
                t.cancel()
    return sent, len(vcards), count


def test_new_client_gets_card_note_then_opener() -> None:
    sent, vcards, count = asyncio.run(_first_text("+15550003333", "hey tanya"))
    assert vcards == 1, vcards
    assert sent == [tb.NEW_CLIENT_TERMS_NOTE, tb.NEW_CLIENT_MINIMAL_OPENER], sent
    assert "15 messages are free" in tb.NEW_CLIENT_TERMS_NOTE
    assert "charged automatically" in tb.NEW_CLIENT_TERMS_NOTE
    assert count <= 1, count  # the note never uses up a free message


def test_spanish_greeting_gets_note_then_coaching_opener() -> None:
    sent, vcards, _ = asyncio.run(_first_text("+15550004444", "hola"))
    assert vcards == 1 and len(sent) == 2, sent
    assert sent[0] == tb.NEW_CLIENT_TERMS_NOTE and sent[1].startswith("Hola"), sent


def test_returning_client_gets_no_terms_note() -> None:
    sent, _, _ = asyncio.run(_first_text("+15550005555", "hey tanya", returning=True))
    assert tb.NEW_CLIENT_TERMS_NOTE not in sent, sent


def test_repeat_greeting_gets_nudge_not_reintro() -> None:
    sent, vcards, count = asyncio.run(_first_text("+15550006666", ["hey tanya", "hey tanya", "hi"]))
    assert vcards == 1, vcards
    assert sent == [tb.NEW_CLIENT_TERMS_NOTE, tb.NEW_CLIENT_MINIMAL_OPENER,
                    tb.REPEAT_GREETING_NUDGES[0], tb.REPEAT_GREETING_NUDGES[1]], sent
    assert count <= 1, count  # repeat hellos don't use up free messages


def test_opener_offers_examples() -> None:
    assert "work, relationships, stress" in tb.NEW_CLIENT_MINIMAL_OPENER


def test_greeting_detection() -> None:
    for t in ("hiiiii", "Heyyy!", "hey tanyatalk", "Hey Tanya Talk", "good morning", "hey tanya",
              "Hellooo", "hi there!", "Morning Tanya"):
        assert tb._is_minimal_opener(t), t
    for t in ("hey I need help with my marriage", "hi, my dad just passed", "hola", "what is this"):
        assert not tb._is_minimal_opener(t), t


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(f"\n{len(tests)} passed")
