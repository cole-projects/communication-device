#!/usr/bin/env python3
"""Every framework in FRAMEWORK_DESCRIPTIONS can be picked by the Haiku selection call.

Run: cd "Communication Device" && python3 tests/test_framework_selection.py
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key")
os.environ.setdefault("BLOOIO_API_KEY", "test-blooio-key")

import tanya_bot as tb  # noqa: E402


def pick(reply: str) -> list[str]:
    resp = SimpleNamespace(content=[SimpleNamespace(text=reply)])
    with patch.object(tb, "_claude_create", AsyncMock(return_value=resp)):
        return asyncio.run(tb.select_frameworks_via_claude("hi", [], []))


class FrameworkSelectionTests(unittest.TestCase):
    def test_every_framework_is_selectable_in_every_list_style(self):
        for name in tb.FRAMEWORK_DESCRIPTIONS:
            for style in ("{}", "1. {}", "2) {}", "- {}", "* {}", "`{}`", "1. `{}`"):
                self.assertEqual(pick(style.format(name)), [name], style.format(name))

    def test_two_picks_kept_in_order(self):
        self.assertEqual(pick("4 step reset.md\nAlignment.md"), ["4 step reset.md", "Alignment.md"])

    def test_unknown_name_is_ignored(self):
        self.assertEqual(pick("made up.md"), [])


if __name__ == "__main__":
    unittest.main()
