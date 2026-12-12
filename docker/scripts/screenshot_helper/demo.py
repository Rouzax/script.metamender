"""Demo items for the details window scenes and the demo libraries for the
setup scenes. Development only, never shipped.

Every title, name, id and date here is invented, so a screenshot shows the
window and nothing of a real library. The rows come from the add-on's own
details model, so the wording is exactly what a user sees.
"""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Callable

from resources.lib.data.libraries import TITLE_ORIGINAL, Library, LibraryConfig, new_library
from resources.lib.data.media_types import EPISODE, MOVIE, SET, MediaType
from resources.lib.data.sources import CONTENT_MOVIES, CONTENT_TVSHOWS, CONTENT_UNKNOWN
from resources.lib.engine.art import Poster
from resources.lib.engine.artpick import SlotInputs
from resources.lib.engine.protect import fingerprint
from resources.lib.service.artfetch import SITE_NONE, SITE_OK, Candidates, SiteAnswer
from resources.lib.ui.artpicker_model import PickerInputs, PickerView, build_picker
from resources.lib.ui.setup_model import SetupState, initial_state

# The scenes are dated, so a re-take gives the same "next check" dates.
TODAY = "2026-11-12"

EPISODE_PLOT = ("The night crossing to the islands is delayed when a passenger who "
                "boarded at the harbour cannot be found anywhere on the ferry. The "
                "crew has until dawn to work out who saw her last.")
DUTCH_PLOT = ("Agenten Mardik en Shannon worden opgeroepen voor een melding op "
                "Amsterdam Centraal, waar een verdachte tas is gevonden. Wat begint "
                "als routine, loopt snel uit de hand.")
MOVIE_PLOT = ("A retired lighthouse keeper takes in a runaway who claims to have "
              "seen a ship that sank forty years ago.")
# Art as the engine reads it: unwrapped URLs. Invented paths, nothing real.
EPISODE_THUMB = "https://image.tmdb.org/t/p/original/demoThumb.jpg"
MOVIE_POSTER = "https://assets.fanart.tv/fanart/movies/400001/movieposter/demo.jpg"
FRAME_GRAB = "image://video@smb%3a%2f%2fnas%2fmedia%2fTV%2fThe%20Night%20Ferry%2fs01e01.mkv/"


def _fs(reason: str, *, source: str | None = None, count: int = 1,
        next_retry: str | None = None, fetched: str = TODAY,
        written: str | None = None, fallback: int = 0) -> dict[str, Any]:
    return {
        "source": source, "fetch_count": count, "next_retry": next_retry,
        "fetched_at": fetched, "from_fallback": fallback, "written_value": written,
        "settings_fp": "demo", "last_reason": reason,
    }


def episode() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                       dict[str, Any], str]:
    """A new episode scraped by TVmaze without a plot, matched by its number."""
    item = {
        "title": "Departure", "showtitle": "The Night Ferry",
        "season": 1, "episode": 1, "firstaired": "2026-11-01",
        "plot": EPISODE_PLOT, "rating": 7.4, "votes": 312, "runtime": 2700,
        "director": [], "writer": ["Sam Okafor"],
        "uniqueid": {"tvmaze": "1000001"},
        "thumb": EPISODE_THUMB,
        "ratings": {"imdb": {"rating": 7.4, "votes": 312, "default": True}},
    }
    item_row = {
        "tmdb_id": "200001", "tvdb_id": "300001", "imdb_id": "tt0000001",
        "tmdb_season": 1, "number_matched": 1, "orig_title": "Departure",
        "orig_aired": "2026-11-01", "ids_checked": TODAY, "last_seen": TODAY,
        "match_note": json.dumps([
            {"site": "tmdb", "matched": "date"}, {"site": "tvdb", "matched": "date"},
        ]),
    }
    fs_map = {
        "plot": _fs("updated", source="tmdb", next_retry="2026-11-19",
                    written=fingerprint(EPISODE_PLOT)),
        "rating": _fs("updated", source="imdb", next_retry="2026-11-19",
                      written=json.dumps({"imdb": "demo"})),
        "votes": _fs("updated", source="imdb", next_retry="2026-11-19",
                     written=json.dumps({"imdb": "demo"})),
        "runtime": _fs("updated", source="tmdb", next_retry="2026-11-19",
                       written=fingerprint(2700)),
        "title": _fs("unchanged", source="tmdb", next_retry="2026-11-19"),
        "firstaired": _fs("unchanged", source="tmdb", count=3),
        "writer": _fs("unchanged", source="tmdb", next_retry="2026-11-19"),
        "director": _fs("nothing", next_retry="2026-11-15"),
        "thumb": _fs("updated", source="tmdb", next_retry="2026-11-19",
                     written=fingerprint(EPISODE_THUMB)),
    }
    # The scraper had no plot: MetaMender filled the gap. Its thumb was a
    # frame grab from the video.
    keep = {
        "thumb": {"original": FRAME_GRAB, "has_original": True,
                  "locked": False, "written_fp": fingerprint(EPISODE_THUMB)},
        "plot": {"original": "", "has_original": True,
                 "locked": False, "written_fp": fingerprint(EPISODE_PLOT)},
    }
    return EPISODE, item, item_row, fs_map, keep, "English"


