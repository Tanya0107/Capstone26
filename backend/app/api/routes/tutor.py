"""Socratic tutoring endpoints (FR11, FR12).

POST /api/tutor/turn         one dialogue turn, non streaming
POST /api/tutor/turn/stream  the same turn revealed over SSE (NFR8)

Transport is student to FastAPI over SSE (D15). The stream reveals text
that has already passed the FR11 leak guard, it never forwards raw model
tokens, see socratic_agent.stream_turn.

Every completed turn is also mirrored into Firestore tutorTurns, which is
the second half of D15: SSE carries the live turn, the mirror keeps the
transcript for FR13 history and Phase 5 analytics. The mirror is written
after the turn is generated and is deliberately non fatal, see _mirror.
"""
import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.agents.tutoring import socratic_agent
from app.api.deps import require_student
from app.core.firestore import append_tutor_turn, get_exercise_with_solution
from app.core.schemas import TutorTurnRecord, TutorTurnRequest, TutorTurnResponse

logger = logging.getLogger(__name__)

router = APIRouter()


def _authorize(request: TutorTurnRequest, claims: dict) -> dict:
    """Students may only tutor as themselves (NFR4), and the exercise must
    exist. Resolved before streaming starts so a 404 is still possible."""
    if request.student_key != claims.get("uid"):
        raise HTTPException(status_code=403, detail="Tutoring is per student")
    exercise = get_exercise_with_solution(request.exercise_key)
    if exercise is None:
        raise HTTPException(status_code=404, detail="Exercise not found")
    return exercise


async def _mirror(request: TutorTurnRequest, response: TutorTurnResponse) -> None:
    """Mirror one completed turn into tutorTurns (D15, FR13).

    Failure here is logged and swallowed on purpose. The child has already
    been given the hint by the time this runs, so raising would turn a
    storage problem into a tutoring problem and take away help that was
    already earned. The cost is that the transcript can have holes, which is
    acceptable for history and analytics and is why nothing reads this
    collection to decide what the tutor says next.

    The Firestore client is synchronous, so it goes to a thread rather than
    blocking the event loop, the same way generation.py persists a package.
    """
    try:
        await asyncio.to_thread(
            append_tutor_turn,
            TutorTurnRecord(
                student_key=request.student_key,
                assignment_key=request.assignment_key,
                exercise_key=request.exercise_key,
                student_message=request.student_message,
                hint_text=response.hint_text,
                hint_level=response.hint_level,
                affective_state=response.affective_state,
                tone=response.tone,
            ),
        )
    except Exception:  # noqa: BLE001 - a transcript gap must not fail a turn
        logger.exception("tutorTurns mirror failed for exercise %s", request.exercise_key)


@router.post("/turn", response_model=TutorTurnResponse)
async def tutor_turn(
    request: TutorTurnRequest,
    claims: dict = Depends(require_student),
) -> TutorTurnResponse:
    """Non streaming variant (used by tests).

    Hard rule: the response NEVER contains the exercise's correct answer.
    """
    exercise = _authorize(request, claims)
    response = await socratic_agent.run_turn(request, exercise=exercise)
    await _mirror(request, response)
    return response


@router.post("/turn/stream")
async def tutor_turn_stream(
    request: TutorTurnRequest,
    claims: dict = Depends(require_student),
) -> StreamingResponse:
    """SSE reveal of the same turn (NFR8)."""
    exercise = _authorize(request, claims)

    async def events():
        async for chunk in socratic_agent.stream_turn(request, exercise=exercise):
            if isinstance(chunk, str):
                payload = {"type": "token", "text": chunk}
            else:
                # Mirrored before the done frame rather than after the loop:
                # the tokens are already revealed, so nothing the child is
                # reading waits on this, and a client that disconnects at the
                # end of a turn still leaves the turn in the transcript. Code
                # after the loop would be skipped in that case, because
                # closing the response closes this generator.
                await _mirror(request, chunk)
                payload = {"type": "done", **chunk.model_dump(by_alias=True)}
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
