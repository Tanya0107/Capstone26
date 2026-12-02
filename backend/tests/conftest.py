"""Shared fixtures.

Principles:
  * Unit tests NEVER hit real LLMs, use FakeChatModel with canned outputs.
  * Firestore tests run against the Emulator Suite (skip if not running).

On that second principle, hardened in Step 5.1. A skip is invisible by
default, so a suite that silently skips its only integration tests looks
exactly like a suite that passes them. Locally the skip is a convenience and
stays. In CI it would be a lie, so REQUIRE_EMULATOR turns a missing emulator
into a failed run before a single test executes, and the backend CI job sets
it. pytest.ini also carries -ra, so any skip is printed rather than counted
silently.
"""
import os
import socket

import pytest

from app.core.schemas import GenerationRequest


def emulator_address() -> tuple[str, int]:
    """Where the Firestore emulator should be.

    FIRESTORE_EMULATOR_HOST is set by firebase emulators:exec, and it is not
    always localhost: in CI it arrives as 127.0.0.1, so reading it rather
    than assuming is what makes the probe below agree with the client the
    code under test will actually build.
    """
    raw = os.environ.get("FIRESTORE_EMULATOR_HOST", "localhost:8080")
    host, _, port = raw.rpartition(":")
    return (host or "localhost", int(port or 8080))


def emulator_running() -> bool:
    host, port = emulator_address()
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


#: Module level guard for the Firestore backed tests. One definition, so
#: test_firestore_repo and the end to end walk cannot drift apart.
needs_emulator = pytest.mark.skipif(
    not emulator_running(),
    reason="Firestore emulator is not running (set REQUIRE_EMULATOR to make this fatal)",
)


def pytest_configure(config: pytest.Config) -> None:
    """Fail the whole run, early and loudly, when the emulator is required
    and absent. Collection has not happened yet, so this reports the real
    problem instead of a green run with silent skips."""
    if not os.environ.get("REQUIRE_EMULATOR"):
        return
    if emulator_running():
        return
    host, port = emulator_address()
    raise pytest.UsageError(
        f"REQUIRE_EMULATOR is set but no Firestore emulator answers on {host}:{port}. "
        "The Firestore backed tests, including the end to end walk, would skip "
        "silently and the run would still be green. Start it with "
        "'firebase emulators:exec --only firestore' or unset REQUIRE_EMULATOR."
    )


@pytest.fixture
def sample_request() -> GenerationRequest:
    return GenerationRequest(
        teacher_key="t_test",
        school_key="s_test",
        subject="math",
        goals="Deepen fraction sense through real-world cooking problems",
        topics=["fractions", "ratios"],
        grade_level="5",
        difficulty_level=3,
    )


class FakeChatModel:
    """Deterministic stand-in for core.llm.ChatModel; returns queued responses."""

    def __init__(self, responses: list[str]):
        self._responses = list(responses)

    async def complete(self, system: str, messages: list, *, json_mode: bool = False) -> str:
        return self._responses.pop(0)

    async def stream(self, system: str, messages: list):
        for token in self._responses.pop(0).split():
            yield token + " "
