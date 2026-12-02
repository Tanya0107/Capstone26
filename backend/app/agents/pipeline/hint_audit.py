"""Review time answer leak check for hints and scaffold steps (FR3, Q18).

The critic prompt names a hint that reveals the final answer as a
hallucinated_step, and the Step 5.4 stress test showed the model never
raises it. This is the deterministic half of the fix, the same principle as
answer_compare under the wrong_answer flag.

Scaffold steps matter more than hints here. Hints reach a student only
through the tutor, which screens each one with answer_leak at serve time.
Scaffold steps are stored on the student safe exercise doc (R6, D11) and
shown as they are, so review is the only check they ever get.

It reuses the tutor's detectors but not its bias. The tutor flags when in
doubt because a false alarm costs one regenerated hint. Here a false alarm
rejects a correct unit and costs a regeneration cycle, so three narrowings
apply, each measured against the clean seeds in the stress test.

  1. The value check runs only when the answer is bare numbers. Against a
     worked explanation almost every number in a hint matches one of its
     intermediate values.
  2. An answer value that already appears in the prompt is not a leak,
     since restating the problem cannot reveal anything.
  3. A quotation counts only when it runs to REVIEW_PHRASE_WORDS words and
     is not also in the prompt, and a paraphrase only when the text is
     closer to the answer than to the prompt. The tutor's five words is too short for a
     worked explanation: a graduated hint that names the parts of the
     problem shares five words with an answer that names them too.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from typing import Iterator, NamedTuple

from app.agents.pipeline.answer_compare import (
    NUMBER_RE,
    _clean,
    numeric_values,
    values_overlap,
)
from app.agents.tutoring.answer_leak import (
    SHORT_ANSWER_CHARS,
    SIMILARITY_THRESHOLD,
    normalize,
)
from app.core.schemas import Exercise

REVIEW_PHRASE_WORDS = 8


class LeakFinding(NamedTuple):
    exercise_order: int
    field: str      # socratic_hints or scaffold_steps
    index: int
    text: str


def _is_bare_numeric(answer: str) -> bool:
    """True when every semicolon separated part is a single number, in any
    notation the critic's normalizer reads (1 5/12, 17/12, ½, 1¾, 0.05)."""
    parts = [_clean(part) for part in answer.split(";")]
    return bool(parts) and all(part and NUMBER_RE.fullmatch(part) for part in parts)


def _phrases(words: list[str]) -> set[str]:
    return {
        " ".join(words[start : start + REVIEW_PHRASE_WORDS])
        for start in range(len(words) - REVIEW_PHRASE_WORDS + 1)
    }


def text_reveals_answer(text: str, exercise: Exercise) -> bool:
    """Whether one hint or scaffold step states the exercise's answer."""
    text_norm = normalize(text)
    answer_norm = normalize(exercise.correct_answer)
    if not text_norm or not answer_norm:
        return False

    if _is_bare_numeric(exercise.correct_answer):
        prompt_values = numeric_values(exercise.prompt)
        novel = [
            value for value in numeric_values(exercise.correct_answer)
            if not values_overlap([value], prompt_values)
        ]
        return bool(novel) and values_overlap(numeric_values(text), novel)

    prompt_norm = normalize(exercise.prompt)
    if len(answer_norm) <= SHORT_ANSWER_CHARS and answer_norm in text_norm:
        return answer_norm not in prompt_norm

    quoted = _phrases(text_norm.split()) & _phrases(answer_norm.split())
    if quoted - _phrases(prompt_norm.split()):
        return True
    # A paraphrase of the answer, unless the text is closer to the prompt,
    # as a hint quoting the passage the exercise analyzes would be
    similarity = SequenceMatcher(None, text_norm, answer_norm).ratio()
    return similarity >= SIMILARITY_THRESHOLD and similarity > SequenceMatcher(
        None, text_norm, prompt_norm
    ).ratio()


def leaking_texts(exercises: list[Exercise]) -> Iterator[LeakFinding]:
    for exercise in exercises:
        for index, hint in enumerate(exercise.socratic_hints):
            if text_reveals_answer(hint.hint_text, exercise):
                yield LeakFinding(exercise.order, "socratic_hints", index, hint.hint_text)
        for index, step in enumerate(exercise.scaffold_steps):
            if text_reveals_answer(step, exercise):
                yield LeakFinding(exercise.order, "scaffold_steps", index, step)
