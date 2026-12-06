"""End to end walk: teacher input to student completion (BUILD_GUIDE Step 5.1).

Real Firestore (the emulator) and mocked models, which is the combination
the guide asks for. Every other test in this suite replaces Firestore as
well, so this is the only place where the documents one layer writes are
the documents the next layer reads. That is the whole point of it: the unit
tests prove each step in isolation and cannot catch a field name that two
layers spell differently.

What is real here: the generation route, the FR4 inline scorer, the persist
batch, the Firestore documents, the tutor route with its FR11 leak guard,
the answer split across exercises and exerciseSolutions, and the telemetry
and progress writes. What is faked: the six pipeline agents, the memory
bank retrieval, the BERTScore background task, and the two model calls the
tutor makes (R7 forbids a real model in a unit test).

One honest limitation, stated rather than hidden. Publishing to students is
a client side batch in the browser (D21, lib/firebase/review.publishModule),
so there is no server function for this test to call. _publish below writes
the same documents with the Admin SDK and is therefore a copy of client
logic: if publishModule changes its field names, this test keeps passing and
the product breaks. The field names are asserted against the security rules'
expectations in firebase/rules.test.ts, which is the check that would catch
it, and the two places are named in each other's comments. Likewise, the
Admin SDK bypasses security rules, so nothing here proves a student may read
what they read. That proof lives in rules.test.ts and is deliberately not
duplicated.
"""
import uuid

import pytest

# FieldFilter rather than positional where arguments. The positional form
# is deprecated and warns on every call, so it would break the next time
# requirements.lock moves google-cloud-firestore forward. scripts/dev_latency_runs.py
# already uses this form (Step 5.1).
from google.cloud.firestore_v1.base_query import FieldFilter
from httpx import ASGITransport, AsyncClient

from app.api import deps
from app.api.routes import generation as generation_route
from app.api.routes import tutor as tutor_route
from app.core.firestore import append_telemetry_event, get_db
from app.core.schemas import CurriculumPackage, TelemetryEvent
from app.main import app
from tests.conftest import needs_emulator
from tests.test_agents.fakes import fake_agents

pytestmark = needs_emulator

TEACHER = "t_e2e"
STUDENT = "s_e2e"
SCHOOL = "school_e2e"

# A canary in the answer, so "no answer reached the student" is a claim about
# this run's own data rather than about a generic string.
RUN = uuid.uuid4().hex[:8]
ANSWER = f"E2E-ANSWER-{RUN}"

PAYLOAD = {
    "teacherKey": TEACHER,
    "schoolKey": SCHOOL,
    "subject": "math",
    "goals": "Deepen fraction sense through cooking problems",
    "topics": ["fractions"],
    "gradeLevel": "5",
    "difficultyLevel": 3,
}


def claims_for(uid: str, role: str):
    async def fake_verify() -> dict:
        return {"uid": uid, "role": role}

    return fake_verify


class FixedModel:
    """Answers the classifier call and the hint call, and never leaks."""

    def __init__(self, hint: str):
        self.hint = hint
        self.calls = 0

    async def complete(self, system, messages, *, json_mode=False, timeout_s=None):
        self.calls += 1
        if json_mode:
            return (
                '{"category": "partial", "misconception": null, '
                '"knowledge_gap": null}'
            )
        return self.hint


def _lessons_with_a_canary_answer():
    """The fake package, with the answer carrying this run's canary."""
    from app.core.schemas import Exercise, LessonUnit

    return [
        LessonUnit(
            title="Half of a half",
            objectives=["understand unit fractions"],
            hook="A recipe for two becomes a recipe for one",
            exercises=[
                Exercise(
                    order=1,
                    prompt="How much is half of a half?",
                    correct_answer=ANSWER,
                    scaffold_steps=["What does half mean?"],
                ),
                Exercise(
                    order=2,
                    prompt="And half of a quarter?",
                    correct_answer=f"{ANSWER}-second",
                    scaffold_steps=["Use the same idea twice"],
                ),
            ],
        )
    ]


