"""Pure slot validation shared by local operational observers. No service calls."""

from datetime import datetime


def current_slot(last_slot, *, start: datetime, end: datetime, interval_seconds=30):
    """Ignore valid retained history; reject unexpected activity in a new window.

    None means no current-window evidence, never a successful collection cycle.
    Callers must keep their first-capture deadline running while waiting.
    """
    if (start.utcoffset() is None or end.utcoffset() is None or start >= end
            or type(interval_seconds) is not int or interval_seconds != 30):
        raise ValueError("Use an aware finite window and the supported 30-second interval")
    if last_slot is None:
        return None
    if type(last_slot) is not int or last_slot < 0 or last_slot % interval_seconds:
        raise ValueError("Invalid logical collection slot")
    if last_slot < start.timestamp():
        return None
    if last_slot > end.timestamp() or (last_slot - int(start.timestamp())) % interval_seconds:
        raise ValueError("Collection activity is outside the approved slot window")
    return last_slot
