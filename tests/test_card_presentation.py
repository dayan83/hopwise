"""UI display decisions only; the source delay and timestamps are never changed."""

import pytest

from card_presentation import AMBER_LATE_SECONDS, RED_LATE_SECONDS, delay_indicator


@pytest.mark.parametrize("seconds,status,label,color", [
    (0, "matches_schedule", None, None),
    (25, "late", None, None), (45, "late", None, None), (59, "late", None, None),
    (60, "late", "~1 min late", "gray"), (61, "late", "~1 min late", "gray"),
    (119, "late", "~2 min late", "gray"), (129, "late", "~2 min late", "gray"),
    (179.999, "late", "~3 min late", "gray"), (180, "late", "~3 min late", "orange"),
    (245, "late", "~4 min late", "orange"), (300, "late", "~5 min late", "orange"),
    (359.999, "late", "~6 min late", "orange"), (360, "late", "~6 min late", "red"),
    (720, "late", "~12 min late", "red"),
    (-30, "early", "Slightly early", "gray"), (-90, "early", "~2 min early", "gray"),
    (-720, "early", "~12 min early", "gray"),
    (None, "unknown", None, None), (float("nan"), "late", None, None),
    (float("inf"), "late", None, None), (True, "late", None, None),
    (60, "early", None, None), (0, "late", None, None),
])
def test_compact_labels_thresholds_and_unknowns(seconds, status, label, color):
    result = delay_indicator(seconds, status)
    if label is None:
        assert result is None
    else:
        assert result.label == label and result.color == color
        assert result.icon.startswith(":material/")
        assert "(estimated)" not in result.label and "on time" not in result.label.lower()
        assert result.color != "green"


def test_bands_are_named_constants_in_unrounded_seconds():
    assert AMBER_LATE_SECONDS == 180 and RED_LATE_SECONDS == 360
