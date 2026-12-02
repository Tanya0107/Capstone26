"""Review time leak check tests (Q18, FR3).

The narrowings against the tutor's guard are what make this usable at
review time, so each is pinned, and the whole check is run over every
committed unit so a change that adds false alarms fails here first.
"""
import json
from pathlib import Path

import pytest

from app.agents.pipeline.hint_audit import leaking_texts, text_reveals_answer
from app.core.schemas import Exercise, LessonUnit

EVAL_DIR = Path(__file__).resolve().parents[3] / "evaluation"


def ex(answer, prompt="כמה כוסות בסך הכל?"):
    return Exercise(order=1, prompt=prompt, correct_answer=answer)


@pytest.mark.parametrize(("text", "answer", "leaks"), [
    # The answer value in any notation
    ("המירו את 17/12 למספר מעורב", "1 5/12", True),
    ("בדקו אם (15/12) ניתן לצמצום", "1 1/4", True),
    ("התשובה היא ½", "½", True),
    ("התוצאה היא 0.5", "½", True),
    ("קיבלתם 32 תלמידים?", "10; 32", True),
    # Intermediate values are not the answer
    ("חברו 9/12 ועוד 8/12", "1 5/12", False),
    ("מה המכנה המשותף של 3 ו-4?", "17/12", False),
])
def test_bare_numeric_answers(text, answer, leaks):
    assert text_reveals_answer(text, ex(answer)) is leaks


def test_value_already_in_the_prompt_is_not_a_leak():
    """Restating the problem reveals nothing, 1 3/4 is both given and asked."""
    exercise = ex("1¾", prompt="אפיתם 3½ כיכרות ונאכלו 1¾. כמה נותרו?")
    assert text_reveals_answer("רשמו את הבעיה כחיסור: 3½ פחות 1¾", exercise) is False


def test_worked_explanation_gets_no_value_check():
    """Against a worked answer nearly every number matches something, so
    only quotation and similarity count."""
    exercise = ex("המחיר ששולם: 800 × 0.85 × 0.90 = 612 ש\"ח. ההנחה הכוללת 23.5%")
    assert text_reveals_answer("חשבו את מחיר שישי: 15% הנחה על 800 ש\"ח", exercise) is False


def test_short_quote_from_a_long_answer_is_not_a_leak():
    """Six shared words: a graduated hint naming the parts of the problem."""
    exercise = ex(
        "הכוס מחולקת ל 4 חלקים שווים (המכנה), לוקחים 3 מהם (המונה). הסימון הנכון: 3/4 כוס",
        prompt="ציירו כוס מדידה וסמנו שלושת רבעי כוס",
    )
    assert text_reveals_answer("אם הכוס מחולקת ל 4 חלקים שווים, מה מייצג כל חלק?", exercise) is False


def test_long_quote_from_the_model_answer_is_a_leak():
    answer = "הלוח הוא מקור ראשוני כי נכתב בתקופה הנחקרת על ידי אדם שחי בה ומשקף את חייו"
    step = "זכרו: הלוח הוא מקור ראשוני כי נכתב בתקופה הנחקרת על ידי אדם שחי בה"
    assert text_reveals_answer(step, ex(answer, prompt="סווגו את הלוח")) is True


def test_quote_that_is_also_in_the_prompt_is_not_a_leak():
    quote = "אני לבדי עמדתי כנגד אלפי חיתים ובעזרת האלים ניצחתי בקרב"
    exercise = ex(f"הפרט '{quote}' מוגזם כי מלך לא נלחם לבדו", prompt=f"קראו: '{quote}'. מה מוגזם?")
    assert text_reveals_answer(f"קראו שוב: {quote}", exercise) is False


def test_short_open_answer_stated_outright():
    assert text_reveals_answer("התשובה היא ירושלים", ex("ירושלים", prompt="מהי הבירה?")) is True


def test_leaking_texts_names_field_and_index():
    exercise = Exercise(
        order=3, prompt="כמה זה 2/3 ועוד 3/4?", correct_answer="17/12",
        scaffold_steps=["מצאו מכנה משותף", "חברו ותקבלו 1 5/12"],
    )
    findings = list(leaking_texts([exercise]))
    assert [(f.exercise_order, f.field, f.index) for f in findings] == [(3, "scaffold_steps", 1)]


def _committed_units():
    files = sorted((EVAL_DIR / "results" / "dev_runs").glob("*.json"))
    files.append(EVAL_DIR / "gold_standard" / "unit_01_math_fractions_g5.json")
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        package = data if "reference_metadata" in data else data.get("package")
        if isinstance(package, dict) and package.get("lessons"):
            yield path.name, [
                exercise
                for lesson in package["lessons"]
                for exercise in LessonUnit.model_validate(lesson).exercises
            ]


def test_committed_units_flag_only_the_two_known_leaks():
    """Measured precision. 247 hints and steps across every committed unit,
    and exactly two state their answer, both scaffold steps, both listed as
    contested in the stress test seeds. The tutor's own bias flags 28."""
    found = {
        (name, finding.exercise_order, finding.field, finding.index)
        for name, exercises in _committed_units()
        for finding in leaking_texts(exercises)
    }
    assert found == {
        ("math_fractions_g5.iter3.json", 1, "scaffold_steps", 3),
        ("math_fractions_g5.json", 5, "scaffold_steps", 2),
    }
