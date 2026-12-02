"""Pure math tests for core.telemetry (Step 5.2). No mocks, no I/O.

Every expected value below is computed by hand in its own comment, which is
what BUILD_GUIDE Step 5.2 asks for. A test whose expectation came out of the
implementation proves only that the code does what it does.

The fixtures here are shaped like the documents the browser actually writes,
per the Step 4.5 contract notes: one document is one 15s heartbeat, attSeconds
is that interval alone and is 15 on every real beat, hsrcCount is the help
clicks inside that interval, and timestamp is the client clock as an ISO
string. Two traps the contract calls out are exercised deliberately: the
documents arrive in document id order rather than time order, and eventId
must never be read as a sequence because it restarts per session.
"""
from datetime import datetime, timedelta, timezone

from app.core.telemetry import (
    IDLE_CUTOFF_SECONDS,
    compute_att,
    compute_hsr,
    compute_ngs,
    compute_tcv,
)

T0 = datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone.utc)


def beat(offset_s: int, exercise: str = "e1", hsrc: int = 0, att: float = 15.0) -> dict:
    """One heartbeat document, in the client's own shape."""
    return {
        "studentKey": "s1",
        "exerciseKey": exercise,
        "assignmentKey": "a1",
        "attSeconds": att,
        "hsrcCount": hsrc,
        "timestamp": (T0 + timedelta(seconds=offset_s)).isoformat(),
    }


# --------------------------------------------------------------------- NGS
def test_ngs_hake_formula():
    assert abs(compute_ngs(40, 70) - 0.5) < 1e-9


def test_ngs_perfect_pretest_guard():
    assert compute_ngs(100, 100) == 0.0


# --------------------------------------------------------------------- ATT
def test_att_single_beat_is_that_beat():
    # One beat of 15s is one episode of constructive input. Median of {15} = 15.
    assert compute_att([beat(0)]) == 15.0


def test_att_sums_a_contiguous_run_then_takes_the_median():
    # Four beats 15s apart on one exercise, no gap above the cutoff, so one
    # episode: 15 + 15 + 15 + 15 = 60. Median of {60} = 60.
    events = [beat(0), beat(15), beat(30), beat(45)]
    assert compute_att(events) == 60.0


def test_att_splits_an_episode_at_an_idle_gap():
    # Beats at 0, 15 then at 150. The gap 150 - 15 = 135 exceeds the 90s
    # cutoff, so the student left and came back: two episodes, of 15 + 15 = 30
    # and 15. Median of {30, 15} = (15 + 30) / 2 = 22.5.
    events = [beat(0), beat(15), beat(150)]
    assert compute_att(events) == 22.5


def test_att_does_not_split_at_exactly_the_cutoff():
    # A gap equal to the cutoff is not "farther apart than" it, so these stay
    # one episode: 15 + 15 = 30. Median of {30} = 30.
    events = [beat(0), beat(IDLE_CUTOFF_SECONDS)]
    assert compute_att(events) == 30.0


def test_att_treats_each_exercise_as_its_own_episode():
    # e1 gets two beats (30s), e2 gets four (60s), back to back in time.
    # A different problem is a different task, so these are two episodes
    # rather than one 90s run. Median of {30, 60} = 45.
    events = [
        beat(0, "e1"),
        beat(15, "e1"),
        beat(30, "e2"),
        beat(45, "e2"),
        beat(60, "e2"),
        beat(75, "e2"),
    ]
    assert compute_att(events) == 45.0


def test_att_is_a_median_and_not_a_mean():
    # Episodes of 15, 30 and 300 seconds, one per exercise. The median is 30.
    # The mean would be 115, which one long sitting would have dominated, and
    # the book's definition says median for exactly that reason.
    events = [
        beat(0, "e1"),
        beat(0, "e2"),
        beat(15, "e2"),
        *[beat(i * 15, "e3") for i in range(20)],
    ]
    assert compute_att(events) == 30.0