def episode_dutch() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                             dict[str, Any], str]:
    """The same story in a Dutch folder: the scraper's English plot replaced
    by TMDB's Dutch one."""
    media_type, item, item_row, fs_map, _, _ = episode()
    item.update({"title": "Amsterdam Centraal", "showtitle": "Het gouden uur",
                 "plot": DUTCH_PLOT, "writer": ["Noor de Vries"]})
    item_row["orig_title"] = "Amsterdam Centraal"
    fs_map["plot"] = _fs("updated", source="tmdb", next_retry="2026-11-19",
                         written=fingerprint(DUTCH_PLOT))
    keep = {
        "plot": {"original": "Officers Mardik and Shannon are called to Amsterdam "
                             "Central Station.", "has_original": True,
                 "locked": False, "written_fp": fingerprint(DUTCH_PLOT)},
    }
    return media_type, item, item_row, fs_map, keep, "Dutch"


def episode_not_matched() -> tuple[MediaType, dict[str, Any], dict[str, Any],
                                   dict[str, Any], dict[str, Any], str]:
    """An episode whose numbering differs between Kodi and TMDB: nothing used."""
    media_type, item, item_row, _, _, language = episode()
    item.update({"title": "Harbour Lights", "showtitle": "The Branch Office",
                 "season": 3, "episode": 12, "firstaired": "2007-01-04",
                 "plot": "", "runtime": 1320})
    item_row.update({
        "tmdb_id": None, "tvdb_id": None, "imdb_id": None, "number_matched": 0,
        "orig_title": "Harbour Lights", "orig_aired": "2007-01-04",
        "match_note": json.dumps([
            {"site": "tmdb", "site_title": "Low Tide", "site_aired": "2007-01-11",
             "kodi_title": "Harbour Lights", "kodi_aired": "2007-01-04"},
        ]),
    })
    fs_map = {"plot": _fs("unchecked", next_retry="2026-11-13", count=0)}
    return media_type, item, item_row, fs_map, {}, language


def movie() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                     dict[str, Any], str]:
    """An English film whose age rating MetaMender set for the Netherlands."""
    item = {
        "title": "The Lighthouse Keeper", "premiered": "2024-03-08",
        "plot": MOVIE_PLOT, "mpaa": "NL:12", "runtime": 6240,
        "tagline": "", "genre": ["Drama"], "studio": ["Harbour Light Films"],
        "uniqueid": {"tmdb": "400001", "imdb": "tt0000002"},
        "ratings": {"imdb": {"rating": 7.1, "votes": 48210, "default": True}},
        "rating": 7.1, "votes": 48210, "poster": MOVIE_POSTER,
    }
    item_row = {"tmdb_id": "400001", "imdb_id": "tt0000002", "ids_checked": TODAY,
                "last_seen": TODAY, "match_note": ""}
    fs_map = {
        "mpaa": _fs("updated", source="tmdb", next_retry="2026-12-12",
                    written=fingerprint("NL:12")),
        "rating": _fs("updated", source="imdb", next_retry="2026-11-26",
                      written=json.dumps({"imdb": "demo"})),
        "votes": _fs("updated", source="imdb", next_retry="2026-11-26",
                     written=json.dumps({"imdb": "demo"})),
        "plot": _fs("nfo"),
        "genre": _fs("unchanged", source="tmdb", count=4),
        "tagline": _fs("nothing", next_retry="2026-11-26"),
        "poster": _fs("updated", source="fanart", next_retry="2026-11-26",
                      written=fingerprint(MOVIE_POSTER)),
    }
    keep = {"mpaa": {"original": "Rated PG-13", "has_original": True,
                     "locked": False, "written_fp": fingerprint("NL:12")}}
    return MOVIE, item, item_row, fs_map, keep, ""


