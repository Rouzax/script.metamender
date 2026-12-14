"""Scan tests for the movie set pass: member collections, duplicate-set
merges, and the set's name, plot and art (engine/sets.py prepare_sets and
run_scan on SET). Kodi and the providers are faked."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.constants import UPDATE_NOW_IDLE_SECONDS
from resources.lib.data import kodi, setfolder
from resources.lib.data.libraries import ART_SOURCE_FANART, Library, LibraryConfig
from resources.lib.data.localart import EXISTS
from resources.lib.data.media_types import MOVIE, SET
from resources.lib.data.nfo import NFO, NO_NFO, UNREACHABLE
from resources.lib.data.tracker import REASON_CHANGED_OUTSIDE, REASON_SET_FOLDER
from resources.lib.engine import sets
from resources.lib.engine.art import Poster
from resources.lib.engine.scan import run_scan
from resources.lib.engine.sets import pick_set_name, set_nfo_state
from resources.lib.utils import TransientProviderError
from tests.test_scan import (  # noqa: F401 (autouse fixture)
    _make_settings,
    _make_tracker,
    _mock_secondary_providers,
)

LIB = "smb://nas/Movies/"
IDENTITY = "collection:86066"
EN_NAME = "Despicable Me Collection"
NL_NAME = "Verschrikkelijke Ikke Collectie"
DE_NAME = "Ich - Einfach unverbesserlich Filmreihe"
EN_PLOT = "Gru wants to steal the moon."
NL_PLOT = "Gru wil de maan stelen."
TMDB_POSTER = "https://image.tmdb.org/t/p/original/set_nl.jpg"
TMDB_BACKDROP = "https://image.tmdb.org/t/p/original/set_bg.jpg"
FANART_POSTER = "https://assets.fanart.tv/fanart/movies/86066/movieposter/nl.jpg"
# New content: its fields are checked again on later scans rather than
# settling after the first.
RECENT = (date.today() - timedelta(days=30)).isoformat()


def _library(toggles=("movie_sets",), language="nl-NL", fallback="", **kw: Any) -> LibraryConfig:
    return LibraryConfig([Library(
        path=LIB, label="Kids", included=True, language=language,
        fallback_language=fallback, toggles=frozenset(toggles), **kw,
    )])


def _like(pattern: str, name: str) -> bool:
    """SQL LIKE as Kodi's SQLite evaluates it, case-insensitive."""
    regex = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
    return re.fullmatch("(?is)" + regex, name) is not None


class FakeKodi:
    """Kodi's sets and movies, with SetMovieDetails' set rules: a movie
    filed under a name joins the first set whose title LIKE-matches it (as
    AddSet does) or a new set with a new setid, ``set=""`` takes it out of
    its set, and AddSet overwrites the set's plot with the movie's old set
    overview. ``file_into`` misfiles every movie write into that setid."""

    def __init__(self) -> None:
        self.sets: dict[int, dict[str, Any]] = {}
        self.movies: dict[int, dict[str, Any]] = {}
        self.land_in: int | None = None
        self.file_into: int | None = None
        self.set_folder = ""
        self.update = MagicMock(side_effect=self._update)

    def add_set(self, setid: int, title: str, plot: str = "", art=None) -> None:
        self.sets[setid] = {"setid": setid, "title": title, "plot": plot,
                            "art": dict(art or {})}

    def add_movie(self, movieid: int, setid: int, tmdb: str, premiered=RECENT,
                  lib: str = LIB) -> None:
        self.movies[movieid] = {
            "movieid": movieid, "title": "Film {}".format(movieid), "set": "",
            "setid": setid, "file": "{}film{}/film.mkv".format(lib, movieid),
            "uniqueid": {"tmdb": tmdb}, "premiered": premiered,
        }

    def list_items(self, media_type, **_kw):
        assert media_type is SET
        return [kodi.flatten_art(dict(s, art=dict(s["art"])), SET) for s in self.sets.values()]

    def members(self):
        return [dict(m) for m in self.movies.values()]

    def movie_setid(self, movieid):
        if self.land_in is not None:
            return self.land_in
        return self.movies[movieid]["setid"]

    def details(self, media_type, item_id, art=True):
        assert media_type is SET
        found = self.sets.get(item_id)
        return dict(found) if found else None

    def _update(self, item_id, media_type, log_title="", **fields):
        if media_type is MOVIE:
            movie = self.movies[item_id]
            old = self.sets.get(movie["setid"]) or {}
            name = fields["set"]
            if not name:
                movie["setid"] = 0
                return True
            if self.file_into is not None:
                target = self.sets[self.file_into]
            else:
                target = next((s for s in self.sets.values() if _like(name, s["title"])), None)
            if target is None:
                setid = max(self.sets, default=0) + 1
                self.add_set(setid, name)
                target = self.sets[setid]
            if old.get("plot"):
                target["plot"] = old["plot"]
            movie["setid"] = target["setid"]
            return True
        kodi_set = self.sets[item_id]
        for key, value in fields.items():
            if key in ("title", "plot"):
                kodi_set[key] = value.strip()
            else:
                if value:
                    kodi_set["art"][key] = value
                else:
                    kodi_set["art"].pop(key, None)
        return True


@pytest.fixture
def fake():
    fk = FakeKodi()
    with patch("resources.lib.data.kodi.get_all_items", side_effect=fk.list_items), \
            patch("resources.lib.data.kodi.get_movies_for_sets", side_effect=fk.members), \
            patch("resources.lib.data.kodi.get_movie_setid", side_effect=fk.movie_setid), \
            patch("resources.lib.data.kodi.get_item_by_id", side_effect=fk.details), \
            patch("resources.lib.data.kodi.update_item", fk.update), \
            patch("resources.lib.data.kodi.movie_set_folder",
                  side_effect=lambda: fk.set_folder), \
            patch("resources.lib.engine.sets.nfo_state", return_value=NO_NFO):
        yield fk


def _collection(names=None, plots=None, posters=(), backdrops=()):
    return {
        "names": {"en": EN_NAME, "nl-NL": NL_NAME, "nl": NL_NAME} if names is None else names,
        "plots": {"en": EN_PLOT, "nl-NL": NL_PLOT, "nl": NL_PLOT} if plots is None else plots,
        "posters": list(posters), "backdrops": list(backdrops),
    }


@pytest.fixture
def tmdb_api():
    with patch("resources.lib.providers.tmdb.fetch_collection",
               return_value=_collection()) as coll, \
            patch("resources.lib.providers.tmdb.fetch_movie_collection_id",
                  return_value="86066") as member, \
            patch("resources.lib.providers.fanart.fetch_movie_art", return_value={}) as art:
        yield {"collection": coll, "member": member, "fanart": art}


def _scan(tracker, libraries, **kwargs):
    return run_scan(SET, tracker, libraries, "k", _make_settings(), **kwargs)