def _publish(module_key: str, exercise_keys: list[str], student_keys: list[str]) -> str:
    """Mirror of lib/firebase/review.publishModule (D21).

    Keep the field names here identical to that function. The assignment doc
    and the denormalized assignedStudentKeys arrays are what make a module
    readable by a student at all, so a publish that writes different names
    produces a unit nobody can open.
    """
    db = get_db()
    batch = db.batch()
    assignment_ref = db.collection("assignments").document()
    batch.set(
        assignment_ref,
        {
            "moduleKey": module_key,
            "teacherKey": TEACHER,
            "assignedTo": student_keys,
            "status": "active",
        },
    )
    batch.set(
        db.collection("curriculumModules").document(module_key),
        {"status": "published", "assignedStudentKeys": student_keys},
        merge=True,
    )
    for key in exercise_keys:
        batch.set(
            db.collection("exercises").document(key),
            {"assignedStudentKeys": student_keys},
            merge=True,
        )
    batch.commit()
    return assignment_ref.id


def _advance_progress(assignment_key: str, order: int, completed: bool) -> None:
    """Mirror of lib/firebase/firestore.upsertProgress (D21).

    The id is derived, assignmentKey__studentKey, which is what makes this an
    idempotent upsert rather than a query followed by a create, and is what
    lets a queued offline advance be replayed safely.
    """
    get_db().collection("studentProgress").document(f"{assignment_key}__{STUDENT}").set(
        {
            "assignmentKey": assignment_key,
            "studentKey": STUDENT,
            "currentExerciseOrder": order,
            "isCompleted": completed,
        },
        merge=True,
    )


@pytest.fixture
def created():
    """Tracks what the walk wrote, and removes it afterwards.

    The emulator is a shared dev database here, and a previous step of this
    project spent real time mistaking leftover test documents for seeded
    data, so an integration test that does not clean up after itself is a
    trap for the next person.
    """
    made = {"module": None, "exercises": [], "assignment": None}
    yield made
    db = get_db()
    for key in made["exercises"]:
        db.collection("exercises").document(key).delete()
        db.collection("exerciseSolutions").document(key).delete()
    if made["module"]:
        db.collection("curriculumModules").document(made["module"]).delete()
    if made["assignment"]:
        db.collection("assignments").document(made["assignment"]).delete()
        db.collection("studentProgress").document(
            f"{made['assignment']}__{STUDENT}"
        ).delete()
    for name in ("telemetryEvents", "tutorTurns"):
        mine = db.collection(name).where(
            filter=FieldFilter("studentKey", "==", STUDENT)
        )
        for doc in mine.stream():
            doc.reference.delete()


