import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "qa"))
from llm import VERIFIER_MODEL
from verify import verify
from questions import _llm_question_list


class VerdictTests(unittest.TestCase):
    def test_repeated_questions_end_generation(self):
        with patch("questions.chat", return_value='{"questions": ["One?"]}') as chat:
            self.assertEqual(_llm_question_list("sys", "{n}", 2), ["One?"])
        self.assertEqual(chat.call_count, 2)

    def score(self, record):
        with patch("verify.chat", return_value=json.dumps(record)) as chat:
            result = verify("Which source?", [], "An answer [1].")
        self.assertEqual(chat.call_args.kwargs["model"], VERIFIER_MODEL)
        return result["verdict"]

    def test_consistent_keep(self):
        record = dict(verdict="keep", supported=True, citations_valid=True,
                      unsupported_claims=[], is_refusal=False)
        self.assertEqual(self.score(record), "keep")

    def test_incomplete_or_contradictory_keep(self):
        for record in ([], {"verdict": "keep"}, {"verdict": "keep", "supported": False}):
            with self.subTest(record=record):
                self.assertEqual(self.score(record), "drop")
