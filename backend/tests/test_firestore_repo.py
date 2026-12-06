"""Repository round trip tests against the Firestore emulator (Step 2.3).

Skipped automatically when the emulator is not running, per conftest
principles. CI runs the backend job without an emulator, so these are a
local and rules-job concern.
"""
import pytest

# FieldFilter rather than positional where arguments. The positional form
# is deprecated and warns on every call, so it would break the next time
# requirements.lock moves google-cloud-firestore forward. scripts/dev_latency_runs.py
# already uses this form (Step 5.1).
from google.cloud.firestore_v1.base_query import FieldFilter

from tests.conftest import needs_emulator

from app.core.schemas import (
    AssessmentBundle,
    CriticReport,
    CurriculumPackage,
    Exercise,
    FeedbackMemoryRecord,
    LessonUnit,
    QualityScores,
    SocraticHint,
    StoredCurriculumModule,
    StoredExercise,
    TelemetryEvent,
    TutorTurnRecord,
)


# One shared definition, in conftest, so this file and the end to end walk
# cannot disagree about whether the emulator is there (Step 5.1).
pytestmark = needs_emulator


@pytest.fixture
def sample_package() -> CurriculumPackage:
    def exercise(order: int) -> Exercise:
        return Exercise(
            order=order,
            prompt=f"Exercise {order} prompt",
            correct_answer=f"answer {order}",
            socratic_hints=[SocraticHint(hint_order=1, hint_text="What do you know so far?")],
            scaffold_steps=["read", "plan", "solve"],
        )

    return CurriculumPackage(
        title="Fractions in the kitchen",
        subject="math",
        grade_level="5",
        difficulty_level=3,
        summary="מדריך קצר למורה על שברים במטבח",
        weekly_sequence=["week 1 intro", "week 2 practice"],
        lessons=[
            LessonUnit(
                title="Half of a half",
                objectives=["understand unit fractions"],
                hook="A recipe for two becomes a recipe for one",
                exercises=[exercise(1), exercise(2)],
            ),
            LessonUnit(
                title="Comparing fractions",
                objectives=["order fractions"],
                hook="Which slice is bigger?",
                exercises=[exercise(3)],
            ),
        ],
        assessment=AssessmentBundle(
            rubric="3 levels", diagnostics=["pre q1"], exit_tickets=["exit q1"]
        ),
        critic_report=CriticReport(approved=True, issues=[], regeneration_cycles_used=0),
        quality_scores=QualityScores(),
    )


def test_curriculum_package_round_trip(sample_package):
    from app.core.firestore import get_db, save_curriculum_package

    module_key = save_curriculum_package(sample_package, teacher_key="t_repo")
    assert module_key
    assert sample_package.module_key == module_key

    db = get_db()
    module_doc = db.collection("curriculumModules").document(module_key).get().to_dict()
    assert module_doc["title"] == "Fractions in the kitchen"
    assert module_doc["creatorTeacherKey"] == "t_repo"
    assert module_doc["status"] == "draft"
    assert module_doc["assignedStudentKeys"] == []
    assert len(module_doc["lessons"]) == 2

    # Decoupling: exercises are separate docs linked by moduleKey
    exercises = list(
        db.collection("exercises")
        .where(filter=FieldFilter("moduleKey", "==", module_key))
        .stream()
    )
    assert len(exercises) == 3
    exercise_ids = {snap.id for snap in exercises}
    for lesson_meta in module_doc["lessons"]:
        assert set(lesson_meta["exerciseKeys"]) <= exercise_ids

    # R6: no answer fields anywhere a student could read
    assert "correctAnswer" not in str(module_doc)
    for snap in exercises:
        doc = snap.to_dict()
        assert "correctAnswer" not in doc
        assert "socraticHints" not in doc
        assert doc["assignedStudentKeys"] == []

    # Solutions carry the answers under the same ids
    for snap in exercises:
        solution = db.collection("exerciseSolutions").document(snap.id).get().to_dict()
        assert solution["moduleKey"] == module_key
        assert solution["correctAnswer"].startswith("answer")
        assert solution["socraticHints"][0]["hintText"]


