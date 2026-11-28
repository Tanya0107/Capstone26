"""Firebase Admin SDK client + typed repository helpers.

The backend is the ONLY writer of feedbackMemoryBank and the only component
allowed to read exerciseSolutions on behalf of students (FR11, R6, D11).
All docs are stored camelCase to match models.ts and the security rules.
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Optional

import firebase_admin
import google.auth.credentials
from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector
from firebase_admin import credentials, firestore
from google.cloud import firestore as google_firestore

from app.config import get_settings
from app.core.schemas import (
    CurriculumModule,
    CurriculumPackage,
    ExerciseSolution,
    FeedbackMemoryRecord,
    TelemetryEvent,
    TutorTurnRecord,
)


@lru_cache
def get_db() -> google_firestore.Client:
    settings = get_settings()
    project_id = settings.firebase_project_id or "demo-project"
    if settings.use_firestore_emulator:
        # The Admin SDK insists on real credentials even against the
        # emulator, so build the underlying client with anonymous ones.
        os.environ.setdefault("FIRESTORE_EMULATOR_HOST", settings.firestore_emulator_host)
        return google_firestore.Client(
            project=project_id,
            credentials=google.auth.credentials.AnonymousCredentials(),
        )
    if not firebase_admin._apps:
        firebase_admin.initialize_app(
            credentials.ApplicationDefault(), {"projectId": project_id}
        )
    return firestore.client()


def save_curriculum_package(package: CurriculumPackage, teacher_key: str) -> str:
    """Persist a CurriculumPackage into curriculumModules + exercises +
    exerciseSolutions in one batched write (Fig 4, D11). Returns the new
    moduleKey and fills module_key and exercise_id fields on the package.

    Exercises are decoupled docs linked by moduleKey to avoid document size
    bottlenecks. Answer fields go only to exerciseSolutions. The module doc
    keeps lesson metadata with exerciseKeys so the teacher Review Dashboard
    can reassemble the full package from its readable collections.
    """
    db = get_db()
    batch = db.batch()
    module_ref = db.collection("curriculumModules").document()

    lessons_meta = []
    for lesson in package.lessons:
        exercise_keys = []
        for exercise in lesson.exercises:
            exercise_ref = db.collection("exercises").document()
            solution_ref = db.collection("exerciseSolutions").document(exercise_ref.id)
            exercise.exercise_id = exercise_ref.id
            exercise.module_key = module_ref.id
            batch.set(exercise_ref, {
                "moduleKey": module_ref.id,
                "order": exercise.order,
                "prompt": exercise.prompt,
                "scaffoldSteps": exercise.scaffold_steps,
                "assignedStudentKeys": [],
            })
            solution = ExerciseSolution(
                solution_id=exercise_ref.id,
                exercise_key=exercise_ref.id,
                module_key=module_ref.id,
                correct_answer=exercise.correct_answer,
                socratic_hints=exercise.socratic_hints,
            )
            batch.set(solution_ref, solution.model_dump(by_alias=True, exclude={"solution_id"}))
            exercise_keys.append(exercise_ref.id)
        lessons_meta.append({
            "title": lesson.title,
            "objectives": lesson.objectives,
            "hook": lesson.hook,
            "exerciseKeys": exercise_keys,
        })

    module = CurriculumModule(
        module_id=module_ref.id,
        title=package.title,
        subject=package.subject,
        grade_level=package.grade_level,
        difficulty_level=package.difficulty_level,
        creator_teacher_key=teacher_key,
    )
    module_doc = module.model_dump(by_alias=True, exclude={"module_id", "created_at"})
    module_doc.update({
        "createdAt": firestore.SERVER_TIMESTAMP,
        # The Package Agent writes a teacher guide summary and the Review
        # Dashboard is its only reader, so dropping it here discarded the
        # output entirely. StoredCurriculumModule keeps it optional because
        # modules persisted before this change do not carry one.
        "summary": package.summary,
        "weeklySequence": package.weekly_sequence,
        "lessons": lessons_meta,
        "assessment": package.assessment.model_dump(by_alias=True),
        "criticReport": package.critic_report.model_dump(by_alias=True),
        "qualityScores": package.quality_scores.model_dump(by_alias=True),
        "generationLatencySeconds": package.generation_latency_seconds,
    })
    batch.set(module_ref, module_doc)
    batch.commit()

    package.module_key = module_ref.id
    return module_ref.id


def patch_module_quality_scores(module_key: str, scores: dict) -> None:
    """Merge scores into a persisted module's qualityScores map (FR4).

    Used by the post response BERTScore task (D17). Dotted field paths
    update single map keys, so a late arriving BERTScore cannot overwrite
    the ROUGE-L the request already wrote.
    """
    db = get_db()
    updates = {f"qualityScores.{key}": value for key, value in scores.items()}
    db.collection("curriculumModules").document(module_key).update(updates)


def append_telemetry_event(event: TelemetryEvent) -> None:
    """Append only write into telemetryEvents (NFR5, keys only, no PII)."""
    db = get_db()
    ref = db.collection("telemetryEvents").document()
    doc = event.model_dump(by_alias=True, exclude={"event_id", "timestamp"})
    doc["timestamp"] = event.timestamp or firestore.SERVER_TIMESTAMP
    ref.set(doc)


def append_tutor_turn(record: TutorTurnRecord) -> str:
    """Append only write into tutorTurns (D15, FR13 history). Returns the id.

    Written here rather than by the browser because the hint text is the
    server's own output and the FR11 leak guard ran on this side. A client
    written transcript could disagree with what the tutor actually said, and
    it is the transcript that Phase 5 analyses.

    createdAt is the server clock, which is the opposite of the choice D22
    made for telemetry beats. The reason the cases differ: a beat may sit in
    an offline queue for minutes and its own timestamp is the measurement,
    while a turn is written by the server the moment it finishes generating,
    so there is no gap for a server stamp to collapse.
    """
    db = get_db()
    ref = db.collection("tutorTurns").document()
    doc = record.model_dump(by_alias=True, exclude={"turn_id", "created_at"})
    doc["createdAt"] = firestore.SERVER_TIMESTAMP
    ref.set(doc)
    return ref.id


def save_feedback_memory(record: FeedbackMemoryRecord) -> str:
    """Store one teacher edit memory (FR6). Returns the new memoryId.

    adapted_context_vector is stored as a Firestore Vector so find_nearest
    can search it, backed by the single field vector index in
    firebase/firestore.indexes.json (D3).
    """
    db = get_db()
    ref = db.collection("feedbackMemoryBank").document()
    doc = record.model_dump(by_alias=True, exclude={"memory_id", "created_at"})
    doc["adaptedContextVector"] = Vector(record.adapted_context_vector)
    doc["createdAt"] = firestore.SERVER_TIMESTAMP
    ref.set(doc)
    return ref.id


def fetch_similar_memories(vector: list[float], k: int = 5) -> list[dict]:
    """RAG retrieval for the Orchestrator (Fig 3, Memory Layer).

    Firestore native vector search with COSINE distance (D3). The returned
    distance is 1 minus cosine similarity, so smaller is more similar, the
    same scale as the stored semanticDistance.
    """
    db = get_db()
    query = db.collection("feedbackMemoryBank").find_nearest(
        vector_field="adaptedContextVector",
        query_vector=Vector(vector),
        limit=k,
        distance_measure=DistanceMeasure.COSINE,
        distance_result_field="vectorDistance",
    )
    results = []
    for snap in query.stream():
        doc = snap.to_dict()
        doc["memoryId"] = snap.id
        # The stored Vector is not JSON serializable and callers only need
        # the text, drop it rather than leak it into prompt context
        doc.pop("adaptedContextVector", None)
        results.append(doc)
    return results


def count_feedback_memories(limit: int = 1) -> int:
    """Cheap emptiness probe for the cold start loader."""
    db = get_db()
    return sum(1 for _ in db.collection("feedbackMemoryBank").limit(limit).stream())


def fetch_assignment_analytics_inputs(assignment_key: str) -> Optional[dict]:
    """Everything one assignment's analytics needs, in three reads (FR8).

    Returns None when the assignment does not exist, so the route can answer
    404 rather than an empty dashboard that looks like a class which did no
    work.

    The roster comes from the assignment itself rather than from whoever
    happens to have telemetry, because a teacher needs to see the student who
    has not started at all, and that student appears in no other collection.

    No limit is placed on the event read. One beat is 15 seconds, so a class
    of 12 working for an hour is a few thousand documents, which is fine, and
    a term of use would be more. A limit is still the wrong fix: it would
    silently drop beats and understate every metric computed from them, and a
    metric that is quietly wrong is worse than a query that is slow. If this
    needs to scale, the shape to reach for is a periodic rollup document, not
    a truncated read.
    """
    db = get_db()
    assignment = db.collection("assignments").document(assignment_key).get()
    if not assignment.exists:
        return None
    events = [
        doc.to_dict()
        for doc in db.collection("telemetryEvents")
        .where(filter=FieldFilter("assignmentKey", "==", assignment_key))
        .stream()
    ]
    progress = [
        doc.to_dict()
        for doc in db.collection("studentProgress")
        .where(filter=FieldFilter("assignmentKey", "==", assignment_key))
        .stream()
    ]
    return {"assignment": assignment.to_dict(), "events": events, "progress": progress}


def get_exercise_with_solution(exercise_key: str) -> Optional[dict]:
    """Read one exercise joined with its teacher only solution (R6, D11).

    This is the single server side path that reads correctAnswer and
    socraticHints on a student's behalf. The Admin SDK bypasses the
    security rules, which is exactly why the tutor runs here and never in
    the student client. The joined dict must never be returned to a
    student, only the generated hint is.
    """
    db = get_db()
    exercise = db.collection("exercises").document(exercise_key).get()
    if not exercise.exists:
        return None
    data = exercise.to_dict() or {}
    data["exerciseKey"] = exercise_key
    solution = db.collection("exerciseSolutions").document(exercise_key).get()
    if solution.exists:
        payload = solution.to_dict() or {}
        data["correctAnswer"] = payload.get("correctAnswer", "")
        data["socraticHints"] = payload.get("socraticHints", [])
    else:
        data.setdefault("correctAnswer", "")
        data.setdefault("socraticHints", [])

    module_key = data.get("moduleKey")
    if module_key:
        module = db.collection("curriculumModules").document(module_key).get()
        if module.exists:
            payload = module.to_dict() or {}
            data["subject"] = payload.get("subject", "")
            data["gradeLevel"] = payload.get("gradeLevel", "")
    return data
