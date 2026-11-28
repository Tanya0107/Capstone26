"""GET /api/analytics/* — aggregated telemetry for teacher dashboards (FR8, FR13)."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import require_teacher
from app.core.firestore import fetch_assignment_analytics_inputs
from app.core.schemas import AssignmentAnalytics, StudentAnalyticsRow
from app.core.telemetry import compute_att, compute_hsr, compute_tcv

router = APIRouter()


@router.get("/assignment/{assignment_key}", response_model=AssignmentAnalytics)
async def assignment_analytics(
    assignment_key: str, claims: dict = Depends(require_teacher)
) -> AssignmentAnalytics:
    """Aggregate ATT / TCV / HSR / NGS per student for one assignment.

    One row per student on the assignment's roster, including students with
    no telemetry at all, whose metrics come back null. That is the difference
    between a child who worked and scored zero and a child who never opened
    the unit, and a dashboard that cannot tell them apart is useless to a
    teacher.

    ngs is null in every row, and will be until the pilot. Hake's normalized
    gain needs a pre test and a post test score, and no collection in the
    Fig 4 schema holds either: they arrive in Step 5.6. Returning a computed
    looking zero here would be inventing a learning gain, which R1 forbids
    outright, so the field stays null and the dashboard says why.

    No names, emails or answer text pass through this response (NFR5). Rows
    are keyed by studentKey, and the browser joins names from the users
    collection, which a teacher is already allowed to read. So the analytics
    API stays free of personal data even though the screen built on it is
    not.

    Deliberately not cached, against the skeleton's own suggestion of 60s.
    The dashboard fetches when it is opened rather than polling, the read is
    bounded by one assignment, and a teacher who refreshes after a student
    finishes should see that student, not a minute old copy of the class. The
    place to add caching, if the pilot shows it is needed, is the repo read.

    Any teacher may read any assignment's analytics, which is what
    firestore.rules already allows for telemetryEvents and studentProgress.
    Restricting this route to the assignment's own teacher would be stricter
    than the database underneath it and therefore cosmetic, since a teacher
    can query Firestore directly. Tightening it means tightening the rules in
    the same change.
    """
    inputs = await asyncio.to_thread(fetch_assignment_analytics_inputs, assignment_key)
    if inputs is None:
        raise HTTPException(status_code=404, detail="Assignment not found")

    roster = inputs["assignment"].get("assignedTo") or []
    events = inputs["events"]
    progress = inputs["progress"]

    rows: list[StudentAnalyticsRow] = []
    for student_key in roster:
        mine = [event for event in events if event.get("studentKey") == student_key]
        my_progress = [
            unit for unit in progress if unit.get("studentKey") == student_key
        ]
        rows.append(
            StudentAnalyticsRow(
                student_key=student_key,
                att_seconds=compute_att(mine),
                tcv_seconds=compute_tcv(mine, my_progress),
                hsr=compute_hsr(mine),
                ngs=None,
                completed=any(unit.get("isCompleted") for unit in my_progress),
            )
        )

    return AssignmentAnalytics(assignment_key=assignment_key, students=rows)
