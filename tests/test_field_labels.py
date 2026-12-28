"""Tests for ui/field_labels.rating_text."""
from __future__ import annotations

import pytest

from resources.lib.ui.field_labels import rating_text


@pytest.mark.parametrize("value, text", [
    (7.400000095367432, "7.4"),   # Kodi's float32 round trip
    (7.28, "7.3"),
    (8, "8.0"),
    (10.0, "10.0"),
    ("6.5", "6.5"),
])
def test_rating_text_shows_one_decimal(value, text):
    assert rating_text(value) == text


@pytest.mark.parametrize("value", ["n/a", None, [7.4]])
def test_rating_text_passes_a_non_number_through(value):
    assert rating_text(value) == str(value)
