"""GET /api/analytics/assignment/{key} contract tests (FR8, Step 5.2).

Firestore is replaced here, so these are about the route: the roster it
reports on, the shape it returns, the status codes, and the two promises the
response makes, that no personal data passes through it (NFR5) and that no
learning gain is invented (R1). The arithmetic itself is proven in
test_telemetry_math.py and the whole chain against a real emulator in the
Step 5.2 acceptance harness.

Every expected number below is computed by hand in a comment beside it.
"""
from datetime import datetime, timedelta, timezone

from httpx import ASGITransport, AsyncClient

from app.api import deps
from app.api.routes import analytics as analytics_route
from app.main import app

T0 = datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc)
ASSIGNMENT = "a1"


def beat(student: str, offset_s: int, exercise: str, hsrc: int = 0) -> dict:
    return {
        "studentKey": student,
        "exerciseKey": exercise,
        "assignmentKey": ASSIGNMENT,
        "attSeconds": 15.0,
        "hsrcCount": hsrc,
        "timestamp": (T0 + timedelta(seconds=offset_s)).isoformat(),
    }


# s1 worked 45s on e1 (3 beats) and 30s on e2 (2 beats), asked twice, finished.
# s2 has one beat, then another 200s later, which is past the 90s cutoff, so
# two episodes of 15s. Asked nothing, did not finish.
# s3 is on the roster and has no telemetry at all.
FIXTURE = {
    "assignment": {
        "moduleKey": "m1",
        "teacherKey": "t1",
        "assignedTo": ["s1", "s2", "s3"],
        "status": "active",
    },
    "events": [
        beat("s1", 0, "e1", hsrc=1),
        beat("s1", 15, "e1"),
        beat("s1", 30, "e1", hsrc=1),
        beat("s1", 45, "e2"),
        beat("s1", 60, "e2"),
        beat("s2", 0, "e1"),
        beat("s2", 200, "e1"),
    ],
    "progress": [
        {"assignmentKey": ASSIGNMENT, "studentKey": "s1", "isCompleted": True},
        {"assignmentKey": ASSIGNMENT, "studentKey": "s2", "isCompleted": False},
    ],
}


def override_role(role: str, uid: str = "t1"):
    async def fake_verify() -> dict:
        return {"uid": uid, "role": role}

    return fake_verify


def use_fixture(monkeypatch, inputs):
    monkeypatch.setattr(
        analytics_route, "fetch_assignment_analytics_inputs", lambda key: inputs
    )


async def get_analytics(key: str = ASSIGNMENT):
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.get(f"/api/analytics/assignment/{key}")


async def test_student_token_is_forbidden():
    """NFR4: analytics are a teacher surface."""
    app.dependency_overrides[deps.verify_token] = override_role("student", "s1")
    try:
        response = await get_analytics()
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 403


async def test_missing_assignment_is_404(monkeypatch):
    """Not an empty dashboard, which would look like a class that did nothing."""
    use_fixture(monkeypatch, None)
    app.dependency_overrides[deps.verify_token] = override_role("teacher")
    try:
        response = await get_analytics("no_such_assignment")
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 404


async def test_aggregates_match_the_hand_computed_values(monkeypatch):
    use_fixture(monkeypatch, FIXTURE)
    app.dependency_overrides[deps.verify_token] = override_role("teacher")
    try:
        response = await get_analytics()
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["assignmentKey"] == ASSIGNMENT
    rows = {row["studentKey"]: row for row in body["students"]}
    assert set(rows) == {"s1", "s2", "s3"}

    # s1: episodes are e1 = 15 * 3 = 45 and e2 = 15 * 2 = 30.
    # ATT = median{30, 45} = 37.5
    # HSR = 2 requests / 2 attempted problems = 1.0
    # TCV = all 5 beats on a completed unit = 15 * 5 = 75.0
    assert rows["s1"]["attSeconds"] == 37.5
    assert rows["s1"]["hsr"] == 1.0
    assert rows["s1"]["tcvSeconds"] == 75.0
    assert rows["s1"]["completed"] is True

    # s2: the 200s gap splits one run into two episodes of 15s each.
    # ATT = median{15, 15} = 15.0
    # HSR = 0 requests / 1 attempted problem = 0.0, a real zero
    # TCV = null, because the unit is not finished
    assert rows["s2"]["attSeconds"] == 15.0
    assert rows["s2"]["hsr"] == 0.0
    assert rows["s2"]["tcvSeconds"] is None
    assert rows["s2"]["completed"] is False


async def test_a_student_who_never_started_is_reported_as_unknown(monkeypatch):
    """The row exists, and every metric is null rather than zero. A teacher
    has to be able to tell this apart from a student who scored badly."""
    use_fixture(monkeypatch, FIXTURE)
    app.dependency_overrides[deps.verify_token] = override_role("teacher")
    try:
        response = await get_analytics()
    finally:
        app.dependency_overrides.clear()

    rows = {row["studentKey"]: row for row in response.json()["students"]}
    assert rows["s3"]["attSeconds"] is None
    assert rows["s3"]["hsr"] is None
    assert rows["s3"]["tcvSeconds"] is None
    assert rows["s3"]["completed"] is False


async def test_ngs_is_never_invented(monkeypatch):
    """R1. Hake's gain needs a pre test and a post test, which no collection
    holds until the pilot (Step 5.6), so every row reports null."""
    use_fixture(monkeypatch, FIXTURE)
    app.dependency_overrides[deps.verify_token] = override_role("teacher")
    try:
        response = await get_analytics()
    finally:
        app.dependency_overrides.clear()

    assert all(row["ngs"] is None for row in response.json()["students"])


async def test_no_personal_data_crosses_the_wire(monkeypatch):
    """NFR5: keys and numbers only. Names are joined in the browser from a
    collection the teacher may already read."""
    enriched = {
        **FIXTURE,
        "assignment": {**FIXTURE["assignment"], "assignedTo": ["s1", "s2", "s3"]},
    }
    use_fixture(monkeypatch, enriched)
    app.dependency_overrides[deps.verify_token] = override_role("teacher")
    try:
        response = await get_analytics()
    finally:
        app.dependency_overrides.clear()

    raw = response.text
    for forbidden in ("@", "name", "email", "displayName", "prompt", "answer"):
        assert forbidden not in raw
    row_keys = set(response.json()["students"][0])
    assert row_keys == {"studentKey", "attSeconds", "tcvSeconds", "hsr", "ngs", "completed"}
