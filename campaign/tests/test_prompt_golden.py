"""A one-player campaign's prompts are byte for byte as on `master` before several players (SEVERAL_PLAYERS_PLAN.md
D-17). The saved prompts come from `python -m campaign.tests.prompt_cases` run on that `master`; Whimsy's
narration was tuned on them.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from campaign.tests import prompt_cases

SAVED = Path(__file__).parent / "fixtures" / "prompts" / "one_player.json"


class OnePlayerPrompt(unittest.TestCase):
    def test_every_case_is_as_saved(self):
        saved = json.loads(SAVED.read_text())
        now = json.loads(json.dumps(prompt_cases.dump(), ensure_ascii=False))
        self.assertEqual(sorted(now), sorted(saved))
        for name in saved:
            with self.subTest(case=name):
                self.assertEqual(now[name], saved[name])


if __name__ == "__main__":
    unittest.main()
