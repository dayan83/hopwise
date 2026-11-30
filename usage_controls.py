"""Small local demo limits and a session-owned submission guard, not quotas."""

from dataclasses import dataclass, field
from hashlib import sha256
import math
import os
from threading import RLock
from time import monotonic
from uuid import uuid4


class QuestionRejected(ValueError):
    """A safe passenger-facing validation message; never includes input text."""


SUBMISSION_MESSAGES = {
    "request_in_progress": "A request is still finishing. Please wait before asking another question.",
    "duplicate_submission": "That question was just submitted. Please wait a moment before trying it again.",
}


@dataclass(frozen=True)
class UsageLimits:
    max_question_chars: int = 2000
    max_output_tokens: int = 8192
    duplicate_window_seconds: float = 3.0

    def __post_init__(self):
        for name, minimum, maximum in (("max_question_chars", 256, 20000),
                                       ("max_output_tokens", 2048, 32768)):
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"Invalid {name} configuration")
        value = self.duplicate_window_seconds
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 30:
            raise ValueError("Invalid duplicate_window_seconds configuration")

    @classmethod
    def from_env(cls):
        try:
            return cls(int(os.environ.get("HOPWISE_MAX_QUESTION_CHARS", "2000")),
                       int(os.environ.get("HOPWISE_MAX_OUTPUT_TOKENS", "8192")),
                       float(os.environ.get("HOPWISE_DUPLICATE_WINDOW_SECONDS", "3")))
        except (ValueError, OverflowError):
            raise ValueError("Invalid Hopwise usage-limit configuration") from None

    def question(self, value):
        if not isinstance(value, str) or not value.strip():
            raise QuestionRejected("Enter a question to ask Hopwise.")
        if len(value) > self.max_question_chars:
            raise QuestionRejected(f"Please keep your question to {self.max_question_chars:,} characters or fewer.")
        return value.strip()


@dataclass(frozen=True)
class Submission:
    request_id: str
    generation: int
    fingerprint: str


@dataclass
class SessionGuard:
    """Owned by one Streamlit session; never a global security boundary.

    Reset invalidates publication but leaves active work locked until its own
    finally block finishes. No timeout unlocks a potentially still-running call.
    """

    _lock: RLock = field(default_factory=RLock, repr=False)
    _active: Submission | None = field(default=None, repr=False)
    _generation: int = 0
    _last_fingerprint: str | None = field(default=None, repr=False)
    _finished_at: float | None = None

    def begin(self, question: str, limits: UsageLimits, *, now=None):
        now = monotonic() if now is None else now
        fingerprint = sha256(question.encode("utf-8")).hexdigest()
        with self._lock:
            if self._active is not None:
                return None, "request_in_progress"
            if (fingerprint == self._last_fingerprint and self._finished_at is not None
                    and now - self._finished_at < limits.duplicate_window_seconds):
                return None, "duplicate_submission"
            self._active = Submission(uuid4().hex, self._generation, fingerprint)
            return self._active, None

    def publish(self, submission, action):
        """Serialize a small state publication with reset, never an API call."""
        with self._lock:
            if self._active != submission or submission.generation != self._generation:
                return False
            action()
            return True

    def reset(self, action):
        """action receives whether an old request still owns its conversation."""
        with self._lock:
            self._generation += 1
            self._last_fingerprint = self._finished_at = None
            action(self._active is not None)

    def finish(self, submission, *, now=None):
        with self._lock:
            if self._active == submission:
                if submission.generation == self._generation:
                    self._last_fingerprint = submission.fingerprint
                    self._finished_at = monotonic() if now is None else now
                self._active = None