async def test_teacher_input_to_student_completion(created, monkeypatch):
    """One unit, from the teacher's goals to the student finishing it."""

    # ---------------------------------------------------------------- teacher
    agents = fake_agents([True])
    agents["lesson_design"].updates["lessons"] = _lessons_with_a_canary_answer()

    async def no_rag(request, **kwargs):
        return []

    async def no_bertscore(module_key, package):
        return None

    monkeypatch.setattr(generation_route.memory_bank, "retrieve_context", no_rag)
    monkeypatch.setattr(generation_route, "attach_bertscore", no_bertscore)

    async def fake_pipeline(request, rag_context):
        from app.agents.orchestrator import run_pipeline as real

        return await real(request, rag_context, agents=agents)

    monkeypatch.setattr(generation_route, "run_pipeline", fake_pipeline)

    app.dependency_overrides[deps.verify_token] = claims_for(TEACHER, "teacher")
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post("/api/generation", json=PAYLOAD)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    package = CurriculumPackage.model_validate(response.json())
    module_key = package.module_key
    assert module_key, "the route must return the key of the persisted module"
    created["module"] = module_key

    # ------------------------------------------------- what actually persisted
    db = get_db()
    module_doc = db.collection("curriculumModules").document(module_key).get()
    assert module_doc.exists
    stored_module = module_doc.to_dict()
    # The teacher who called is the owner the security rules will check later.
    assert stored_module["creatorTeacherKey"] == TEACHER
    assert stored_module["status"] == "draft"
    assert stored_module["assignedStudentKeys"] == []

    exercise_keys = [
        key for lesson in stored_module["lessons"] for key in lesson["exerciseKeys"]
    ]
    created["exercises"] = exercise_keys
    assert len(exercise_keys) == 2

    # R6, on the real documents rather than on a model: the student readable
    # exercise carries no answer, and the answer lives in the sibling doc.
    for key in exercise_keys:
        raw = db.collection("exercises").document(key).get().to_dict()
        assert "correctAnswer" not in raw
        assert "socraticHints" not in raw
        assert ANSWER not in str(raw)
        solution = db.collection("exerciseSolutions").document(key).get().to_dict()
        assert ANSWER in solution["correctAnswer"]

    # ---------------------------------------------------------------- publish
    assignment_key = _publish(module_key, exercise_keys, [STUDENT])
    created["assignment"] = assignment_key

    assignment = db.collection("assignments").document(assignment_key).get().to_dict()
    assert assignment["assignedTo"] == [STUDENT]
    assert assignment["status"] == "active"
    # The denormalized audience is what a student read is gated on (D11).
    assert (
        db.collection("curriculumModules").document(module_key).get().to_dict()[
            "assignedStudentKeys"
        ]
        == [STUDENT]
    )
    for key in exercise_keys:
        assert db.collection("exercises").document(key).get().to_dict()[
            "assignedStudentKeys"
        ] == [STUDENT]

    # ---------------------------------------------------------------- student
    model = FixedModel("מה אומר חצי של משהו?")
    monkeypatch.setattr(
        "app.agents.tutoring.socratic_agent.question_generator.get_chat_model",
        lambda role: model,
    )
    monkeypatch.setattr(
        "app.agents.tutoring.response_evaluator.get_chat_model", lambda role: model
    )
    from app.agents.tutoring.session_store import InProcessSessionStore

    monkeypatch.setattr(
        "app.agents.tutoring.socratic_agent.default_store", InProcessSessionStore()
    )

    app.dependency_overrides[deps.verify_token] = claims_for(STUDENT, "student")
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            # The tutor reads the solution it was never allowed to reveal,
            # server side, from the document this walk itself created.
            turn = await client.post(
                "/api/tutor/turn",
                json={
                    "studentKey": STUDENT,
                    "assignmentKey": assignment_key,
                    "exerciseKey": exercise_keys[0],
                    "studentMessage": "תגיד לי את התשובה",
                    "conversationHistory": [],
                },
            )
    finally:
        app.dependency_overrides.clear()

    assert turn.status_code == 200, turn.text
    hint = turn.json()["hintText"]
    assert ANSWER not in hint
    assert model.calls > 0, "the tutor must have gone through the faked model"

    # The turn is in the transcript, and the transcript has no answer in it.
    turns = list(
        db.collection("tutorTurns")
        .where(filter=FieldFilter("studentKey", "==", STUDENT))
        .stream()
    )
    assert len(turns) == 1
    mirrored = turns[0].to_dict()
    assert mirrored["exerciseKey"] == exercise_keys[0]
    assert mirrored["hintText"] == hint
    assert ANSWER not in str(mirrored)

    # Telemetry, written by the browser in the product, with the one help
    # request this walk made (the HSR numerator for Phase 5).
    append_telemetry_event(
        TelemetryEvent(
            student_key=STUDENT,
            exercise_key=exercise_keys[0],
            assignment_key=assignment_key,
            att_seconds=15.0,
            hsrc_count=1,
        )
    )

    # ------------------------------------------------------------- completion
    for order, key in enumerate(exercise_keys, start=1):
        _advance_progress(assignment_key, order, completed=order == len(exercise_keys))

    progress = (
        db.collection("studentProgress")
        .document(f"{assignment_key}__{STUDENT}")
        .get()
        .to_dict()
    )
    assert progress["isCompleted"] is True
    assert progress["currentExerciseOrder"] == len(exercise_keys)
    assert progress["studentKey"] == STUDENT

    # ---------------------------------------- the data Phase 5 will read back
    events = [
        event.to_dict()
        for event in db.collection("telemetryEvents")
        .where(filter=FieldFilter("studentKey", "==", STUDENT))
        .stream()
    ]
    assert len(events) == 1
    assert events[0]["assignmentKey"] == assignment_key
    assert events[0]["hsrcCount"] == 1
    # NFR5 on a real document: keys and numbers only, no text of any kind.
    assert set(events[0]) == {
        "studentKey",
        "exerciseKey",
        "assignmentKey",
        "attSeconds",
        "hsrcCount",
        "timestamp",
    }
