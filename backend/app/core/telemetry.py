"""Server-side telemetry aggregation (FR8, FR13) + affective inference inputs (FR12).

Definitions (book §Metrics):
  ATT — median duration of constructive input, excluding idle time (Baker et al., 2004)
  TCV — average time to correctly solve an enrichment unit (Gupta & Heggond, 2026)
  HSR — help requests / total problems attempted (Aleven et al., 2003)
  NGS — g = (post - pre) / (100 - pre)   (Hake, 1998)

How these definitions meet the data, settled in Step 5.2 and recorded as D25.

Every function here reads raw telemetryEvents documents, and one document is
one 15s heartbeat rather than a per exercise summary: attSeconds is that one
interval and is 15 on every beat the browser writes, hsrcCount is the help
clicks inside that same interval, and timestamp is the client clock as an ISO
string (Step 4.5 contract notes, D22). So a total is always a sum over beats,
never a field.

Two traps in that shape, both of which these functions handle rather than
assume away. Firestore returns a list in document id order, and a beat id is
studentKey__sessionNonce__sequence whose sequence restarts every session, so
the given order is not time order and everything below sorts by timestamp
first. And the collection holds both shapes of timestamp, an ISO string from
the browser and a real timestamp from append_telemetry_event, so both are
parsed.

Callers are expected to pass one student's events. The route slices per
student, because every one of these metrics is per learner.

Why these return None rather than 0.0 when there is nothing to measure: on a
teacher's dashboard a zero reads as "this student did no work", which is a
very different claim from "nothing was recorded", and the second one is what
missing telemetry actually means. StudentAnalyticsRow already models that
with optional fields.
"""
from __future__ import annotations

from datetime import datetime, timezone
from statistics import median
from typing import Optional

IDLE_CUTOFF_SECONDS = 90  # heartbeats farther apart than this count as idle. TODO: calibrate.


def _moment(event: dict) -> Optional[datetime]:
    """The time a beat happened, from either stored shape.

    Firestore's DatetimeWithNanoseconds subclasses datetime, so a server
    written timestamp needs no special case. A naive value is read as UTC,
    because mixing naive and aware datetimes raises rather than sorting, and
    one unorderable beat would otherwise take out a whole student's figures.
    """
    raw = event.get("timestamp")
    if isinstance(raw, str):
        try:
            raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(raw, datetime):
        return None
    return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)


def _seconds(event: dict) -> float:
    """The active seconds this one beat accrued."""
    try:
        return float(event.get("attSeconds") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _episodes(events: list[dict]) -> list[float]:
    """Durations of the runs of constructive input in these beats.

    An episode ends for either of two reasons. The student stopped working,
    which shows up as consecutive beats farther apart than
    IDLE_CUTOFF_SECONDS, since an idle interval produces no beat at all
    (D22 d). Or the student moved to another problem, which is a different
    task: a child who works 30s on one exercise and 60s on the next has had
    two spells of constructive input, not one of 90s.
    """
    by_exercise: dict[str, list[tuple[datetime, float]]] = {}
    for event in events:
        moment = _moment(event)
        if moment is None:
            continue
        key = str(event.get("exerciseKey") or "")
        by_exercise.setdefault(key, []).append((moment, _seconds(event)))

    episodes: list[float] = []
    for beats in by_exercise.values():
        beats.sort(key=lambda pair: pair[0])
        running = 0.0
        previous: Optional[datetime] = None
        for moment, seconds in beats:
            if previous is not None:
                gap = (moment - previous).total_seconds()
                # Strictly farther apart, so a gap exactly at the cutoff is
                # still one episode. The cutoff is the first idle width.
                if gap > IDLE_CUTOFF_SECONDS:
                    episodes.append(running)
                    running = 0.0
            running += seconds
            previous = moment
        episodes.append(running)
    return episodes


def compute_att(events: list[dict]) -> Optional[float]:
    """Median active time on task across events, idle-time excluded.

    The median, not the mean, which is the book's own wording and matters
    here: one long sitting among several short ones would carry a mean away
    from anything typical, and ATT is meant to describe the usual spell of
    work.
    """
    episodes = _episodes(events)
    if not episodes:
        return None
    return float(median(episodes))


def compute_tcv(events: list[dict], progress: list[dict]) -> Optional[float]:
    """Average active time to complete a unit, over the completed units.

    Progress says which units count: time to *correctly solve* is undefined
    for a unit still in progress, so an unfinished one contributes nothing
    rather than a partial time that would look like a fast solve.

    The wall clock between startedAt and completedAt is deliberately not
    used. A child who starts on Monday and finishes on Tuesday did not spend
    a day solving, and the client cannot report when idleness began (D22 d),
    so the summed beats are the only idle-excluded time available and are
    also the honest one.

    A completed unit with no beats at all is skipped rather than counted as
    zero seconds, since that is missing telemetry and not an instant solve.
    """
    totals: list[float] = []
    for unit in progress:
        if not unit.get("isCompleted"):
            continue
        key = unit.get("assignmentKey")
        total = sum(
            _seconds(event) for event in events if event.get("assignmentKey") == key
        )
        if total > 0:
            totals.append(total)
    if not totals:
        return None
    return sum(totals) / len(totals)


def compute_hsr(events: list[dict]) -> Optional[float]:
    """sum(hsrc_count) / count(problems attempted).

    A problem is attempted when it has at least one beat, which means the
    child actually worked on it: opening an exercise and typing nothing
    produces no beat and is not an attempt. A problem finished without asking
    for help stays in the denominator, since a low ratio is the result the
    metric exists to show.

    Only the Ask the tutor control increments hsrcCount. Revealing a scaffold
    step deliberately does not (D22 e), so this ratio is about tutor help
    alone.
    """
    attempted = {
        str(event.get("exerciseKey")) for event in events if event.get("exerciseKey")
    }
    if not attempted:
        return None
    requests = 0
    for event in events:
        try:
            requests += int(event.get("hsrcCount") or 0)
        except (TypeError, ValueError):
            continue
    return requests / len(attempted)


def compute_ngs(pre: float, post: float) -> float:
    """Hake's normalized gain. Guard the pre==100 edge case."""
    if pre >= 100:
        return 0.0
    return (post - pre) / (100 - pre)
