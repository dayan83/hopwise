"""Independent Melbourne time oracles; no providers or production delay maths."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from departure_time import DepartureWindow, TimeClarification, resolve_departure_window


NOW = datetime(2026, 11, 29, 7, 5, tzinfo=timezone.utc)  # 18:05 AEDT


@pytest.mark.parametrize("question,start,end,strict", [
    ("Trains after 8pm today", "2026-11-29T09:00:00+00:00", "2026-11-29T13:00:00+00:00", True),
    ("Next train from Richmond after 7pm", "2026-11-29T08:00:00+00:00", "2026-11-29T13:00:00+00:00", True),
    ("AFTER 8:15 PM TODAY", "2026-11-29T09:15:00+00:00", "2026-11-29T13:00:00+00:00", True),
    ("Trains at 20:00", "2026-11-29T09:00:00+00:00", "2026-11-29T13:00:00+00:00", False),
    ("Trains after 20", "2026-11-29T09:00:00+00:00", "2026-11-29T13:00:00+00:00", True),
    ("Trains tomorrow morning at 9", "2026-11-29T22:00:00+00:00", "2026-11-30T01:00:00+00:00", False),
    ("Tomorrow at 09:00", "2026-11-29T22:00:00+00:00", "2026-11-30T13:00:00+00:00", False),
    ("Tomorrow at 12 am", "2026-11-29T13:00:00+00:00", "2026-11-30T13:00:00+00:00", False),
    ("Tomorrow at 12 pm", "2026-11-30T01:00:00+00:00", "2026-11-30T13:00:00+00:00", False),
])
def test_explicit_times_have_independent_utc_and_day_window_oracles(question, start, end, strict):
    result = resolve_departure_window(question, clock=lambda: NOW)
    assert result.start_utc.isoformat() == start and result.end_utc.isoformat() == end
    assert result.strictly_after is strict
    assert "Melbourne time" in result.description


@pytest.mark.parametrize("question", [
    "After 8", "Tomorrow at 9", "Tomorrow morning", "After 25pm", "After 20:99", "After 20:000",
    "Before 8pm today", "Between 8pm and 9pm", "Around 8pm", "By 8pm", "In 2 hours",
    "After 8pm next week", "After 8pm on 30 November", "After 8pm in December", "After 8pm UTC",
    "After 8pm today and tomorrow", "After 8pm tonight", "Yesterday at 8pm",
    "After 5pm today", "At 6am", "Tomorrow morning at 9pm", "At 8pm and 9pm",
    "Trains 8-9pm", "After two hours", "In an hour", "Arrive at Box Hill after 8pm",
])
def test_unsupported_ambiguous_and_past_requests_never_default_to_now(question):
    with pytest.raises(TimeClarification, match="future Melbourne departure time"):
        resolve_departure_window(question, clock=lambda: NOW)


@pytest.mark.parametrize("now,question,start,end", [
    ("2026-12-31T12:45:00Z", "at 12:15am tomorrow", "2026-12-31T13:15:00+00:00", "2027-01-01T13:00:00+00:00"),
    ("2026-10-03T02:00:00Z", "tomorrow at 1am", "2026-10-03T15:00:00+00:00", "2026-10-04T13:00:00+00:00"),
    ("2026-04-04T02:00:00Z", "tomorrow at 1am", "2026-04-04T14:00:00+00:00", "2026-04-05T14:00:00+00:00"),
])
def test_midnight_year_and_dst_day_lengths(now, question, start, end):
    result = resolve_departure_window(question, clock=lambda: datetime.fromisoformat(now))
    assert result.start_utc.isoformat() == start and result.end_utc.isoformat() == end


@pytest.mark.parametrize("now", ["2026-10-03T02:00:00Z", "2026-04-04T02:00:00Z"])
def test_nonexistent_or_repeated_melbourne_wall_times_require_clarification(now):
    with pytest.raises(TimeClarification):
        resolve_departure_window("tomorrow at 2:30am", clock=lambda: datetime.fromisoformat(now))


def test_retention_replacement_now_reset_and_immutable_validation():
    first = resolve_departure_window("after 8pm", clock=lambda: NOW)
    assert resolve_departure_window("Show me two more", clock=lambda: NOW, previous=first) is first
    assert resolve_departure_window("From Flinders Street instead?", clock=lambda: NOW, previous=first) is first
    replacement = resolve_departure_window("After 9pm instead", clock=lambda: NOW, previous=first)
    assert replacement.start_utc.isoformat() == "2026-11-29T10:00:00+00:00"
    assert resolve_departure_window("Next trains now", clock=lambda: NOW, previous=first) is None
    assert resolve_departure_window("Planned works tomorrow on the Belgrave line?", clock=lambda: NOW, previous=first) is first
    with pytest.raises(ValidationError):
        first.strictly_after = False
    with pytest.raises(ValidationError):
        DepartureWindow(start_utc=NOW.replace(tzinfo=None), end_utc=NOW, strictly_after=True)
    with pytest.raises(TimeClarification):
        resolve_departure_window("Two more", clock=lambda: NOW, previous={"start_utc": "invented"})


def test_strict_after_inclusive_from_and_end_exclusion():
    after = resolve_departure_window("after 8pm", clock=lambda: NOW)
    inclusive = resolve_departure_window("at 8pm", clock=lambda: NOW)
    assert not after.contains(after.start_utc, now=NOW) and inclusive.contains(inclusive.start_utc, now=NOW)
    assert not after.contains(after.end_utc, now=NOW)
    assert not after.contains(None, now=NOW)
    assert after.request_time(after.start_utc) == after.start_utc
    with pytest.raises(TimeClarification):
        after.request_time(after.end_utc)


def test_unfiltered_questions_do_not_read_a_clock_or_create_time_context():
    def unused():
        pytest.fail("Unfiltered requests should keep their existing clock behavior")
    assert resolve_departure_window("Next three trains from Richmond?", clock=unused) is None
