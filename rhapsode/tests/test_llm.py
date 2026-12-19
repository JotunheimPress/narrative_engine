"""Tests for the engine's LLM plumbing. No model required."""

import unittest

from ..llm import LLMError, extract_json


class ExtractJsonTests(unittest.TestCase):
    def test_plain_object(self):
        self.assertEqual(extract_json('{"a": 1}'), {"a": 1})

    def test_fenced_object(self):
        self.assertEqual(extract_json('Sure!\n```json\n{"a": 1}\n```\n'), {"a": 1})

    def test_object_with_surrounding_prose(self):
        self.assertEqual(extract_json('here you go {"a": [1, 2]} cheers'), {"a": [1, 2]})

    def test_truncated_object_does_not_masquerade_as_its_inner_array(self):
        """The real failure seen in testing: a quest cut off mid-`failure`.

        The outermost `[...]` span still parses — as the objectives array — so
        without a shape guard the caller silently receives a list of objectives
        where it asked for a quest.
        """
        truncated = '{"title": "T", "objectives": [{"verb": "kill"}], "failure": "If the'
        with self.assertRaises(LLMError):
            extract_json(truncated, expect=dict)
        self.assertEqual(extract_json(truncated, expect=list), [{"verb": "kill"}])

    def test_garbage_raises(self):
        with self.assertRaises(LLMError):
            extract_json("no json here at all")


if __name__ == "__main__":
    unittest.main()