def test_stored_docs_match_the_schemas_the_review_screen_reads(sample_package):
    """The Review Dashboard reassembles a package from these two collections
    (Step 4.3, FR5), so the written shape is a contract, not an accident.

    Without this, dropping a field in save_curriculum_package would leave a
    teacher with an empty review screen and no failing test anywhere.
    """
    from app.core.firestore import get_db, save_curriculum_package

    module_key = save_curriculum_package(sample_package, teacher_key="t_contract")
    db = get_db()

    raw_module = db.collection("curriculumModules").document(module_key).get().to_dict()
    module = StoredCurriculumModule.model_validate(raw_module)
    assert module.title == "Fractions in the kitchen"
    assert module.summary == "מדריך קצר למורה על שברים במטבח"
    assert module.status.value == "draft"
    assert [lesson.title for lesson in module.lessons] == [
        "Half of a half",
        "Comparing fractions",
    ]
    assert module.critic_report is not None
    assert module.quality_scores is not None
    # Every lesson must be able to find its exercises, or the accordion
    # renders a lesson with no content and nothing explains why.
    assert all(lesson.exercise_keys for lesson in module.lessons)

    for lesson in module.lessons:
        for exercise_key in lesson.exercise_keys:
            raw = db.collection("exercises").document(exercise_key).get().to_dict()
            exercise = StoredExercise.model_validate(raw)
            assert exercise.module_key == module_key
            assert exercise.prompt
            # R6 by type: StoredExercise has no answer field to populate,
            # and the raw doc must not smuggle one in either.
            assert "correctAnswer" not in raw
            assert "socraticHints" not in raw


def test_telemetry_append_and_memory_round_trip():
    from app.core.firestore import (
        append_telemetry_event,
        fetch_similar_memories,
        get_db,
        save_feedback_memory,
    )

    append_telemetry_event(
        TelemetryEvent(
            student_key="s_repo",
            exercise_key="e_repo",
            assignment_key="a_repo",
            att_seconds=42.0,
            hsrc_count=2,
        )
    )
    db = get_db()
    events = list(
        db.collection("telemetryEvents")
        .where(filter=FieldFilter("studentKey", "==", "s_repo"))
        .stream()
    )
    assert events
    stored = events[0].to_dict()
    assert stored["attSeconds"] == 42.0
    assert stored["timestamp"] is not None

    memory_id = save_feedback_memory(
        FeedbackMemoryRecord(
            teacher_key="t_repo",
            module_key="m_repo",
            teacher_modifications="Prefer word problems over bare drills",
            semantic_distance=0.42,
            adapted_context_vector=[0.1, 0.2, 0.3],
        )
    )
    assert memory_id
    recent = fetch_similar_memories(vector=[0.1, 0.2, 0.3], k=5)
    assert any(m["memoryId"] == memory_id for m in recent)


def test_tutor_turn_mirror_round_trip():
    """The stored document shape the chat UI and Phase 5 both read (D15)."""
    from app.core.firestore import append_tutor_turn, get_db

    turn_id = append_tutor_turn(
        TutorTurnRecord(
            student_key="s_turn",
            assignment_key="a_turn",
            exercise_key="e_turn",
            student_message="I am stuck on the common denominator",
            hint_text="What do the two denominators have in common?",
            hint_level=2,
            tone="encouraging",
        )
    )
    assert turn_id

    db = get_db()
    stored = db.collection("tutorTurns").document(turn_id).get().to_dict()
    assert stored["studentKey"] == "s_turn"
    assert stored["exerciseKey"] == "e_turn"
    assert stored["hintLevel"] == 2
    assert stored["tone"] == "encouraging"
    # camelCase on the wire, snake_case in Python (ApiModel alias generator).
    assert "student_key" not in stored
    # The server stamps it, so it is present without the caller sending one.
    assert stored["createdAt"] is not None
    # The transcript is addressed by query, so the keys the client filters on
    # have to be on the document itself.
    # The emulator keeps data between runs, so look for this turn among any
    # earlier ones and delete it after, instead of expecting a single match.
    found = {
        doc.id
        for doc in db.collection("tutorTurns")
        .where(filter=FieldFilter("studentKey", "==", "s_turn"))
        .where(filter=FieldFilter("exerciseKey", "==", "e_turn"))
        .stream()
    }
    db.collection("tutorTurns").document(turn_id).delete()
    assert turn_id in found