def _set_write(fk: FakeKodi, setid: int = 1) -> dict[str, Any]:
    """The fields of the last write to the set, {} when none."""
    for c in reversed(fk.update.call_args_list):
        if c.args[1] is SET and c.args[0] == setid:
            return c.kwargs
    return {}


def _set_writes(fk: FakeKodi) -> list[dict[str, Any]]:
    return [c.kwargs for c in fk.update.call_args_list if c.args[1] is SET]


def _movie_moves(fk: FakeKodi) -> list[tuple[int, str]]:
    """Every movie write as (movieid, set name), in order."""
    return [(c.args[0], c.kwargs["set"]) for c in fk.update.call_args_list
            if c.args[1] is MOVIE]


def _make_due(tracker):
    tracker._conn.execute("UPDATE field_status SET next_retry = '2000-01-01'")
    tracker.commit()
    tracker.start_new_cycle()


def _one_set(fk: FakeKodi, title=EN_NAME, plot=EN_PLOT, art=None) -> None:
    fk.add_set(1, title, plot, art)
    fk.add_movie(1, 1, "20352")
    fk.add_movie(2, 1, "93456")


def _fs(tracker):
    return tracker.get_field_status_map("set", IDENTITY)


# ---------------------------------------------------------------------------
# Name
# ---------------------------------------------------------------------------


def test_set_renamed_once_to_library_language_name(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _set_write(fake)["title"] == NL_NAME
    assert tracker.get_keep("set", IDENTITY)["title"]["original"] == EN_NAME
    known = tracker.get_set_names(IDENTITY)
    # The Kodi name at first look, TMDB's names and the written one.
    assert {EN_NAME.lower(), NL_NAME.lower()} <= known
    tracker.close()


def test_written_set_name_is_held_on_next_scan(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    # Kodi trims what it stores: the round trip must still match.
    tmdb_api["collection"].return_value = _collection(
        names={"en": EN_NAME, "nl-NL": NL_NAME + " ", "nl": NL_NAME + " "})
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert fake.sets[1]["title"] == NL_NAME
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert "title" not in _set_write(fake)
    assert "title" not in tracker.locked_fields("set", IDENTITY)
    tracker.close()


def test_set_name_changed_outside_is_locked(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    fake.sets[1]["title"] = "Minions and Gru"
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert "title" not in _set_write(fake)
    assert "title" in tracker.locked_fields("set", IDENTITY)
    assert _fs(tracker)["title"]["last_reason"] == REASON_CHANGED_OUTSIDE
    tracker.close()


def _folders(tmp_path, monkeypatch, kodi_stubs, fake, *names):
    monkeypatch.setattr(setfolder, "xbmcvfs", kodi_stubs["xbmcvfs"])
    root = tmp_path / "MovieSets"
    root.mkdir()
    for name in names:
        (root / name).mkdir()
    fake.set_folder = str(root)


def test_set_keeps_the_name_its_information_folder_has(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, EN_NAME)
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    write = _set_write(fake)
    assert "title" not in write
    assert write["plot"] == NL_PLOT
    assert fake.sets[1]["title"] == EN_NAME
    assert _fs(tracker)["title"]["last_reason"] == REASON_SET_FOLDER
    assert "title" not in tracker.locked_fields("set", IDENTITY)
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert "title" not in _set_write(fake)
    assert _fs(tracker)["title"]["last_reason"] == REASON_SET_FOLDER
    tracker.close()


def test_user_rename_to_a_folder_name_is_still_a_change_outside(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    """The user's own rename is locked even when the new name is one an
    information folder has."""
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, "Minions and Gru")
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert fake.sets[1]["title"] == NL_NAME
    fake.sets[1]["title"] = "Minions and Gru"
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert "title" not in _set_write(fake)
    assert "title" in tracker.locked_fields("set", IDENTITY)
    assert _fs(tracker)["title"]["last_reason"] == REASON_CHANGED_OUTSIDE
    tracker.close()


def test_set_is_renamed_once_its_information_folder_is_gone(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, EN_NAME)
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert fake.sets[1]["title"] == EN_NAME
    assert _fs(tracker)["title"]["last_reason"] == REASON_SET_FOLDER
    (tmp_path / "MovieSets" / EN_NAME).rmdir()
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert _set_write(fake)["title"] == NL_NAME
    assert "title" not in tracker.locked_fields("set", IDENTITY)
    tracker.close()


def test_set_takes_the_tmdb_name_its_information_folder_has(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, "Alien - Filmreihe")
    _one_set(fake, title="Alien Collection")
    tmdb_api["collection"].return_value = _collection(
        names={"en": "Alien Collection", "nl-NL": NL_NAME, "nl": NL_NAME,
               "de": "Alien - Filmreihe"})
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _set_write(fake)["title"] == "Alien - Filmreihe"
    assert _fs(tracker)["title"]["from_fallback"] == 1
    tracker.close()


def test_set_named_after_a_folder_in_its_own_language_is_no_fallback(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, NL_NAME)
    _one_set(fake, title=EN_NAME)
    tmdb_api["collection"].return_value = _collection(
        names={"en": EN_NAME, "nl-NL": NL_NAME, "nl": NL_NAME})
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _set_write(fake)["title"] == NL_NAME
    assert _fs(tracker)["title"]["from_fallback"] == 0
    tracker.close()


@pytest.mark.parametrize("folder_state", ["unset", "error"])
def test_set_renamed_when_no_folder_applies(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch, folder_state):
    if folder_state == "error":
        _folders(tmp_path, monkeypatch, kodi_stubs, fake, EN_NAME)
        kodi_stubs["xbmcvfs"].listdir = MagicMock(side_effect=OSError("down"))
        kodi_stubs["xbmcvfs"].exists = MagicMock(side_effect=OSError("down"))
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _set_write(fake)["title"] == NL_NAME
    tracker.close()


def test_set_name_falls_back_then_english(tmp_path, kodi_stubs, fake, tmdb_api):
    names = {"en": EN_NAME, "de-DE": DE_NAME, "de": DE_NAME}
    assert pick_set_name(names, "nl-NL", "de-DE") == (DE_NAME, True)
    assert pick_set_name(names, "nl-NL", None) == (EN_NAME, True)
    assert pick_set_name({"nl": NL_NAME, **names}, "nl-BE", "de-DE") == (NL_NAME, False)
    assert pick_set_name({}, "nl-NL", "de-DE") == (None, False)

    _one_set(fake)
    tmdb_api["collection"].return_value = _collection(names=names)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library(fallback="de-DE"))
    assert _set_write(fake)["title"] == DE_NAME
    assert _fs(tracker)["title"]["from_fallback"] == 1
    tracker.close()


# ---------------------------------------------------------------------------
# Plot and NFO
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("plot", ["", EN_PLOT])
def test_set_plot_filled_and_wrong_language_replaced(tmp_path, kodi_stubs, fake, tmdb_api,
                                                     plot):
    _one_set(fake, plot=plot)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _set_write(fake)["plot"] == NL_PLOT
    tracker.close()


@pytest.mark.parametrize("plot,written", [("", "Gru will den Mond."), (EN_PLOT, None)])
def test_set_plot_fallback_only_fills(tmp_path, kodi_stubs, fake, tmdb_api, plot, written):
    """No Dutch plot: the German one fills an empty plot, read from the same
    answer, and never replaces the English one."""
    plots = {"en": EN_PLOT, "de-DE": "Gru will den Mond.", "de": "Gru will den Mond."}
    tmdb_api["collection"].return_value = _collection(plots=plots)
    _one_set(fake, plot=plot)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library(fallback="de-DE"))
    assert _set_write(fake).get("plot") == written
    assert tmdb_api["collection"].call_count == 1
    tracker.close()


@pytest.mark.parametrize("states,written", [
    ([NFO, NFO], False),
    ([NFO, NO_NFO], True),
])
def test_set_on_all_nfo_members_keeps_name_and_plot(tmp_path, kodi_stubs, fake, tmdb_api,
                                                    states, written):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.sets.nfo_state", side_effect=list(states)):
        _scan(tracker, _library())
    write = _set_write(fake)
    assert ("title" in write) is written
    assert ("plot" in write) is written
    tracker.close()


def test_set_nfo_state():
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[NFO, NFO]):
        assert set_nfo_state(("a", "b")) == NFO
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[NFO, UNREACHABLE]):
        assert set_nfo_state(("a", "b")) == UNREACHABLE
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[NFO, NO_NFO]):
        assert set_nfo_state(("a", "b")) == NO_NFO
    # A reachable member without an NFO decides the set whatever the
    # unreachable one would say.
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[UNREACHABLE, NO_NFO]):
        assert set_nfo_state(("a", "b")) == NO_NFO
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[NO_NFO, UNREACHABLE]):
        assert set_nfo_state(("a", "b")) == NO_NFO


