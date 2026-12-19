"""Run the Quests panel's headless JS tests as part of the Python suite.

The panel is the only part of the engine that lives in the browser, and the one
place a bug shipped: a successful world generation left the panel showing
"Furnishing the world…" forever because the refresh was gated on the same busy
flag the operation had set. Nothing in the Python suite could see that, so the
JS gets its own tests — and this makes `python3 -m unittest` run them too,
rather than leaving them to be remembered separately.
"""

import pathlib
import shutil
import subprocess
import unittest

SUITE = pathlib.Path(__file__).parent / "js" / "quests_panel_test.js"


class QuestsPanelJSTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_quests_panel_suite_passes(self):
        result = subprocess.run(
            ["node", str(SUITE)], capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(
            result.returncode, 0,
            f"\n{result.stdout}\n{result.stderr}",
        )


if __name__ == "__main__":
    unittest.main()
