"""Compact UI wording from existing numeric delay results, never time arithmetic."""

from dataclasses import dataclass
import math

from departure_presentation import rounded_delay_minutes


AMBER_LATE_SECONDS = 3 * 60
RED_LATE_SECONDS = 6 * 60
DELAY_BAND_HELP = (
    "Approximate estimate/schedule comparison. Hopwise UI bands: "
    f"amber from {AMBER_LATE_SECONDS / 60:g} minutes late; red from {RED_LATE_SECONDS / 60:g}. "
    "Not official PTV classifications."
)


@dataclass(frozen=True)
class DelayIndicator:
    label: str
    color: str
    icon: str


def delay_indicator(seconds: float | None, status: str) -> DelayIndicator | None:
    """Colours use unrounded seconds; labels reuse nearest-minute, half-up rounding.

    These are Hopwise UI bands, not PTV classifications. Early/unknown timing
    never receives a green or lateness warning. No estimate is created here.
    """
    if (type(seconds) not in (int, float) or not math.isfinite(seconds)
            or status != ("late" if seconds > 0 else "early" if seconds < 0 else "matches_schedule")):
        return None
    if seconds == 0:
        # Both timestamps remain visible; a repeated neutral badge adds no fact.
        return None
    if 0 < seconds < 60:
        return None
    if -60 < seconds < 0:
        return DelayIndicator("Slightly early", "gray", ":material/warning:")
    color = ("red" if seconds >= RED_LATE_SECONDS else
             "orange" if seconds >= AMBER_LATE_SECONDS else "gray")
    return DelayIndicator(f"~{rounded_delay_minutes(seconds)} min {'early' if seconds < 0 else 'late'}",
                          color, ":material/warning:" if seconds < 0 or color != "gray" else ":material/schedule:")