def test_unreachable_member_leaves_all_nfo_set_untouched(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[NFO, UNREACHABLE]):
        stats = _scan(tracker, _library())
    assert stats["unreachable"] == 1
    assert _set_writes(fake) == []
    assert _fs(tracker) == {}
    tracker.close()


def test_member_whose_video_is_gone_does_not_stall_its_set(tmp_path, kodi_stubs, fake,
                                                          tmdb_api):
    """A replaced release Kodi has not cleaned yet: its file is gone, the
    other member answers without an NFO, so the set is scanned."""
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.sets.nfo_state", side_effect=[UNREACHABLE, NO_NFO]):
        stats = _scan(tracker, _library())
    assert stats["unreachable"] == 0
    assert _set_write(fake)["title"] == NL_NAME
    tracker.close()


def test_set_local_art_is_judged_by_its_folder(tmp_path, kodi_stubs, fake, tmdb_api):
    """A set has no video of its own: its local art is not tied to any
    member's file, so a member whose video is gone cannot make it
    unreachable."""
    local = "smb://nas/MovieSets/Despicable Me/poster.jpg"
    _one_set(fake, art={"poster": local})
    tracker = _make_tracker(tmp_path)
    with patch("resources.lib.engine.scan.local_art_state", return_value=EXISTS) as check:
        _scan(tracker, _library(toggles=("movie_sets", "posters")))
    check.assert_called_once_with(local, "")
    tracker.close()


# ---------------------------------------------------------------------------
# Art
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("toggles,art", [
    (("movie_sets",), set()),
    (("movie_sets", "posters"), {"poster"}),
    (("movie_sets", "posters", "fanart"), {"poster", "fanart"}),
])
def test_set_poster_and_fanart_need_their_ticks(tmp_path, kodi_stubs, fake, tmdb_api,
                                                toggles, art):
    tmdb_api["collection"].return_value = _collection(
        posters=[Poster(TMDB_POSTER, "tmdb", "nl", (6.0, 10))],
        backdrops=[Poster(TMDB_BACKDROP, "tmdb", None, (6.0, 10))])
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library(toggles=toggles))
    write = _set_write(fake)
    assert {k for k in write if k not in ("title", "plot")} == art
    if "poster" in art:
        assert write["poster"] == TMDB_POSTER
    if "fanart" in art:
        assert write["fanart"] == TMDB_BACKDROP
    tracker.close()


def test_set_art_from_fanart_collection(tmp_path, kodi_stubs, fake, tmdb_api):
    tmdb_api["fanart"].return_value = {
        "poster": [Poster(FANART_POSTER, "fanart", "nl", (4,))]}
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    cache: dict = {}
    _scan(tracker, _library(toggles=("movie_sets", "posters"), art_source=ART_SOURCE_FANART),
          fanart_cache=cache)
    assert _set_write(fake)["poster"] == FANART_POSTER
    assert tmdb_api["fanart"].call_args.args[:2] == ("86066", None)
    assert ("collection", "86066") in cache
    tracker.close()


# ---------------------------------------------------------------------------
# Age and member collections
# ---------------------------------------------------------------------------


def test_set_age_follows_newest_member(tmp_path, kodi_stubs, fake, tmdb_api):
    recent = (date.today() - timedelta(days=10)).isoformat()
    fake.add_set(1, EN_NAME, EN_PLOT)
    fake.add_movie(1, 1, "20352", premiered="2010-07-09")
    fake.add_movie(2, 1, "93456", premiered=recent)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert tracker.get_item("set", IDENTITY)["premiered"] == recent
    # New content: the name is checked again within weeks, not a year.
    next_retry = date.fromisoformat(_fs(tracker)["title"]["next_retry"])
    assert next_retry - date.today() < timedelta(days=60)
    tracker.close()


