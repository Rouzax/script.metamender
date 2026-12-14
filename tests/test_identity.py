"""Tests for stable tracker identity computation."""
from __future__ import annotations

from resources.lib.data.identity import compute_identity
from resources.lib.data.media_types import EPISODE, MOVIE, SEASON, SET, TVSHOW


# NB: items here carry `premiered`/`firstaired` (the date fields the scan
# requests), NOT a synthetic `year` key. Kodi does not return `year` unless
# asked and the scan never asks, so compute_identity derives the year from the
# date field. Feeding a `year` key here would mask that path.


def test_movie_prefers_tmdb_id():
    item = {"title": "Dune", "premiered": "2021-10-22", "uniqueid": {"tmdb": "438631", "imdb": "tt1160419"}}
    assert compute_identity(item, MOVIE) == "tmdb:438631"


def test_movie_falls_back_to_imdb_id():
    item = {"title": "Dune", "premiered": "2021-10-22", "uniqueid": {"imdb": "tt1160419"}}
    assert compute_identity(item, MOVIE) == "imdb:tt1160419"


def test_movie_falls_back_to_title_year():
    item = {"title": "Dune", "premiered": "1984-12-14", "uniqueid": {}}
    assert compute_identity(item, MOVIE) == "Dune (1984)"


def test_movie_remakes_get_distinct_identities():
    a = {"title": "Dune", "premiered": "1984-12-14", "uniqueid": {}}
    b = {"title": "Dune", "premiered": "2021-10-22", "uniqueid": {}}
    assert compute_identity(a, MOVIE) != compute_identity(b, MOVIE)


def test_movie_title_only_when_no_date():
    item = {"title": "Some Doc", "uniqueid": {}}
    assert compute_identity(item, MOVIE) == "Some Doc"


def test_movie_title_only_when_date_malformed():
    item = {"title": "Some Doc", "premiered": "", "uniqueid": {}}
    assert compute_identity(item, MOVIE) == "Some Doc"


def test_movie_accepts_themoviedb_alias():
    item = {"title": "X", "uniqueid": {"themoviedb": "99"}}
    assert compute_identity(item, MOVIE) == "tmdb:99"


def test_tvshow_uses_same_rules_as_movie():
    item = {"title": "Show", "premiered": "2020-01-01", "uniqueid": {"tmdb": "555"}}
    assert compute_identity(item, TVSHOW) == "tmdb:555"


def test_tvshow_falls_back_to_title_year_from_premiered():
    # The live bug: no external ID, year must come from `premiered`.
    item = {"title": "Bassie & Adriaan", "premiered": "1977-01-10", "uniqueid": {"unknown": "263272"}}
    assert compute_identity(item, TVSHOW) == "Bassie & Adriaan (1977)"


def test_episode_uses_show_key():
    item = {"show_key": "tmdb:1", "season": 1, "episode": 2}
    assert compute_identity(item, EPISODE) == "tmdb:1/S01E02"


def test_episode_without_show_key_has_no_identity():
    item = {"showtitle": "Avatar", "season": 1, "episode": 2}
    assert compute_identity(item, EPISODE) == ""


def test_episodes_of_same_titled_shows_differ():
    a = {"show_key": "tmdb:246", "showtitle": "Avatar", "season": 1, "episode": 1}
    b = {"show_key": "tvdb:99", "showtitle": "Avatar", "season": 1, "episode": 1}
    assert compute_identity(a, EPISODE) != compute_identity(b, EPISODE)


def test_episode_pads_numbers():
    item = {"show_key": "imdb:tt1", "season": 12, "episode": 3}
    assert compute_identity(item, EPISODE) == "imdb:tt1/S12E03"


def test_season_identity():
    item = {"season": 1, "showtitle": "Lost", "tvshowid": 7, "show_tmdb_id": "4607"}
    assert compute_identity(item, SEASON) == "tmdb:4607/S01"
    # Specials are season 0; a renamed show keeps its seasons' rows.
    assert compute_identity(dict(item, season=0, showtitle="LOST"), SEASON) == "tmdb:4607/S00"


def test_season_without_show_tmdb_id_has_no_identity():
    item = {"season": 1, "showtitle": "Lost", "tvshowid": 7}
    assert compute_identity(item, SEASON) == ""
    assert compute_identity(dict(item, show_tmdb_id=None), SEASON) == ""


def test_set_identity():
    assert compute_identity({"setid": 4, "collection_id": "86066"}, SET) == "collection:86066"
    assert compute_identity({"setid": 4, "collection_id": ""}, SET) == ""
    assert compute_identity({"setid": 4, "title": "Favourites"}, SET) == ""
