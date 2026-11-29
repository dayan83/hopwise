"""Server-owned, opt-in destination request policy; never an LLM argument."""

from dataclasses import dataclass
import math
import os


@dataclass(frozen=True)
class DestinationRequestPolicy:
    mode: str = "fixed10"
    # Extra requests may start only within this elapsed-search window. The first
    # ten requests retain their existing behaviour, even if they take longer.
    time_allowance_seconds: float = 5.0

    def __post_init__(self):
        if self.mode not in ("fixed10", "conditional15"):
            raise ValueError("Destination pattern policy must be fixed10 or conditional15")
        seconds = self.time_allowance_seconds
        if (type(seconds) not in (int, float) or not math.isfinite(seconds)
                or not 0.1 <= seconds <= 10.0):
            raise ValueError("Destination extension allowance must be between 0.1 and 10 seconds")

    @classmethod
    def from_env(cls):
        # Loading .env remains the application's responsibility. Invalid values
        # fail before destination retrieval, without echoing configuration text.
        mode = os.environ.get("HOPWISE_DESTINATION_PATTERN_POLICY", "fixed10").strip()
        try:
            seconds = float(os.environ.get("HOPWISE_DESTINATION_EXTENSION_SECONDS", "5"))
        except (ValueError, OverflowError):
            raise ValueError("Invalid destination extension allowance") from None
        return cls(mode, seconds)

    @property
    def maximum_requests(self):
        return 15 if self.mode == "conditional15" else 10
