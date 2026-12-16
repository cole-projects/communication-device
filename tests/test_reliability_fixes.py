#!/usr/bin/env python3
"""
Reliability fixes from the Nov 25 review:
  1. A reply that already went out is never merged into the next turn (no repeated answers).
  2. A message arriving before the reply goes out is still merged (one combined answer).
  3. Bold markdown is stripped before texting.
  4. A timed-out git command is killed together with its child processes.
  5. The follow-up prompt carries the client's own words and the language rule.

Run from repo root:
  cd "Communication Device" && python3 tests/test_reliability_fixes.py
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BLOOIO_API_KEY", "test-blooio-key")

import tanya_bot as tb  # noqa: E402
import tanya_followup as tf  # noqa: E402

PHONE = "+15550001111"


async def _run_turns(gap_before_second: float, send_after: float) -> tuple[list[str], list[str]]:
    """Two client texts; the fake coach texts back `send_after`s into its work, then keeps saving for 1s."""
    calls: list[str] = []
    sent: list[str] = []

    async def fake_fire(phone: str, user_name: str, user_text: str) -> None:
        calls.append(user_text)
        await asyncio.sleep(send_after)
        await tb.blooio_send_message(phone, f"reply to: {user_text}")
        await asyncio.sleep(1.0)  # transcript / profile saving after the text went out

    async def fake_post(url, payload, **kwargs):
        sent.append(payload.get("text", ""))

    tb.client_names[PHONE] = "Client"
    with patch.object(tb, "_fire_coaching_message", fake_fire), \
         patch.object(tb, "_blooio_post", fake_post), \
         patch.object(tb, "blooio_typing_on", AsyncMock()), \
         patch.object(tb, "blooio_typing_off", AsyncMock()), \
         patch.object(tb, "_handle_at_monthly_cap", AsyncMock(return_value=False)), \
         patch.object(tb, "_crisis_intercept", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_cancel_intent", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_delete_intent", AsyncMock(return_value=False)), \
         patch.object(tb.tanya_followup, "cancel_all_followup_jobs_for_chat", lambda *a, **k: None), \
         patch.object(tb.tanya_followup, "in_mini_session", lambda *a, **k: False):
        if hasattr(tb, "_enter_post_fu_if_applicable"):
            pass
        await tb.handle_inbound_message(PHONE, "Como estas")
        await asyncio.sleep(gap_before_second)
        await tb.handle_inbound_message(PHONE, "Buscando una amiga")
        await asyncio.sleep(tb.DEBOUNCE_SECONDS + send_after + 2.5)
    return calls, sent


def test_sent_reply_is_not_merged_again() -> None:
    # Reply goes out 0.3s after the debounce; second text lands right after it was sent.
    calls, sent = asyncio.run(_run_turns(gap_before_second=tb.DEBOUNCE_SECONDS + 0.5, send_after=0.3))
    assert calls == ["Como estas", "Buscando una amiga"], calls
    assert sent == ["reply to: Como estas", "reply to: Buscando una amiga"], sent


def test_unsent_reply_is_merged() -> None:
    # Second text lands while the first answer is still being written (nothing sent yet).
    calls, sent = asyncio.run(_run_turns(gap_before_second=tb.DEBOUNCE_SECONDS + 0.3, send_after=2.0))
    assert calls[-1] == "Como estas\n\nBuscando una amiga", calls
    assert sent == ["reply to: Como estas\n\nBuscando una amiga"], sent


def test_strip_markdown() -> None:
    assert tb._strip_markdown("Puedes enviar **end session** cuando quieras.") == \
        "Puedes enviar end session cuando quieras."
    assert tb._strip_markdown("reply with a simple **yes** to confirm") == "reply with a simple yes to confirm"
    assert tb._strip_markdown("2 * 3 = 6, no bold here") == "2 * 3 = 6, no bold here"


def test_timed_out_command_kills_children() -> None:
    with tempfile.TemporaryDirectory() as td:
        pidfile = Path(td) / "child.pid"
        cmd = ["sh", "-c", f"sleep 60 & echo $! > {pidfile}; wait"]
        try:
            tb._run_proc(cmd, timeout=1)
            raise AssertionError("expected a timeout")
        except subprocess.TimeoutExpired:
            pass
        child = int(pidfile.read_text().strip())
        time.sleep(0.3)
        try:
            os.kill(child, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        assert not alive, "the child process outlived the timed-out command"


def test_followup_prompt_has_language_rule() -> None:
    session = (
        "**Client:** Como estas\n\n**Tanya:** Bien.\n\n**Client:** Buscando una amiga\n\n"
        "## Follow-Up Extraction\n\n- **Commitments:** stay in touch\n"
    )
    captured: dict = {}

    class FakeResp:
        content = [type("B", (), {"text": "Hola"})()]

    async def fake_create(_client, **kwargs):
        captured["prompt"] = kwargs["messages"][0]["content"]
        return FakeResp()

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "Session 1.md"
        path.write_text(session, encoding="utf-8")
        with patch.object(tf, "_claude", object()), patch.object(tf, "_claude_create", fake_create):
            asyncio.run(tf._generate_follow_up_message("Client", path))
    prompt = captured["prompt"]
    assert "Buscando una amiga" in prompt
    assert "same language the client texted in" in prompt
    assert "set a boundary" in prompt


async def _one_turn(fire_impl) -> list[str]:
    sent: list[str] = []

    async def fake_post(url, payload, **kwargs):
        sent.append(payload.get("text", ""))

    tb.client_names[PHONE] = "Client"
    with patch.object(tb, "_fire_coaching_message", fire_impl), \
         patch.object(tb, "_blooio_post", fake_post), \
         patch.object(tb, "COACHING_RETRY_DELAY_SEC", 0.1), \
         patch.object(tb, "blooio_typing_on", AsyncMock()), \
         patch.object(tb, "blooio_typing_off", AsyncMock()), \
         patch.object(tb, "_handle_at_monthly_cap", AsyncMock(return_value=False)), \
         patch.object(tb, "_crisis_intercept", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_cancel_intent", AsyncMock(return_value=False)), \
         patch.object(tb, "ai_detects_delete_intent", AsyncMock(return_value=False)), \
         patch.object(tb.tanya_followup, "cancel_all_followup_jobs_for_chat", lambda *a, **k: None), \
         patch.object(tb.tanya_followup, "in_mini_session", lambda *a, **k: False):
        await tb.handle_inbound_message(PHONE, "Cómo te llamas")
        await asyncio.sleep(tb.DEBOUNCE_SECONDS + 1.0)
    return sent


def test_crashed_reply_is_retried() -> None:
    attempts = []

    async def flaky(phone, user_name, user_text):
        attempts.append(user_text)
        if len(attempts) == 1:
            raise RuntimeError("can't start new thread")
        await tb.blooio_send_message(phone, "Soy Tanya!")

    sent = asyncio.run(_one_turn(flaky))
    assert len(attempts) == 2, attempts
    assert sent == ["Soy Tanya!"], sent


def test_reply_failing_twice_asks_to_resend() -> None:
    async def broken(phone, user_name, user_text):
        raise RuntimeError("can't start new thread")

    sent = asyncio.run(_one_turn(broken))
    assert sent == [tb.COACHING_REPLY_FAILED_MESSAGE], sent


def test_no_retry_after_something_was_sent() -> None:
    attempts = []

    async def fails_after_send(phone, user_name, user_text):
        attempts.append(1)
        await tb.blooio_send_message(phone, "Soy Tanya!")
        raise RuntimeError("profile save failed")

    sent = asyncio.run(_one_turn(fails_after_send))
    assert len(attempts) == 1 and sent == ["Soy Tanya!"], (attempts, sent)


def test_finished_processes_are_collected() -> None:
    # A finished child nobody waited on (a zombie) is collected; a pid that isn't ours is skipped.
    proc = subprocess.Popen(["true"])
    time.sleep(0.3)
    assert tb._reap_zombies([proc.pid]) == 1
    assert tb._reap_zombies([proc.pid]) == 0
    assert tb._reap_zombies([1]) == 0


def test_profile_session_check_ignores_plain_mentions() -> None:
    # The Dec 15 bug: a note looking ahead to Session 22 made the bot skip that session's update.
    note = "- If this recurs in Session 22, worth naming gently."
    assert not tb._profile_includes_session(note, 22)
    assert not tb._profile_includes_session("| 2026-11-21 | x | [[a/Session 21|Session 21]] |", 2)
    assert tb._profile_includes_session("| 2026-12-15 | x | [[a/Session 22|Session 22]] |", 22)
    stamped = tb._with_profile_session_marker(note, 22)
    assert tb._profile_includes_session(stamped, 22)
    assert not tb._profile_includes_session(stamped, 23)
    restamped = tb._with_profile_session_marker(stamped, 23)
    assert restamped.count("profile-updated-through-session") == 1
    assert tb._profile_includes_session(restamped, 23)


def test_profile_update_writes_session_stamp() -> None:
    written: dict = {}

    class FakeResp:
        content = [type("B", (), {"text": "# Client Profile\n\n- Talked about her."})()]

    async def fake_create(**kwargs):
        return FakeResp()

    history = [{"role": "user", "content": "No response from her yet"},
               {"role": "assistant", "content": "Remind me where things landed with her?"}]
    with patch.object(tb, "_claude_create", fake_create), \
         patch.object(tb, "load_client_profile", lambda ph: "# Client Profile"), \
         patch.object(tb, "_write_path_utf8", lambda path, text: written.update(text=text)):
        asyncio.run(tb.update_client_profile("abc123", "Client", 23, history))
    assert tb._profile_includes_session(written["text"], 23), written


def test_spanish_session_end() -> None:
    for phrase in ("terminar sesión", "Terminar sesion", "fin de la sesión", "por favor terminar sesión"):
        assert tb.is_session_end_message(phrase), phrase
    assert not tb.is_session_end_message("Buscando una amiga")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(f"\n{len(tests)} passed")
