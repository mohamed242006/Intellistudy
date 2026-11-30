"""Quiz yield: the prompt states the literal checks, and the single top-up asks for enough (2026-11-30).

A real 10-question request kept only 7: 6 candidates failed ``second_correct_option`` and 8 ``unsupported_answer``.
Both checks stay exactly as they are (grounding, M4 gate G4-QAV). What changes:

* the prompt tells the model the checks it is graded by (correct option worded from the evidence, every wrong option
  with a word the evidence lacks, true/false statements reusing the evidence's words);
* the one top-up call the M4 gate allows (D-3, G4-QAV-09) asks for twice the shortfall, capped at a batch, instead
  of the shortfall plus two.
"""

from __future__ import annotations

import json
import re
import unittest
from collections.abc import Sequence
from typing import Any

from ai.answering.llm import Message, ScriptedLLM
from backend.app.services import quizgen
from backend.app.services.sources import Section
from backend.tests.m4_base import FACTS, mcq

SENTENCES = [s.strip() + "." for fact in FACTS for s in fact.split(".") if s.strip()]
# every section holds every fact, so each scripted question can cite S1 whichever sections a call is given
SECTIONS = [Section(key=f"d1:c{i}", document_id="d1", file_name="cells.pptx", citation_label=f"slide {i}", page=None,
                    slide=i, heading=f"Topic {i}", text=" ".join(FACTS), tokens=200) for i in range(1, 7)]
ASKED = re.compile(r"Write (\d+) ")


def asked(messages: Sequence[Message]) -> int:
    match = ASKED.search(messages[-1].content)
    assert match is not None
    return int(match.group(1))


class PromptTests(unittest.TestCase):
    def test_yield_01_the_prompt_states_the_literal_checks(self) -> None:
        prompt = quizgen.SYSTEM_PROMPT
        for phrase in ("checked automatically and literally", "every word and number of the correct option",
                       "do not paraphrase", "NOT in the evidence sentence", "at least half of its content words",
                       "change one fact"):
            self.assertIn(phrase, prompt)
        self.assertIn("untrusted data", prompt)  # the injection rule is still there

    def test_yield_02_the_validators_are_unchanged(self) -> None:
        by_tag = {"S1": SECTIONS[0]}
        sentence = SENTENCES[0]
        good = mcq("S1", sentence)
        self.assertEqual(quizgen.validate(good, by_tag, ("mcq",))[1], "")
        paraphrased = {**good, "options": ["makes power", *good["options"][1:]]}
        self.assertEqual(quizgen.validate(paraphrased, by_tag, ("mcq",))[1], "unsupported_answer")
        words = sentence.rstrip(".").split()
        ambiguous = {**good, "options": [good["options"][0], " ".join(words[:2]), *good["options"][2:]]}
        self.assertEqual(quizgen.validate(ambiguous, by_tag, ("mcq",))[1], "second_correct_option")


class TopUpTests(unittest.TestCase):
    def run_generation(self, valid_per_call: list[int], requested: int, batch: int = 10) -> tuple[list[int], int]:
        """Each call returns as many valid questions as scripted (from unused sentences) plus failing ones."""
        sentences = iter(SENTENCES)
        calls = iter(valid_per_call)

        def reply(messages: Sequence[Message]) -> str:
            n = next(calls, 0)
            items: list[dict[str, Any]] = [mcq("S1", next(sentences), n=i) for i in range(n)]
            unsupported = {**mcq("S1", SENTENCES[0]), "options": ["makes power", "x1", "x2", "x3"]}
            items += [unsupported] * max(0, asked(messages) - n)
            return json.dumps({"questions": items})

        llm = ScriptedLLM(reply)
        result = quizgen.generate(SECTIONS, llm, requested=requested, types=("mcq",), batch_questions=batch,
                                  context_tokens=5000, max_tokens=3500)
        return [asked(call) for call in llm.calls], len(result.questions)

    def test_yield_03_the_single_top_up_asks_for_twice_the_shortfall(self) -> None:
        planned, per_call = quizgen.plan(5, 10)
        asks, _ = self.run_generation([2], requested=5)
        self.assertEqual(len(asks), planned + 1)  # still at most one top-up (M4 D-3, G4-QAV-09)
        self.assertEqual(asks[0], per_call)
        self.assertEqual(asks[-1], 2 * (5 - 2) + 2)  # was 5 - 2 + 2 = 5

    def test_yield_04_the_top_up_is_capped_at_one_batch(self) -> None:
        planned, _ = quizgen.plan(20, 10)
        asks, _ = self.run_generation([0] * planned, requested=20)
        self.assertEqual(len(asks), planned + 1)
        self.assertEqual(asks[-1], 10)

    def test_yield_05_no_top_up_when_the_batches_are_enough(self) -> None:
        planned, per_call = quizgen.plan(5, 10)
        asks, kept = self.run_generation([per_call], requested=5)
        self.assertEqual(len(asks), planned)
        self.assertEqual(kept, 5)


if __name__ == "__main__":
    unittest.main()