def test_member_collection_fetched_once(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    # The movie pass already stored one member's collection.
    tracker.set_movie_collection("20352", "86066", "2026-11-01")
    _scan(tracker, _library())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["93456"]
    _make_due(tracker)
    tmdb_api["member"].reset_mock()
    _scan(tracker, _library())
    tmdb_api["member"].assert_not_called()
    assert tracker.get_movie_collection("93456") == "86066"
    tracker.close()


def test_stale_none_is_asked_again(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tmdb_api["member"].return_value = "10"
    tracker = _make_tracker(tmp_path)
    old = (date.today() - timedelta(days=200)).isoformat()
    tracker.set_movie_collection("20352", "", old)
    tracker.set_movie_collection("93456", "", date.today().isoformat())
    _scan(tracker, _library())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["20352"]
    assert tracker.get_movie_collection("20352") == "10"
    assert tracker.get_movie_collection("93456") == ""
    tracker.close()


def test_transient_collection_lookup_leaves_clock_alone(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tmdb_api["member"].side_effect = TransientProviderError("down")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert tracker.get_movie_collection("20352") is None
    assert tracker.get_item("set", IDENTITY) is None
    assert _fs(tracker) == {}
    tmdb_api["collection"].assert_not_called()
    assert _set_writes(fake) == []
    tracker.close()


def test_transient_member_lookup_counts_as_transient(tmp_path, kodi_stubs, fake, tmdb_api):
    """Update now tells "could not check" from "left alone" by this count."""
    _one_set(fake)
    tmdb_api["member"].side_effect = TransientProviderError("down")
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library(), reset=True, only_set=1)
    # One per member TMDB did not answer for.
    assert stats["transient"] == 2
    assert tracker.get_movie_collection("20352") is None
    assert _fs(tracker) == {}
    assert _set_writes(fake) == []
    tracker.close()


def test_transient_collection_fetch_leaves_clock_alone(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tmdb_api["collection"].side_effect = TransientProviderError("down")
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library(toggles=("movie_sets", "posters")))
    fs = _fs(tracker)
    assert all(not int(fs[f].get("fetch_count") or 0) for f in fs)
    assert stats["transient"] >= 2
    assert _set_writes(fake) == []
    tracker.close()


# ---------------------------------------------------------------------------
# Duplicate sets
# ---------------------------------------------------------------------------


def _managed_then_duplicate(fake: FakeKodi, tracker, tmdb_api, premiered=RECENT) -> None:
    """Scan the lone set (renamed to Dutch), then let Kodi's scraper file a
    new movie of the collection under the old English name."""
    fake.add_set(1, EN_NAME, EN_PLOT)
    fake.add_movie(1, 1, "20352", premiered=premiered)
    fake.add_movie(2, 1, "93456", premiered=premiered)
    _scan(tracker, _library())
    assert fake.sets[1]["title"] == NL_NAME
    fake.sets[1]["plot"] = NL_PLOT
    fake.add_set(2, EN_NAME, EN_PLOT)
    fake.add_movie(3, 2, "211672", premiered=premiered)
    _make_due(tracker)
    fake.update.reset_mock()


def test_merge_moves_duplicate_members(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, NL_NAME)]
    assert fake.movies[3]["setid"] == 1
    assert stats["moved"] == 1
    move = tracker.get_set_move("tmdb:211672")
    assert (move["kodi_id"], move["to_setid"], move["from_name"]) == (3, 1, EN_NAME)
    # The duplicate is neither renamed nor deleted.
    assert 2 in fake.sets and _set_write(fake, 2) == {}
    tracker.close()


def test_first_scan_learns_names_and_merges(tmp_path, kodi_stubs, fake, tmdb_api):
    """Two sets of one collection on the first scan: TMDB's names are
    recorded before the merge decision, so the scraper's set is merged."""
    fake.add_set(1, NL_NAME, NL_PLOT)
    fake.add_movie(1, 1, "20352")
    fake.add_movie(2, 1, "93456")
    fake.add_set(2, EN_NAME, EN_PLOT)
    fake.add_movie(3, 2, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, NL_NAME)]
    tracker.close()


def test_user_named_set_with_another_collections_movie_is_never_merged(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_set(1, "Favourites", "")
    fake.add_movie(1, 1, "20352")
    fake.add_movie(2, 1, "93456")
    fake.add_movie(4, 1, "808")
    fake.add_set(2, EN_NAME, EN_PLOT)
    fake.add_movie(3, 2, "211672")
    tmdb_api["member"].side_effect = lambda tmdb_id, _key: "2150" if tmdb_id == "808" else "86066"
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert _set_write(fake, 1).get("title") is None
    assert "favourites" not in tracker.get_set_names(IDENTITY)
    tracker.close()


def _managed_then_unknown_named(fake: FakeKodi, tracker) -> None:
    """Scan the lone set (renamed to Dutch), then let Kodi's scraper file a
    new movie of the collection under a name TMDB no longer lists (htpc1:
    "The Super Mario Bros. Collection")."""
    fake.add_set(1, EN_NAME, EN_PLOT)
    fake.add_movie(1, 1, "20352")
    fake.add_movie(2, 1, "93456")
    _scan(tracker, _library())
    assert fake.sets[1]["title"] == NL_NAME
    fake.add_set(2, "Despicable Me Bros. Collection", "")
    fake.add_movie(3, 2, "211672")
    _make_due(tracker)
    fake.update.reset_mock()


def test_merged_set_name_is_learned(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_unknown_named(fake, tracker)
    assert "despicable me bros. collection" not in tracker.get_set_names(IDENTITY)
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, NL_NAME)]
    assert stats["moved"] == 1
    assert "despicable me bros. collection" in tracker.get_set_names(IDENTITY)
    # Learned from the merge only: it marks a duplicate, never a target.
    assert "despicable me bros. collection" in tracker.get_merged_set_names(IDENTITY)
    tracker.close()