def episode_locked() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                              dict[str, Any], str]:
    """The episode with its title kept as it is (Keep this value)."""
    media_type, item, item_row, fs_map, keep, language = episode()
    fs_map["title"] = _fs("locked", source="tmdb", next_retry="2026-11-19")
    keep["title"] = {"original": None, "has_original": False, "locked": True,
                     "written_fp": None}
    return media_type, item, item_row, fs_map, keep, language


SET_TITLE = "De Vuurtorenwachter Collectie"
SET_PLOT = ("Alle films over de oude vuurtorenwachter en de schepen die hij langs de "
            "kust ziet varen.")
SET_POSTER = "https://image.tmdb.org/t/p/original/demoSetPoster.jpg"


def movie_set() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                         dict[str, Any], str]:
    """A movie set in a Dutch library: MetaMender gave it TMDB's Dutch name
    and plot, and moved a film in from the duplicate set the scraper made
    under the old English name."""
    item = {
        "setid": 3, "title": SET_TITLE, "plot": SET_PLOT, "poster": SET_POSTER,
        "premiered": "2024-03-08", "collection_id": "500001",
        "set_moves": [{"title": "The Lighthouse Keeper Returns",
                       "from_name": "The Lighthouse Keeper Collection",
                       "moved_on": "2026-11-10"}],
    }
    item_row = {"tmdb_id": "500001", "last_seen": TODAY, "match_note": ""}
    fs_map = {
        "title": _fs("updated", source="tmdb", next_retry="2026-11-26",
                     written=fingerprint(SET_TITLE)),
        "plot": _fs("updated", source="tmdb", next_retry="2026-11-26",
                    written=fingerprint(SET_PLOT)),
        "poster": _fs("unchanged", source="tmdb", next_retry="2026-11-26"),
    }
    # The scraper named the set in English; that name can be put back.
    keep = {
        "title": {"original": "The Lighthouse Keeper Collection", "has_original": True,
                  "locked": False, "written_fp": fingerprint(SET_TITLE)},
        "plot": {"original": "", "has_original": True, "locked": False,
                 "written_fp": fingerprint(SET_PLOT)},
    }
    return SET, item, item_row, fs_map, keep, "Dutch"


# The Toy Story Collection's real fanart.tv images (TMDB collection 10194):
# the scenes that show art name a real set so the images are real. Kodi
# fetches them when the shot is taken. Likes as fanart.tv gave them; the
# Czech and Chinese posters are left out, as no scene's languages reach them.
TOY_STORY = "Toy Story Collection"
_FANART = "https://assets.fanart.tv/fanart/toy-story-collection-{}.jpg"
TOY_STORY_FANART = {
    "poster": [
        Poster(_FANART.format("55218be2dec13"), "fanart", "en", (13,)),
        Poster(_FANART.format("553d431fe4a9b"), "fanart", "en", (5,)),
        Poster(_FANART.format("58fe228358795"), "fanart", "es", (4,)),
        Poster(_FANART.format("59b2b84c46068"), "fanart", "en", (3,)),
        Poster(_FANART.format("5d964d07552eb"), "fanart", "pt", (3,)),
    ],
    "fanart": [
        Poster(_FANART.format("553d4337db343"), "fanart", None, (4,)),
        Poster(_FANART.format("5d964a72c78c6"), "fanart", None, (3,)),
    ],
}
# The poster Kodi holds (the scraper's) and the fanart the user chose.
TOY_STORY_POSTER = TOY_STORY_FANART["poster"][0].url
TOY_STORY_CHOSEN_FANART = TOY_STORY_FANART["fanart"][1].url
TOY_STORY_SCRAPER_FANART = "https://image.tmdb.org/t/p/original/demoToyStoryBackdrop.jpg"
TOY_STORY_PLOT = "The films about a cowboy doll, a space ranger and the toys they share a room with."


def movie_set_chosen() -> tuple[MediaType, dict[str, Any], dict[str, Any], dict[str, Any],
                                dict[str, Any], str]:
    """A movie set in a Spanish library after Choose image on its fanart:
    the image the user picked is written and locked, and the scraper's
    fanart is kept to restore. Its name and plot are the scraper's."""
    item = {
        "setid": 4, "title": TOY_STORY, "plot": TOY_STORY_PLOT,
        "poster": TOY_STORY_POSTER, "fanart": TOY_STORY_CHOSEN_FANART,
        "premiered": "1995-11-22", "collection_id": "10194", "set_moves": [],
    }
    item_row = {"tmdb_id": "10194", "last_seen": TODAY, "match_note": ""}
    fs_map = {
        "title": _fs("unchanged", source="tmdb", next_retry="2026-11-26"),
        "plot": _fs("unchanged", source="tmdb", next_retry="2026-11-26"),
        "poster": _fs("unchanged", source="fanart", next_retry="2026-11-26"),
        "fanart": _fs("locked", source="fanart:user", next_retry="2026-11-26",
                      written=fingerprint(TOY_STORY_CHOSEN_FANART)),
    }
    keep = {"fanart": {"original": TOY_STORY_SCRAPER_FANART, "has_original": True,
                       "locked": True, "written_fp": fingerprint(TOY_STORY_CHOSEN_FANART)}}
    return SET, item, item_row, fs_map, keep, "Spanish"