def test_att_sorts_by_time_and_never_by_document_order():
    # The same three beats as the idle gap case, shuffled the way a Firestore
    # list returns them, which is document id order. Reading them in the given
    # order would see gaps of 150 and -135 and invent different episodes.
    events = [beat(150), beat(0), beat(15)]
    assert compute_att(events) == 22.5


def test_att_accepts_a_datetime_timestamp_as_well_as_a_string():
    # The browser writes an ISO string (D22 b), while append_telemetry_event
    # writes a real server timestamp, so both shapes exist in the collection.
    events = [beat(0), beat(15)]
    for event in events:
        event["timestamp"] = datetime.fromisoformat(event["timestamp"])
    assert compute_att(events) == 30.0


def test_att_without_events_is_unknown_rather_than_zero():
    # Zero would read on a dashboard as "this student did nothing", which is a
    # different claim from "nothing was recorded".
    assert compute_att([]) is None


# --------------------------------------------------------------------- HSR
def test_hsr_is_help_requests_over_problems_attempted():
    # 3 help clicks, spread over 2 exercises that have beats: 3 / 2 = 1.5.
    events = [
        beat(0, "e1", hsrc=1),
        beat(15, "e1", hsrc=0),
        beat(30, "e2", hsrc=2),
    ]
    assert compute_hsr(events) == 1.5


def test_hsr_counts_an_attempted_problem_with_no_help_as_a_denominator():
    # 1 click over 4 exercises = 0.25. A problem solved without asking is the
    # whole point of the ratio, so it must not vanish from the denominator.
    events = [
        beat(0, "e1", hsrc=1),
        beat(15, "e2"),
        beat(30, "e3"),
        beat(45, "e4"),
    ]
    assert compute_hsr(events) == 0.25


def test_hsr_is_zero_when_nothing_was_asked():
    # 0 clicks over 2 attempted problems is a real 0.0, not missing data.
    assert compute_hsr([beat(0, "e1"), beat(15, "e2")]) == 0.0


def test_hsr_without_attempts_is_unknown_rather_than_zero():
    # No attempted problem means no denominator, so the ratio does not exist.
    assert compute_hsr([]) is None


# --------------------------------------------------------------------- TCV
def test_tcv_is_the_active_time_of_a_completed_unit():
    # Six beats of 15s on the assignment = 90s of active time, and the unit is
    # complete, so the time to solve it is 90. Average over one unit = 90.
    events = [beat(i * 15, "e1" if i < 3 else "e2") for i in range(6)]
    progress = [{"assignmentKey": "a1", "studentKey": "s1", "isCompleted": True}]
    assert compute_tcv(events, progress) == 90.0


def test_tcv_ignores_a_unit_that_is_not_finished():
    # Time to *correctly solve* is undefined for a unit still in progress, so
    # an unfinished unit contributes nothing rather than a partial time.
    events = [beat(0), beat(15)]
    progress = [{"assignmentKey": "a1", "studentKey": "s1", "isCompleted": False}]
    assert compute_tcv(events, progress) is None


def test_tcv_averages_across_completed_units():
    # a1 has 2 beats (30s) and a2 has 6 beats (90s), both complete.
    # (30 + 90) / 2 = 60.
    events = [beat(0), beat(15)]
    for i in range(6):
        other = beat(i * 15, "e9")
        other["assignmentKey"] = "a2"
        events.append(other)
    progress = [
        {"assignmentKey": "a1", "studentKey": "s1", "isCompleted": True},
        {"assignmentKey": "a2", "studentKey": "s1", "isCompleted": True},
    ]
    assert compute_tcv(events, progress) == 60.0


def test_tcv_excludes_idle_by_construction_not_by_the_wall_clock():
    # Two beats 10 hours apart, unit complete. The wall clock would say 10
    # hours to solve one unit, which is a night's sleep and not work. Summing
    # the beats gives 30s, which is the time the student was actually working.
    events = [beat(0), beat(36000)]
    progress = [{"assignmentKey": "a1", "studentKey": "s1", "isCompleted": True}]
    assert compute_tcv(events, progress) == 30.0


def test_tcv_without_progress_is_unknown():
    assert compute_tcv([beat(0)], []) is None