def test_name_not_learned_when_the_move_did_not_land(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_unknown_named(fake, tracker)
    fake.land_in = 7
    _scan(tracker, _library())
    assert "despicable me bros. collection" not in tracker.get_set_names(IDENTITY)
    tracker.close()


def test_user_moved_movie_from_an_unknown_named_set_not_merged_back(
        tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_unknown_named(fake, tracker)
    _scan(tracker, _library())
    assert fake.movies[3]["setid"] == 1
    # The user puts the movie back in the second set by hand.
    fake.movies[3]["setid"] = 2
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert fake.movies[3]["setid"] == 2
    assert tracker.get_set_move("tmdb:211672")["locked"] == 1
    tracker.close()


def test_merge_puts_managed_plot_back(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    # Old movies: the set's plot settled on the first scan, so the only
    # plot write now is the one that puts it back.
    _managed_then_duplicate(fake, tracker, tmdb_api, premiered="2010-07-09")
    log = MagicMock()
    with patch.object(sets, "log", log):
        _scan(tracker, _library())
    assert fake.movies[3]["setid"] == 1
    assert fake.sets[1]["plot"] == NL_PLOT
    assert _set_writes(fake) == [{"plot": NL_PLOT}]
    assert "sets.plot_restored" in [c.kwargs["event"] for c in log.info.call_args_list]
    tracker.close()


def test_refreshed_member_is_merged_again(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    _scan(tracker, _library())
    assert fake.movies[3]["setid"] == 1
    # A refresh deletes and re-adds the movie: new movieid, old set name.
    del fake.movies[3]
    fake.add_movie(30, 2, "211672")
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(30, NL_NAME)]
    move = tracker.get_set_move("tmdb:211672")
    assert (move["kodi_id"], move["locked"]) == (30, 0)
    tracker.close()


def test_user_moved_member_locked_not_moved(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    _scan(tracker, _library())
    # The user puts the same movie back in the English set by hand.
    fake.movies[3]["setid"] = 2
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert tracker.get_set_move("tmdb:211672")["locked"] == 1
    tracker.close()


def test_move_verified_by_setid(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    fake.land_in = 7
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, NL_NAME)]
    assert tracker.get_set_move("tmdb:211672") is None
    assert stats["moved"] == 0
    assert [c.kwargs["event"] for c in log.warning.call_args_list] == ["sets.move_failed"]
    tracker.close()


def test_new_only_cycle_still_merges(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    calls = tmdb_api["collection"].call_count
    stats = _scan(tracker, _library(), new_only=True)
    assert _movie_moves(fake) == [(3, NL_NAME)]
    assert stats["moved"] == 1
    # The managed set is not new, so it is not scanned.
    assert tmdb_api["collection"].call_count == calls
    tracker.close()


def test_only_set_merges_its_collection_and_scans_its_managed_set(
        tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    # Update now on the duplicate: its movie moves, the managed set is scanned.
    stats = _scan(tracker, _library(), reset=True, only_set=2)
    assert _movie_moves(fake) == [(3, NL_NAME)]
    assert stats["processed"] == 1
    tracker.close()


# ---------------------------------------------------------------------------
# Browsing, stopping and presence
# ---------------------------------------------------------------------------


class _Monitor:
    def abortRequested(self) -> bool:
        return False

    def waitForAbort(self, timeout: float = 0) -> bool:
        return False


def _record_order(fake: FakeKodi):
    """A browse hold stand-in and the list that records it beside each Kodi
    write, in order."""
    order: list[str] = []
    original = fake.update.side_effect

    def update(item_id, media_type, log_title="", **fields):
        order.append("{}:{}".format(media_type.name, ",".join(sorted(fields))))
        return original(item_id, media_type, log_title, **fields)

    fake.update.side_effect = update
    return MagicMock(side_effect=lambda *a: order.append("hold")), order


def test_set_moves_held_while_browsing(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api, premiered="2010-07-09")
    hold, order = _record_order(fake)
    with patch("resources.lib.engine.scan._hold_while_browsing", hold):
        _scan(tracker, _library(), monitor=_Monitor())
    # Held before the move; the plot restore follows the move at once.
    assert order[:3] == ["hold", "movie:set", "set:plot"]
    tracker.close()


def test_update_now_moves_hold_only_while_keys_are_pressed(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    hold, _order = _record_order(fake)
    with patch("resources.lib.engine.scan._hold_while_browsing", hold), \
            patch("resources.lib.engine.scan._stop_requested", return_value=True):
        _scan(tracker, _library(), monitor=_Monitor(), reset=True, only_set=2)
    # Update now holds a move only while keys are pressed.
    assert hold.call_args_list
    assert all(c.args[2] == UPDATE_NOW_IDLE_SECONDS for c in hold.call_args_list)
    assert _movie_moves(fake) == [(3, NL_NAME)]
    tracker.close()


def test_stop_scan_before_a_move_ends_the_set_pass(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _managed_then_duplicate(fake, tracker, tmdb_api)
    # Not stopped when the pass starts; stopped by the time a move is due.
    stops = iter([False])
    with patch("resources.lib.engine.scan._stop_requested",
               side_effect=lambda: next(stops, True)):
        stats = _scan(tracker, _library(), monitor=_Monitor())
    assert _movie_moves(fake) == []
    assert stats["stopped"] and stats["aborted"]
    assert stats["processed"] == 0
    tracker.close()


def test_left_alone_managed_set_stays_present(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    tracker._conn.execute("UPDATE items SET last_seen = '2000-01-01' WHERE media_type = 'set'")
    tracker.commit()
    tracker.start_new_cycle()
    # Movie sets unticked in the set's library: the set is left alone.
    _scan(tracker, _library(toggles=("plots",)))
    tracker.prune_orphans("set", cutoff=date.today().isoformat())
    assert tracker.get_item("set", IDENTITY) is not None
    assert tracker.get_keep("set", IDENTITY)["title"]["original"] == EN_NAME
    assert EN_NAME.lower() in tracker.get_set_names(IDENTITY)
    tracker.close()


# ---------------------------------------------------------------------------
# Movies in no set join their collection's set
# ---------------------------------------------------------------------------


def _events(log: MagicMock, level: str) -> list[dict[str, Any]]:
    return [c.kwargs for c in getattr(log, level).call_args_list]


def test_loose_movie_joins_the_managed_set(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_movie(3, 0, "211672")
    tracker = _make_tracker(tmp_path)
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    # Joined under the set's name at the time; the set pass renames it after.
    assert _movie_moves(fake) == [(3, EN_NAME)]
    assert fake.movies[3]["setid"] == 1
    assert (stats["joined"], stats["sets_created"], stats["moved"]) == (1, 0, 0)
    move = tracker.get_set_move("tmdb:211672")
    assert (move["kodi_id"], move["from_name"], move["to_setid"], move["locked"]) == (
        3, "", 1, 0)
    assert {"event": "sets.joined", "movie": "Film 3", "set": EN_NAME, "setid": 1,
            "created": False} in _events(log, "info")
    # The set the movie joined is scanned in the same pass, with it counted.
    assert tracker.get_item("set", IDENTITY)["kodi_id"] == 1
    assert fake.sets[1]["title"] == NL_NAME
    tracker.close()


def test_collection_without_a_set_gets_one_and_later_movies_join_it(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    fake.add_movie(2, 0, "93456")
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library())
    # Named for the library language; the second movie joins the new set.
    assert _movie_moves(fake) == [(1, NL_NAME), (2, NL_NAME)]
    assert list(fake.sets) == [1]
    assert fake.sets[1]["title"] == NL_NAME
    assert fake.movies[1]["setid"] == fake.movies[2]["setid"] == 1
    assert (stats["joined"], stats["sets_created"]) == (2, 1)
    assert tracker.get_set_move("tmdb:20352")["to_setid"] == 1
    assert tracker.get_set_move("tmdb:93456")["to_setid"] == 1
    assert {EN_NAME.lower(), NL_NAME.lower()} <= tracker.get_set_names(IDENTITY)
    # The created set comes back to the pass and is scanned at once.
    assert stats["processed"] == 1
    assert tracker.get_item("set", IDENTITY)["kodi_id"] == 1
    assert _set_write(fake)["plot"] == NL_PLOT
    tracker.close()


def test_created_set_takes_the_name_of_its_set_information_folder(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    monkeypatch.setattr(setfolder, "xbmcvfs", kodi_stubs["xbmcvfs"])
    folder = tmp_path / "MovieSets"
    (folder / "Despicable Me Collection").mkdir(parents=True)
    fake.set_folder = str(folder)
    fake.add_movie(1, 0, "20352")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(1, EN_NAME)]
    tracker.close()


def test_set_information_folder_listed_once_per_pass(
        tmp_path, kodi_stubs, fake, tmdb_api, monkeypatch):
    _folders(tmp_path, monkeypatch, kodi_stubs, fake, EN_NAME)
    _one_set(fake)
    fake.add_movie(3, 0, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    # The folder keeps the set's name, and the movie in no set joins it.
    assert "title" not in _set_write(fake)
    assert _movie_moves(fake) == [(3, EN_NAME)]
    vfs = kodi_stubs["xbmcvfs"]
    listings = [c for c in vfs.listdir.call_args_list
                if str(c.args[0]).startswith(fake.set_folder)]
    assert len(listings) == 1
    assert not [c for c in vfs.exists.call_args_list
                if str(c.args[0]).startswith(fake.set_folder)]
    tracker.close()


def test_stop_during_joins_keeps_the_written_join_only(tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    fake.add_movie(2, 0, "93456")
    tracker = _make_tracker(tmp_path)
    # Stored answers: no lookup runs, so the stop checks are the writes'.
    for tmdb_id in ("20352", "93456"):
        tracker.set_movie_collection(tmdb_id, "86066", date.today().isoformat())
    # Not stopped at the start of the pass nor before the first join.
    stops = iter([False, False])
    with patch("resources.lib.engine.scan._stop_requested",
               side_effect=lambda: next(stops, True)):
        stats = _scan(tracker, _library(), monitor=_Monitor())
    assert _movie_moves(fake) == [(1, NL_NAME)]
    assert tracker.get_set_move("tmdb:20352")["to_setid"] == 1
    assert tracker.get_set_move("tmdb:93456") is None
    assert fake.movies[2]["setid"] == 0
    assert stats["stopped"] and stats["processed"] == 0
    assert stats["joined"] == 1
    # The next scan finishes the joins into the one set.
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(1, NL_NAME), (2, NL_NAME)]
    assert fake.movies[2]["setid"] == 1
    assert list(fake.sets) == [1]
    assert tracker.get_set_move("tmdb:93456")["to_setid"] == 1
    tracker.close()


def test_stop_during_lookups_asks_no_further_and_joins_nothing(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    fake.add_movie(2, 0, "93456")
    tracker = _make_tracker(tmp_path)
    # Not stopped at the start of the pass nor before the first lookup.
    stops = iter([False, False])
    with patch("resources.lib.engine.scan._stop_requested",
               side_effect=lambda: next(stops, True)):
        stats = _scan(tracker, _library(), monitor=_Monitor())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["20352"]
    # The answer received is real and stays recorded.
    assert tracker.get_movie_collection("20352") == "86066"
    assert tracker.get_movie_collection("93456") is None
    assert _movie_moves(fake) == []
    tmdb_api["collection"].assert_not_called()
    assert stats["stopped"] and stats["aborted"]
    assert stats["joined"] == 0 and stats["processed"] == 0
    # The next scan asks only for the movie not yet answered, then joins both.
    _scan(tracker, _library())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["20352", "93456"]
    assert fake.movies[1]["setid"] == fake.movies[2]["setid"] == 1
    tracker.close()


def test_shutdown_during_lookups_ends_the_set_pass(tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    monitor = MagicMock()
    monitor.abortRequested.return_value = True
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library(), monitor=monitor)
    tmdb_api["member"].assert_not_called()
    assert _movie_moves(fake) == []
    assert stats["aborted"] and not stats["stopped"]
    tracker.close()


def test_transient_candidate_lookup_joins_nothing(tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    tmdb_api["member"].side_effect = TransientProviderError("down")
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert stats["transient"] == 1
    assert tracker.get_movie_collection("20352") is None
    assert tracker.get_set_move("tmdb:20352") is None
    tmdb_api["collection"].assert_not_called()
    tracker.close()


def test_transient_answer_for_a_stale_none_keeps_it(tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_movie(1, 0, "20352")
    old = (date.today() - timedelta(days=200)).isoformat()
    tracker = _make_tracker(tmp_path)
    tracker.set_movie_collection("20352", "", old)
    tmdb_api["member"].side_effect = TransientProviderError("down")
    stats = _scan(tracker, _library())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["20352"]
    assert tracker.get_movie_collection_row("20352") == {"collection_id": "", "checked_on": old}
    assert stats["transient"] == 1
    assert _movie_moves(fake) == []
    tracker.close()


def test_misfiled_join_is_taken_back_out(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_set(5, "Other")
    fake.add_movie(3, 0, "211672")
    fake.file_into = 5
    tracker = _make_tracker(tmp_path)
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, EN_NAME), (3, "")]
    assert fake.movies[3]["setid"] == 0
    assert tracker.get_set_move("tmdb:211672") is None
    assert stats["joined"] == 0
    failed = [e for e in _events(log, "warning") if e["event"] == "sets.move_failed"]
    assert len(failed) == 1 and failed[0]["setid"] == 5
    tracker.close()


def test_creation_skipped_when_the_name_would_match_another_set(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """AddSet matches by LIKE: "100% Wolf Collection" would file the movie
    into "100x Wolf Collection"."""
    tmdb_api["collection"].return_value = _collection(
        names={"en": "100% Wolf Collection"}, plots={})
    fake.add_set(9, "100x Wolf Collection")
    fake.add_movie(1, 0, "20352")
    tracker = _make_tracker(tmp_path)
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert stats["joined"] == 0
    assert tracker.get_set_move("tmdb:20352") is None
    skipped = [e for e in _events(log, "debug") if e.get("event") == "sets.join_skipped"]
    assert [e["reason"] for e in skipped] == ["name_collision"]
    tracker.close()


def test_set_carrying_a_fetched_name_is_not_duplicated(tmp_path, kodi_stubs, fake, tmdb_api):
    """A set Kodi has under one of the collection's TMDB names, that nothing
    told the planning about yet: no second set is made beside it."""
    fake.add_set(9, NL_NAME)
    fake.add_movie(5, 9, "555", lib="smb://nas/Other/")
    fake.add_movie(1, 0, "20352")
    tracker = _make_tracker(tmp_path)
    tracker.set_movie_collection("555", "10", date.today().isoformat())
    log = MagicMock()
    with patch.object(sets, "log", log):
        _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert list(fake.sets) == [9]
    assert NL_NAME.lower() in tracker.get_set_names(IDENTITY)
    skipped = [e for e in _events(log, "debug") if e.get("event") == "sets.join_skipped"]
    assert [e["reason"] for e in skipped] == ["has_set"]
    tracker.close()


def _empty_set_left_behind(fake: FakeKodi, tracker: Any, title: str = NL_NAME) -> None:
    """A creation an earlier scan took back: Kodi keeps the set it made,
    empty, and the tracker knows the collection's TMDB names."""
    fake.add_set(9, title)
    fake.add_movie(1, 0, "20352")
    tracker.add_set_names(IDENTITY, [EN_NAME, NL_NAME])
    tracker.commit()


def test_empty_set_with_the_collection_name_becomes_its_set(
        tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _empty_set_left_behind(fake, tracker)
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(1, NL_NAME)]
    assert list(fake.sets) == [9] and fake.movies[1]["setid"] == 9
    assert tracker.get_set_move("tmdb:20352")["to_setid"] == 9
    assert (stats["joined"], stats["sets_created"]) == (1, 0)
    reused = [e for e in _events(log, "info") if e.get("event") == "sets.empty_set_reused"]
    assert [(e["set"], e["setid"]) for e in reused] == [(NL_NAME, 9)]
    tracker.close()


def test_misfiled_join_into_an_empty_set_is_taken_back_out(
        tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _empty_set_left_behind(fake, tracker)
    fake.add_movie(2, 0, "93456")
    fake.add_set(5, "Other")
    fake.file_into = 5
    stats = _scan(tracker, _library())
    # The name files movies elsewhere: the collection's next movie waits.
    assert _movie_moves(fake) == [(1, NL_NAME), (1, "")]
    assert fake.movies[1]["setid"] == 0 and fake.movies[2]["setid"] == 0
    assert tracker.get_set_move("tmdb:20352") is None
    assert stats["joined"] == 0
    tracker.close()


def test_set_with_the_collection_name_and_a_movie_still_blocks(
        tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _empty_set_left_behind(fake, tracker)
    fake.add_movie(5, 9, "555", lib="smb://nas/Other/")
    tracker.set_movie_collection("555", "10", date.today().isoformat())
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert fake.movies[1]["setid"] == 0
    assert stats["joined"] == 0
    tracker.close()


def test_empty_set_with_a_similar_name_still_blocks(tmp_path, kodi_stubs, fake, tmdb_api):
    tracker = _make_tracker(tmp_path)
    _empty_set_left_behind(fake, tracker, title=NL_NAME.upper())
    log = MagicMock()
    with patch.object(sets, "log", log):
        stats = _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert list(fake.sets) == [9]
    assert stats["joined"] == 0
    skipped = [e for e in _events(log, "debug") if e.get("event") == "sets.join_skipped"]
    assert [e["reason"] for e in skipped] == ["has_set"]
    tracker.close()


def test_set_in_an_excluded_library_counts_through_its_stored_member(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555", lib="smb://nas/Other/")
    fake.add_movie(1, 0, "20352")
    tracker = _make_tracker(tmp_path)
    tracker.set_movie_collection("555", "86066", date.today().isoformat())
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert list(fake.sets) == [9]
    # The member outside the ticked libraries is not asked about.
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["20352"]
    tmdb_api["collection"].assert_not_called()
    tracker.close()


def test_movie_the_user_took_out_stays_out(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_movie(3, 0, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert fake.movies[3]["setid"] == 1
    # The user takes the movie out of the set again.
    fake.movies[3]["setid"] = 0
    _make_due(tracker)
    fake.update.reset_mock()
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert tracker.get_set_move("tmdb:211672")["locked"] == 1
    # Kodi refreshes it (new movieid): the locked record still holds.
    del fake.movies[3]
    fake.add_movie(30, 0, "211672")
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert tracker.get_set_move("tmdb:211672")["locked"] == 1
    tracker.close()


def test_update_now_on_a_set_joins_only_its_collection(tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_movie(3, 0, "211672")
    fake.add_movie(4, 0, "444")
    today = date.today().isoformat()
    tracker = _make_tracker(tmp_path)
    for tmdb_id in ("20352", "93456", "211672"):
        tracker.set_movie_collection(tmdb_id, "86066", today)
    tracker.set_movie_collection("444", "10", today)
    stats = _scan(tracker, _library(), reset=True, only_set=1)
    assert _movie_moves(fake) == [(3, EN_NAME)]
    assert stats["joined"] == 1 and stats["sets_created"] == 0
    assert stats["processed"] == 1
    tracker.close()


def _member_answers(timeouts: set[str], answer: str = "86066"):
    """A movie collection lookup that times out for ``timeouts`` and names
    ``answer`` for every other movie."""
    def lookup(tmdb_id, _key):
        if tmdb_id in timeouts:
            raise TransientProviderError("timeout")
        return answer
    return lookup


def test_no_set_is_created_while_a_set_member_lookup_timed_out(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """The member of the user's set "Mine" may be of the collection: a set
    made beside it could not be taken back."""
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555")
    fake.add_movie(1, 0, "20352")
    tmdb_api["member"].side_effect = _member_answers({"555"})
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == ["555", "20352"]
    assert _movie_moves(fake) == []
    assert list(fake.sets) == [9]
    assert stats["sets_created"] == 0 and stats["transient"] == 1
    assert tracker.get_set_move("tmdb:20352") is None
    tracker.close()


def test_joins_into_a_managed_set_run_while_a_set_member_lookup_timed_out(
        tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555")
    fake.add_movie(3, 0, "211672")
    tmdb_api["member"].side_effect = _member_answers({"555"})
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, EN_NAME)]
    assert stats["joined"] == 1 and stats["sets_created"] == 0
    tracker.close()


def _ticked_and_unticked() -> LibraryConfig:
    return LibraryConfig([
        Library(path=LIB, label="Kids", included=True, language="nl-NL",
                fallback_language="", toggles=frozenset({"movie_sets"})),
        Library(path=OTHER, label="Mine", included=True, language="nl-NL",
                fallback_language="", toggles=frozenset()),
    ])


OTHER = "smb://nas/Other/"


def test_set_member_without_an_answer_is_asked_before_a_set_is_created(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """A set the user keeps in a library without Movie sets ticked: its
    member was never asked about, so it is asked before a set is made."""
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555", premiered="2001-01-01", lib=OTHER)
    fake.add_movie(1, 0, "20352")
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _ticked_and_unticked())
    assert sorted(c.args[0] for c in tmdb_api["member"].call_args_list) == ["20352", "555"]
    assert tracker.get_movie_collection("555") == "86066"
    assert _movie_moves(fake) == []
    assert list(fake.sets) == [9]
    assert stats["sets_created"] == 0
    tmdb_api["collection"].assert_not_called()
    tracker.close()


def test_set_member_asked_before_a_creation_is_asked_once(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """A member of no collection is stored for good: the next scan does not
    ask about it again and the set is made."""
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555", lib=OTHER)
    fake.add_movie(1, 0, "20352")
    tmdb_api["member"].side_effect = lambda tmdb_id, _key: "" if tmdb_id == "555" else "86066"
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _ticked_and_unticked())
    assert tracker.get_movie_collection("555") == ""
    assert _movie_moves(fake) == [(1, NL_NAME)]
    tmdb_api["member"].reset_mock()
    _make_due(tracker)
    _scan(tracker, _ticked_and_unticked())
    assert [c.args[0] for c in tmdb_api["member"].call_args_list] == []
    tracker.close()


def test_creation_waits_when_the_asked_set_member_times_out(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_set(9, "Mine")
    fake.add_movie(5, 9, "555", lib=OTHER)
    fake.add_movie(1, 0, "20352")
    tmdb_api["member"].side_effect = _member_answers({"555"})
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _ticked_and_unticked())
    assert _movie_moves(fake) == []
    assert stats["transient"] == 1
    assert tracker.get_movie_collection("555") is None
    tracker.close()


def test_movie_taken_out_of_a_set_seen_before_stays_out(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """The user put the movie in the set and MetaMender never moved it:
    seen in the managed set, then in no set, it was taken out by the user."""
    _one_set(fake)
    fake.add_movie(3, 1, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    fake.movies[3]["setid"] = 0
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert fake.movies[3]["setid"] == 0
    assert tracker.get_set_seen("tmdb:211672")["locked"] == 1
    # Kodi re-adding it (a new movieid) does not undo the user's choice.
    del fake.movies[3]
    fake.add_movie(30, 0, "211672")
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    tracker.close()


def test_movie_user_moved_from_managed_set_to_own_set_is_not_merged_back(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """MetaMender never moved the movie, so only its sighting in the
    managed set shows the user put it in "Mine", a set holding only movies
    of the collection."""
    _one_set(fake)
    fake.add_movie(3, 1, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    fake.add_set(2, "Mine")
    fake.movies[3]["setid"] = 2
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert fake.movies[3]["setid"] == 2
    assert tracker.get_set_seen("tmdb:211672")["locked"] == 1
    # The lock holds at later scans too.
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    tracker.close()


def test_movie_metamender_moved_out_of_a_seen_set_is_not_locked(
        tmp_path, kodi_stubs, fake, tmdb_api):
    """Set 1 is managed and its movies are seen there; then the tracker
    holds set 2, so set 1 is a duplicate and MetaMender moves them. The
    sightings in set 1 outlive that scan, and its own moves explain them."""
    _one_set(fake)
    fake.add_movie(3, 1, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert tracker.get_set_seen("tmdb:211672")["setid"] == 1
    fake.add_set(2, EN_NAME)
    fake.add_movie(4, 2, "1004")
    tracker._conn.execute("UPDATE items SET kodi_id = 2 WHERE media_type = 'set' "
                          "AND identity = ?", (IDENTITY,))
    tracker.commit()
    _make_due(tracker)
    _scan(tracker, _library())
    assert fake.movies[3]["setid"] == 2
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert tracker.get_set_move("tmdb:211672")["locked"] == 0
    assert tracker.get_set_seen("tmdb:211672")["locked"] == 0
    assert _movie_moves(fake) == []
    tracker.close()


def test_readded_movie_in_another_set_is_not_locked(tmp_path, kodi_stubs, fake, tmdb_api):
    """A refresh re-adds the movie under a new movieid, and the scraper
    files it under the collection's old name: a duplicate, merged."""
    _one_set(fake)
    fake.add_movie(3, 1, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    fake.add_set(2, EN_NAME)
    del fake.movies[3]
    fake.add_movie(30, 2, "211672")
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(30, NL_NAME)]
    assert fake.movies[30]["setid"] == 1
    assert tracker.get_set_seen("tmdb:211672")["locked"] == 0
    tracker.close()


def test_movie_readded_by_kodi_out_of_a_seen_set_may_join(
        tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_movie(3, 1, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    # A refresh: Kodi deletes the movie and adds it again in no set.
    del fake.movies[3]
    fake.add_movie(30, 0, "211672")
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(30, NL_NAME)]
    assert fake.movies[30]["setid"] == 1
    tracker.close()


def test_movie_never_seen_in_a_set_joins(tmp_path, kodi_stubs, fake, tmdb_api):
    """A removal made before any scan recorded the set cannot be known."""
    _one_set(fake)
    fake.add_movie(3, 0, "211672")
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert _movie_moves(fake) == [(3, EN_NAME)]
    tracker.close()


def test_misfiled_join_puts_back_the_plot_of_the_set_it_landed_in(
        tmp_path, kodi_stubs, fake, tmdb_api):
    _one_set(fake)
    fake.add_set(5, "Other", "Other plot")
    fake.add_movie(3, 0, "211672")
    fake.file_into = 5
    real = fake.update.side_effect

    def overwrite_plot(item_id, media_type, log_title="", **fields):
        done = real(item_id, media_type, log_title, **fields)
        if media_type is MOVIE and fields.get("set"):
            fake.sets[5]["plot"] = ""
        return done
    fake.update.side_effect = overwrite_plot
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    assert fake.sets[5]["plot"] == "Other plot"
    assert _set_write(fake, 5) == {"plot": "Other plot"}
    tracker.close()


def test_misfiled_creation_writes_no_further_movie_of_the_collection(
        tmp_path, kodi_stubs, fake, tmdb_api):
    fake.add_set(5, "Other")
    fake.add_movie(1, 0, "20352")
    fake.add_movie(2, 0, "93456")
    fake.file_into = 5
    tracker = _make_tracker(tmp_path)
    stats = _scan(tracker, _library())
    assert _movie_moves(fake) == [(1, NL_NAME), (1, "")]
    assert fake.movies[2]["setid"] == 0
    assert stats["joined"] == 0
    tracker.close()


def test_join_into_a_set_kodi_no_longer_lists_is_skipped(tmp_path, kodi_stubs, fake):
    tracker = _make_tracker(tmp_path)
    ctx = MagicMock(tracker=tracker)
    join = sets.Join(movieid=3, identity="tmdb:3", title="Film 3", collection_id="86066",
                     to_setid=42, file=LIB + "film3/film.mkv")
    done, stopped = sets._join_movies(ctx, [join], {}, frozenset(), {}, _library(),
                                      "2026-11-26", {}, lambda: True)
    assert (done, stopped) == ({}, False)
    fake.update.assert_not_called()
    tracker.close()


def test_movies_of_a_set_the_user_removed_stay_out(tmp_path, kodi_stubs, fake, tmdb_api):
    """Removing a set in Kodi leaves its movies in no set, as the same
    entries: each was taken out by the user."""
    _one_set(fake)
    tracker = _make_tracker(tmp_path)
    _scan(tracker, _library())
    del fake.sets[1]
    for movie in fake.movies.values():
        movie["setid"] = 0
    fake.update.reset_mock()
    _make_due(tracker)
    _scan(tracker, _library())
    assert _movie_moves(fake) == []
    assert fake.sets == {}
    tracker.close()
