"""Session cursors are exclusion evidence, never cached departure information."""

from dataclasses import dataclass
from datetime import datetime
import re

from pydantic import ValidationError

from departure_time import DepartureWindow
from models import Departure


_NUMBERS = {word: index for index, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
_COUNT = r"\d+|" + "|".join(_NUMBERS)
CONTINUATION_BUFFER = 20
CONTINUATION_CLARIFICATION = "Please retrieve a fresh departure board first so I can identify which additional trains to look for."


def requested_count(question):
    """An explicit passenger count, independent of the model's required limit field.

    Numbers attached to train/service counts or 'next/more' are counts; times,
    dates and platform numbers are not. Continuation versus absolute retrieval
    remains the responsibility of additional_count().
    """
    text = question.casefold()
    if re.search(r"\b(?:disruptions?|notices?|works|cancellations?|access|details)\b", text) and not re.search(r"\b(?:trains?|departures?|services?)\b", text):
        return None
    # A factual mention such as 'twenty trains cancelled' is not a requested board size.
    if (re.search(r"\b(?:cancelled|canceled|cancellations?|delayed|disruptions?)\b", text)
            and not re.search(r"\b(?:next|show|give|find|get|list|want|need|more|additional)\b", text)):
        return None
    tokens = re.findall(rf"\b({_COUNT})\s+(?:trains?|departures?|services?)\b", text)
    tokens += re.findall(rf"\b({_COUNT})\s+(?:more|additional)\b", text)
    tokens += re.findall(rf"\bnext\s+({_COUNT})\b", text)
    values = {int(token) if token.isdecimal() else _NUMBERS[token] for token in tokens}
    if not values and re.search(r"\bnext\s+(?:train|departure|service)\b", text):
        values.add(1)
    if not values:
        return None
    if len(values) != 1 or not 1 <= next(iter(values)) <= 10:
        raise ValueError("Please request one count between one and ten trains.")
    return values.pop()


def additional_count(question, *, fallback):
    """None is an absolute lookup; integers request additional services.

    'What about the next two?' and 'Just the next two' retain their existing
    absolute-count semantics. 'Give me the next three' is a bare continuation.
    """
    text = question.casefold().strip(" .!?")
    if re.search(r"\b(?:disruptions?|notices?|works|cancellations?|access|details)\b", text) and not re.search(r"\b(?:trains?|departures?|services?)\b", text):
        return None
    match = re.search(rf"\b({_COUNT})\s+(?:more|additional)\b", text)
    bare = re.fullmatch(rf"give me (?:the )?next ({_COUNT})(?: (?:trains|services|departures))?(?:,? please)?", text)
    later = re.search(r"\blater (?:trains|services|departures)\b|\bwhat comes after (?:those|these|them)\b|\b(?:show|give) me more\b", text)
    if not (match or bare or later):
        return None
    token = (match or bare)[1] if (match or bare) else None
    count = (int(token) if token.isdecimal() else _NUMBERS[token]) if token else fallback
    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError("Please request between one and ten additional trains.")
    return count


@dataclass(frozen=True)
class ServiceIdentity:
    stop_id: int
    route_id: int | None
    run_ref: str
    scheduled_utc: datetime

    @classmethod
    def from_record(cls, record):
        try:
            # Identity survives estimate/platform changes and malformed estimates.
            value = Departure.model_validate({key: record.get(key) for key in
                ("stop_id", "route_id", "run_ref", "scheduled_departure_utc")})
            if value.stop_id is None or not value.run_ref or not value.run_ref.strip() or value.scheduled_departure_utc is None:
                return None
            return cls(value.stop_id, value.route_id, value.run_ref, value.scheduled_departure_utc)
        except (ValidationError, AttributeError):
            return None

    def same_service(self, other):
        return (self.stop_id == other.stop_id and self.run_ref == other.run_ref
                and self.scheduled_utc == other.scheduled_utc
                and (self.route_id == other.route_id or self.route_id is None or other.route_id is None))


@dataclass(frozen=True)
class ContinuationCursor:
    origin_stop_id: int
    destination_stop_id: int | None
    departure_window: DepartureWindow | None
    boundary_utc: datetime
    shown: frozenset[ServiceIdentity]

    def __post_init__(self):
        if (type(self.origin_stop_id) is not int or self.origin_stop_id < 1
                or self.destination_stop_id is not None and (type(self.destination_stop_id) is not int or self.destination_stop_id < 1)
                or self.boundary_utc.utcoffset() is None or not self.shown
                or any(key.stop_id != self.origin_stop_id or key.scheduled_utc.utcoffset() is None for key in self.shown)):
            raise ValueError("Continuation requires validated source identities and aware times")

    def matches(self, origin, destination, window):
        return (self.origin_stop_id == origin and self.destination_stop_id == destination
                and self.departure_window == window)

    def includes(self, record):
        identity = ServiceIdentity.from_record(record)
        if identity is not None and any(old.same_service(identity) for old in self.shown):
            return False
        try:
            departure = Departure.model_validate(record)
        except ValidationError:
            return True  # Keep insufficient evidence in existing unknown diagnostics.
        time = departure.estimated_departure_utc or departure.scheduled_departure_utc
        # Inclusive ties: an unseen train at the boundary is still eligible.
        return time is None or time >= self.boundary_utc


def cursor_from_board(board, *, origin, destination, window, previous=None):
    keys, times = [], []
    for entry in board["departures"]:
        record = entry["departure"]
        key = ServiceIdentity.from_record(record)
        departure = Departure.model_validate(record)
        time = departure.estimated_departure_utc or departure.scheduled_departure_utc
        if key is None or key.stop_id != origin or time is None:
            return None  # Cannot safely promise exclusion of every displayed train.
        keys.append(key)
        times.append(time)
    if not keys:
        return previous  # An empty continuation cannot advance the cursor.
    seen = previous.shown if previous and previous.matches(origin, destination, window) else frozenset()
    return ContinuationCursor(origin, destination, window, max(times), seen | frozenset(keys))


def continuation_description(count, returned):
    if not returned:
        return (f"I couldn't confirm {count} additional trains after the previously shown services within this bounded search. "
                "This does not establish that no later trains operate.")
    return ("Additional services after the previously shown board; previously shown trains are excluded. "
            "Unshown services at the same departure time remain eligible. Source timetable coverage is limited.")