PRESETS = {"episode": episode, "episode-locked": episode_locked, "episode-dutch": episode_dutch,
           "episode-not-matched": episode_not_matched, "movie": movie, "movie_set": movie_set,
           "movie_set-chosen": movie_set_chosen}

def picker_view(scene: dict[str, Any], lang: Callable[[int], str],
                language_name: Callable[[str], str]) -> PickerView:
    """The picker the add-on builds for the Toy Story Collection in a
    Spanish library with Portuguese as its fallback, from fanart.tv's real
    images (TMDB is left out: its images are not part of the demo). The
    poster's slot is the scan's to change, so it has a pick; a "wide" scene
    shows the fanart, locked by the user's choice (movie_set_chosen)."""
    wide = bool(scene.get("wide"))
    field = "fanart" if wide else "poster"
    current = TOY_STORY_CHOSEN_FANART if wide else TOY_STORY_POSTER
    slot = SlotInputs(field=field, art_source="fanart", folder_lang="es-ES",
                      fallback_lang="pt-PT", current=current, english=False)
    view = build_picker(PickerInputs(
        field=field, title=TOY_STORY, slot=slot,
        candidates=Candidates(SiteAnswer(SITE_NONE, None),
                              SiteAnswer(SITE_OK, TOY_STORY_FANART), False),
        kodi_value=current, locked=wide, verdict=None, nfo_unknown=False,
        media_type="set",
    ), lang, language_name)
    assert isinstance(view, PickerView), view
    return view

# Shaped like a TMDB key, but not one.
DEMO_KEY = "demo0key0for0screenshots0only00"
DEMO_UI_LANGUAGE = "en-US"


def demo_libraries() -> list[Library]:
    """One library in each state the library list shows."""
    return [
        # cert_country 1 is NL: an English library can still follow Dutch
        # age ratings, which is what the list line shows.
        replace(new_library("smb://nas/media/Movies/", "Movies", "en-US"), included=True,
                toggles=frozenset({"ratings", "plots", "taglines", "certifications"}),
                cert_country=1),
        replace(new_library("smb://nas/media/Kids/Movies/", "Kids Movies", "nl-NL"),
                included=True, toggles=frozenset({"plots", "main_titles"}),
                title_mode=TITLE_ORIGINAL),
        replace(new_library("smb://nas/media/TV Shows/", "TV Shows", "en-US"), included=True),
        new_library("smb://nas/media/Sport/", "Sport Videos", "en-US"),
    ]


# What each demo library holds; the test Kodi's library has nothing under
# these paths, so asking it would leave every page without a kind.
_DEMO_CONTENT = {"Movies": CONTENT_MOVIES, "Kids Movies": CONTENT_MOVIES,
                 "TV Shows": CONTENT_TVSHOWS}


def demo_content(path: str) -> str:
    """The content type of the demo library at ``path``; unknown for the
    one Kodi has scanned nothing into."""
    label = next((lib.label for lib in demo_libraries() if lib.path == path), "")
    return _DEMO_CONTENT.get(label, CONTENT_UNKNOWN)


def setup_state(scene: dict[str, Any]) -> SetupState:
    """The setup state a setup scene opens with: the demo libraries, as
    Kodi lists them and as sources.json holds them, and the page of the
    scene's "library" (a label) when it names one. The scene's "toggles"
    replace that library's, so one scene can show a group without changing
    the library every other scene shows."""
    libraries = demo_libraries()
    label = scene.get("library")
    toggles = scene.get("toggles")
    if label and toggles is not None:
        libraries = [replace(lib, toggles=frozenset(toggles)) if lib.label == label else lib
                     for lib in libraries]
    found = [{"path": lib.path, "label": lib.label} for lib in libraries]
    state = initial_state({"tmdb_api_key": DEMO_KEY}, LibraryConfig(libraries), found,
                          DEMO_UI_LANGUAGE)
    if label:
        state.open_library = next(lib.path for lib in libraries if lib.label == label)
    return state
