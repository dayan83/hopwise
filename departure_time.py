"""Small, explicit Melbourne departure windows; no LLM date arithmetic."""

from datetime import datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator


MELBOURNE = ZoneInfo("Australia/Melbourne")
TIME_CLARIFICATION = ("Please specify a future Melbourne departure time, for example "
                      "'after 8 pm today' or 'at 9 am tomorrow'. "
                      "I support start times for today or tomorrow, not ranges or arrival times.")


class TimeClarification(ValueError):
    """A passenger-safe clarification, never a fallback to departures now."""


class DepartureWindow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    start_utc: AwareDatetime
    end_utc: AwareDatetime
    strictly_after: bool = Field(strict=True)

    @field_validator("start_utc", "end_utc")
    @classmethod
    def utc(cls, value):
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_utc <= self.start_utc:
            raise ValueError("Departure window must have an end after its start")
        return self

    @property
    def description(self):
        local = self.start_utc.astimezone(MELBOURNE)
        clock = f"{local.hour % 12 or 12}:{local.minute:02} {'am' if local.hour < 12 else 'pm'}"
        morning = ", before noon" if self.end_utc.astimezone(MELBOURNE).hour == 12 else ""
        return f"Departures {'after' if self.strictly_after else 'from'} {clock} on {local:%a %d %b %Y}{morning} (Melbourne time)."

    def request_time(self, now):
        if now.utcoffset() is None:
            raise ValueError("Departure searches require an aware clock")
        if now >= self.end_utc:
            raise TimeClarification(TIME_CLARIFICATION)
        return max(now.astimezone(timezone.utc), self.start_utc)

    def contains(self, value, *, now):
        if value is None:
            return False
        return (value >= now and value < self.end_utc
                and (value > self.start_utc if self.strictly_after else value >= self.start_utc))


# A colon means explicit 24-hour notation; a bare 1..12 needs AM/PM or morning.
_CLOCK = re.compile(r"(?<![\w:])(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?(?![\w:])", re.I)
_DATE_CUE = re.compile(r"\b(today|tomorrow|tonight|morning|afternoon|evening|midnight|noon|yesterday|weekend|next week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)


def resolve_departure_window(question, *, clock, previous=None):
    """Resolve supported explicit start times, or retain the caller's window.

    Unfiltered questions do not read a clock or change old request semantics.
    Continuation uses a separate cursor; this function preserves the original window.
    """
    text = question.casefold()
    if previous is not None and not isinstance(previous, DepartureWindow):
        raise TimeClarification(TIME_CLARIFICATION)
    if re.search(r"\bline\b", text) and re.search(r"\b(?:disruptions?|works|cancellations?|happening)\b", text) and not re.search(r"\b(?:departures?|from)\b", text):
        return previous  # Standalone line notices do not change departure preferences.
    clocks = [match for match in _CLOCK.finditer(text)
              if match[2] is not None or match[3] is not None
              or re.search(r"\b(?:after|at|before|by|until|around|between|since)\s*$", text[:match.start()])]
    cue = _DATE_CUE.search(text)
    unsupported = re.search(
        r"\b(?:before|until|between|since|around|approximately)\s+\d|"
        r"\b(?:in|after)\s+(?:\d+|one|two|three|an?|half)\s+(?:hours?|minutes?)\b|"
        r"\babout\s+\d+(?::\d+)?\s*[ap]m|"
        r"\b\d{1,2}(?::\d{2})?\s*(?:[ap]m)?\s*(?:-|–|to)\s*\d{1,2}", text)
    time_cue = re.search(r"\b(?:after|at|before|by|until|around|between|since)\s+\d", text)
    if not clocks and not cue and not unsupported and not time_cue:
        return None if re.search(r"\bnow\b", text) else previous
    if re.search(r"\bnow\b", text) and not clocks and not unsupported:
        return None
    if (clocks or cue or unsupported or time_cue) and re.search(r"\b(?:arriv\w*|reach)\b", text):
        raise TimeClarification(TIME_CLARIFICATION)
    if unsupported or len(clocks) != 1 or re.search(r"\b(?:before|by|until|between|around|since)\s*$", text[:clocks[0].start()]):
        raise TimeClarification(TIME_CLARIFICATION)
    if re.search(r"\b(?:tonight|afternoon|evening|midnight|noon|yesterday|weekend|week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday|january|february|march|april|june|july|august|september|october|november|december|utc|gmt|aest|aedt)\b|\d{4}-\d{2}-\d{2}|\b(?:on|this|next)\s+\d|\b(?:in|on)\s+may\b|\b\d+\s+may\b", text):
        raise TimeClarification(TIME_CLARIFICATION)
    days = set(re.findall(r"\b(today|tomorrow)\b", text))
    if len(days) > 1:
        raise TimeClarification(TIME_CLARIFICATION)
    match, now = clocks[0], clock()
    if now.utcoffset() is None:
        raise ValueError("Departure searches require an aware clock")
    hour, minute = int(match[1]), int(match[2] or 0)
    period = (match[3] or "").replace(".", "")
    morning = bool(re.search(r"\bmorning\b", text))
    if minute > 59 or hour > 23:
        raise TimeClarification(TIME_CLARIFICATION)
    if period:
        if not 1 <= hour <= 12 or morning and period != "am":
            raise TimeClarification(TIME_CLARIFICATION)
        hour = hour % 12 + (12 if period == "pm" else 0)
    elif match[2] is None and 1 <= hour <= 12:
        if not morning:
            raise TimeClarification(TIME_CLARIFICATION)
        hour %= 12
    if morning and hour >= 12:
        raise TimeClarification(TIME_CLARIFICATION)
    day = now.astimezone(MELBOURNE).date() + timedelta(days=1 if "tomorrow" in days else 0)
    naive = datetime.combine(day, time(hour, minute))
    # Round-trip both folds: nonexistent and repeated wall times need clarification.
    instants = {candidate.astimezone(timezone.utc) for fold in (0, 1)
                if (candidate := naive.replace(tzinfo=MELBOURNE, fold=fold)).astimezone(timezone.utc).astimezone(MELBOURNE).replace(tzinfo=None) == naive}
    if len(instants) != 1:
        raise TimeClarification(TIME_CLARIFICATION)
    start = instants.pop()
    if start < now:
        raise TimeClarification(TIME_CLARIFICATION)
    end = datetime.combine(day if morning else day + timedelta(days=1), time(12 if morning else 0), MELBOURNE)
    return DepartureWindow(start_utc=start, end_utc=end, strictly_after=bool(
        re.search(r"\bafter\s*$", text[:match.start()])))
