"""
Crisis recognition for TanyaTalk.

- CRISIS_PROMPT (crisis_protocol.md): the crisis rules, first in every prompt that writes to a client.
- CRISIS_FRAMEWORK: its entry in the framework index is how the framework picker says "this is a crisis".
- is_crisis_message(): run on every incoming text BEFORE any shortcut (paywall, end session, cancel,
  delete, links, follow-ups), so a crisis text is never answered by one of those.

Nobody is alerted. tanya_bot.py keeps the 24h flag in billing.db, by phone hash, with no message text.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

CRISIS_PROMPT = (Path(__file__).resolve().parent / "crisis_protocol.md").read_text(encoding="utf-8").strip()

CRISIS_WINDOW_SECONDS = 24 * 60 * 60  # counted from the last message that was itself recognized
CLASSIFY_TIMEOUT_SEC = 8.0

# The vault note is written for a human coach (stay on the phone, email Tanya), so it is never loaded
# as a framework. Picking it switches the conversation to CRISIS_PROMPT instead.
CRISIS_FRAMEWORK = "Suicide De-escalation Framework.md"
CRISIS_FRAMEWORK_DESCRIPTION = (
    "CRISIS, comes before every other framework: pick this one alone whenever the client says or hints that "
    "they want to die, are thinking about suicide, or are hurting themselves. Soft statements count (\"I don't "
    "want to be here anymore\", \"everyone would be better off without me\", \"I wish I could disappear\"). If "
    "it's unclear, pick it. Not for obvious figures of speech (\"this traffic is killing me\"), for wanting a "
    "break or a new life (\"my old self has to die\" meaning growth), or for ending a subscription or data"
)

# Used only when the classifier can't be reached, and by the keyword framework fallback.
CRISIS_PHRASES = [
    "suicid", "kill myself", "killing myself", "end my life", "ending my life", "take my own life",
    "want to die", "wanna die", "better off dead", "better off without me", "don't want to be alive",
    "dont want to be alive", "don't want to be here anymore", "dont want to be here anymore",
    "no reason to live", "hurt myself", "hurting myself", "harm myself", "self harm", "self-harm",
    "cut myself", "cutting myself",
]

# Added to the prompt while the client is flagged, in place of coaching frameworks.
CRISIS_TURN_NOTE = (
    "## Crisis check\n\n"
    "This client was recently flagged as possibly in crisis. Follow the CRISIS SAFETY RULES at the top of "
    "your instructions. If it's unclear whether they are in danger, ask. Only if it was plainly a figure of "
    "speech should you answer normally."
)

# Sent if Claude can't be reached while a client is flagged, in place of "try again in a moment".
CRISIS_FALLBACK_REPLY = (
    "I'm really glad you told me. Please call or text 988 right now, any time, day or night, and a real person "
    "will answer. If you're in danger right now, call 911. If you're outside the U.S., call your local "
    "emergency number. Is there someone you trust you can be with?"
)

CLASSIFIER_SYSTEM = """You screen text messages sent to a life-coaching service.
Answer YES if the latest message says or hints that the sender wants to die, is thinking
about suicide, or is hurting themselves. Soft statements count ("I don't want to be here
anymore", "everyone would be better off without me"). If it is unclear, answer YES.
Answer NO only for clearly unrelated messages or obvious figures of speech
("this traffic is killing me").
Reply with exactly one word: YES or NO."""


def has_crisis_phrase(text: str) -> bool:
    t = text.lower().replace("’", "'")
    return any(p in t for p in CRISIS_PHRASES)


async def is_crisis_message(create, model: str, text: str, recent_messages: list[str] | None = None) -> bool:
    """One-word Haiku check. If it can't be reached, go by the phrases above.

    (Failing to YES here would put every client into crisis mode during an API outage.)
    """
    context = ""
    if recent_messages:
        context = "Earlier messages from the sender:\n" + "\n".join(
            f"- {m[:500]}" for m in recent_messages[-4:]
        ) + "\n\n"
    try:
        resp = await asyncio.wait_for(
            create(
                model=model,
                max_tokens=5,
                system=CLASSIFIER_SYSTEM,
                messages=[{"role": "user", "content": f"{context}Latest message:\n{text}"}],
            ),
            CLASSIFY_TIMEOUT_SEC,
        )
        return not resp.content[0].text.strip().upper().startswith("NO")
    except Exception as e:
        logger.error("Crisis check failed, using phrase match: %s", type(e).__name__)
        return has_crisis_phrase(text)
