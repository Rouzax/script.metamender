"""The string id of each field's name, and the way a rating is written, as
Details and the Choose image picker show them.

Kept apart from ui/details_model, which imports service/details: the picker
is reached from service/details, so taking the names from details_model
would import it in a cycle.

Logging: none.
"""
from __future__ import annotations

from typing import Any

FIELD_LABELS = {
    "plot": 32511, "title": 32512, "rating": 32513, "runtime": 32514,
    "director": 32515, "writer": 32516, "genre": 32517, "studio": 32518,
    "country": 32519, "tagline": 32520, "trailer": 32521, "firstaired": 32522,
    "mpaa": 32523, "poster": 32719, "thumb": 32720, "fanart": 32744,
    "clearlogo": 32755, "keyart": 32756, "landscape": 32757, "banner": 32758,
    "discart": 32759, "clearart": 32760, "characterart": 32761,
}


def rating_text(value: Any) -> str:
    """A rating with one decimal, as IMDb and Kodi show it. Kodi stores a
    rating as a 32-bit float, so 7.4 comes back as 7.400000095367432."""
    try:
        return "{:.1f}".format(float(value))
    except (TypeError, ValueError):
        return str(value)
