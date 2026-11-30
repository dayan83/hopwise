from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from usage_controls import QuestionRejected, SessionGuard, UsageLimits


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    for key in ("HOPWISE_MAX_QUESTION_CHARS", "HOPWISE_MAX_OUTPUT_TOKENS", "HOPWISE_DUPLICATE_WINDOW_SECONDS"):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("question", ["Next trains from Richmond?", "What about the next two?",
                                     "And from Flinders Street instead?", "Any Belgrave disruptions?"])
def test_normal_questions_are_preserved(question):
    assert UsageLimits.from_env().question(" " + question + " ") == question


@pytest.mark.parametrize("question", [None, {}, [], 12, True, "", "  \n "])
def test_malformed_or_empty_question_is_rejected_without_echo(question):
    with pytest.raises(QuestionRejected, match="Enter a question"):
        UsageLimits().question(question)


def test_length_boundary_is_explicit_and_not_truncated():
    limits = UsageLimits(max_question_chars=256)
    assert limits.question("x" * 256) == "x" * 256
    with pytest.raises(QuestionRejected) as caught:
        limits.question("private-question-" * 20)
    assert "256 characters" in str(caught.value)
    assert "private-question" not in str(caught.value)


@pytest.mark.parametrize("key,value", [
    ("HOPWISE_MAX_QUESTION_CHARS", "255"), ("HOPWISE_MAX_QUESTION_CHARS", "20001"),
    ("HOPWISE_MAX_QUESTION_CHARS", "private-secret"),
    ("HOPWISE_MAX_OUTPUT_TOKENS", "64"), ("HOPWISE_MAX_OUTPUT_TOKENS", "32769"),
    ("HOPWISE_MAX_OUTPUT_TOKENS", "8192.0"), ("HOPWISE_MAX_OUTPUT_TOKENS", ""),
    ("HOPWISE_DUPLICATE_WINDOW_SECONDS", "nan"), ("HOPWISE_DUPLICATE_WINDOW_SECONDS", "inf"),
    ("HOPWISE_DUPLICATE_WINDOW_SECONDS", "-1"), ("HOPWISE_DUPLICATE_WINDOW_SECONDS", "31"),
])
def test_invalid_limit_configuration_is_safe(monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="Invalid Hopwise usage-limit configuration") as caught:
        UsageLimits.from_env()
    assert "private-secret" not in str(caught.value)


def test_valid_defaults_and_configured_limits(monkeypatch):
    assert UsageLimits.from_env() == UsageLimits(2000, 8192, 3)
    monkeypatch.setenv("HOPWISE_MAX_QUESTION_CHARS", "500")
    monkeypatch.setenv("HOPWISE_MAX_OUTPUT_TOKENS", "16384")
    monkeypatch.setenv("HOPWISE_DUPLICATE_WINDOW_SECONDS", "1.5")
    assert UsageLimits.from_env() == UsageLimits(500, 16384, 1.5)


def test_duplicates_overlap_and_normal_followups_with_controlled_clock():
    guard, limits = SessionGuard(), UsageLimits()
    first, reason = guard.begin("Richmond?", limits, now=0)
    assert first and reason is None
    assert guard.begin("Next two?", limits, now=1) == (None, "request_in_progress")
    guard.finish(first, now=10)
    assert guard.begin("Richmond?", limits, now=10.005) == (None, "duplicate_submission")
    # A genuinely different follow-up never waits for the duplicate window.
    second, reason = guard.begin("Next two?", limits, now=10.01)
    assert second and reason is None
    guard.finish(second, now=11)
    assert guard.begin("Next two?", limits, now=13.99) == (None, "duplicate_submission")
    assert guard.begin("Next two?", limits, now=14)[0] is not None


def test_simultaneous_submissions_have_only_one_winner():
    guard, barrier = SessionGuard(), Barrier(4)

    def enter(index):
        barrier.wait(timeout=5)
        return guard.begin(f"Question {index}", UsageLimits(), now=1)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(enter, range(4)))
    assert sum(lease is not None for lease, _ in results) == 1
    assert [reason for _, reason in results].count("request_in_progress") == 3


def test_reset_invalidates_publication_but_never_unlocks_active_work():
    guard, limits, published = SessionGuard(), UsageLimits(), []
    old, _ = guard.begin("Question", limits, now=0)
    guard.reset(lambda active: published.append(("reset", active)))
    assert not guard.publish(old, lambda: published.append("stale answer"))
    assert guard.begin("New question", limits, now=100) == (None, "request_in_progress")
    guard.finish(old, now=101)
    new, _ = guard.begin("Question", limits, now=101)
    assert new and new.generation > old.generation
    guard.finish(old, now=102)  # A stale cleanup cannot unlock the new request.
    assert guard.begin("Another", limits, now=103) == (None, "request_in_progress")
    assert published == [("reset", True)]


def test_independent_sessions_and_reset_clear_duplicate_history():
    first, second, limits = SessionGuard(), SessionGuard(), UsageLimits()
    lease, _ = first.begin("Same question", limits, now=1)
    assert second.begin("Same question", limits, now=1)[0] is not None
    first.finish(lease, now=2)
    first.reset(lambda active: None)
    assert first.begin("Same question", limits, now=2)[0] is not None


def test_finally_releases_guard_even_for_streamlit_style_interrupt():
    class Interrupted(BaseException):
        pass
    guard, limits = SessionGuard(), UsageLimits()
    lease, _ = guard.begin("First", limits, now=1)
    with pytest.raises(Interrupted):
        try:
            raise Interrupted()
        finally:
            guard.finish(lease, now=2)
    assert guard.begin("Follow-up", limits, now=2)[0] is not None
