"""The Choose image picker's view (ui/artpicker_model): its groups follow the
scan's language steps, and its "MetaMender's pick" marker is the scan's own
pick on the same inputs."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest

from resources.lib.data.media_types import MOVIE, SEASON, SET, TVSHOW, MediaType
from resources.lib.engine import artsources
from resources.lib.engine.art import GATE_CHANGED, GATE_LOCAL, Poster, image_key
from resources.lib.engine.artpick import (
    GATE_PROTECTED,
    SlotInputs,
    choose_art,
    season_tie_break_for,
)
from resources.lib.engine.breaker import CircuitBreaker
from resources.lib.engine.chain import TRANSIENT
from resources.lib.engine.fetch import _Primary
from resources.lib.engine.ids import _Ids
from resources.lib.engine.scanctx import _Pacer, _ScanCtx
from resources.lib.providers import fanart
from resources.lib.service.artfetch import (
    SITE_DOWN,
    SITE_KEY,
    SITE_NO_KEY,
    SITE_NONE,
    SITE_OK,
    Candidates,
    SiteAnswer,
)
from resources.lib.ui import artpicker_model
from resources.lib.ui.artpicker_model import (
    MESSAGE_FETCH_FAILED,
    MESSAGE_NO_IDS,
    MESSAGE_NO_IMAGES,
    MESSAGE_NO_TMDB_KEY,
    MESSAGE_TMDB_KEY,
    PickerInputs,
    PickerView,
    build_picker,
    language_label,
)

_STRINGS = {
    32573: "{} ({} votes)",
    32624: "{} · {}",
    32719: "Poster",
    32744: "Fanart",
    32794: "Without text",
    32795: "Other",
    32814: "{} images from {}",
    32816: "Likes: {}",
}
_NAMES = {"nl": "Dutch", "en": "English", "de": "German"}

# Notes and reasons (strings 32804 to 32813).
_NOTE_TMDB_KEY = "#32804"
_NOTE_NO_TMDB_KEY = "#32346"
_NOTE_FANART_DOWN = "#32806"
_NOTE_TMDB_DOWN = "#32807"
_NOTE_TEXTLESS_ONLY = "#32808"


def _lang(string_id: int) -> str:
    return _STRINGS.get(string_id, "#{}".format(string_id))


def _language_name(code: str) -> str:
    return _NAMES.get(code, "")


def test_the_strings_used_here_are_the_shipped_ones():
    """The expectations below follow the shipped wording."""
    po = (Path(__file__).resolve().parent.parent
          / "resources/language/resource.language.en_gb/strings.po").read_text(encoding="utf-8")
    shipped = {int(k): v for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', po)}
    assert {k: shipped.get(k) for k in _STRINGS} == _STRINGS


def _tmdb_url(name: str, size: str = "original") -> str:
    return "https://image.tmdb.org/t/p/{}/{}.jpg".format(size, name)


def _fanart_url(name: str, kind: str = "movieposter") -> str:
    return "https://assets.fanart.tv/fanart/movies/1/{}/{}.jpg".format(kind, name)


def _tmdb(name: str, lang: Optional[str], avg: float = 7.0, votes: int = 20) -> Poster:
    return Poster(_tmdb_url(name), "tmdb", lang, (avg, votes))


def _fanart(name: str, lang: Optional[str], likes: int = 3, sd: bool = False,
            kind: str = "movieposter") -> Poster:
    return Poster(_fanart_url(name, kind), "fanart", lang, (likes,), sd)


def _ok(record: Any) -> SiteAnswer:
    return SiteAnswer(SITE_OK, record)


_NOT_ASKED = SiteAnswer(SITE_NONE, None)
_DOWN = SiteAnswer(SITE_DOWN, None)

TMDB_RECORD = {
    "posters": [_tmdb("p_nl", "nl"), _tmdb("p_none", None), _tmdb("p_en", "en")],
    "backdrops": [_tmdb("b_none", None), _tmdb("b_nl", "nl"), _tmdb("b_en", "en")],
    "logos": [],
}
FANART_RECORD = {
    "poster": [_fanart("f_nl", "nl"), _fanart("f_none", None, likes=5)],
    "fanart": [_fanart("f_bg", None, kind="moviebackground")],
    "banner": [_fanart("f_banner", "nl", kind="moviebanner")],
    "clearlogo": [],
}
_TMDB_OK = _ok(TMDB_RECORD)
_FANART_OK = _ok(FANART_RECORD)


def _inputs(
    field: str = "poster",
    tmdb: SiteAnswer = _TMDB_OK,
    fanart_answer: SiteAnswer = _FANART_OK,
    *,
    art_source: str = "tmdb",
    folder: str = "nl-NL",
    fallback: str = "",
    kodi_value: str = "",
    english: bool = False,
    locked: bool = False,
    verdict: Optional[str] = None,
    nfo_unknown: bool = False,
    unmanaged: bool = False,
    no_ids: bool = False,
    season: Optional[int] = None,
    media_type: Optional[str] = None,
    tie_break: Any = None,
) -> PickerInputs:
    slot = SlotInputs(field, art_source, folder, fallback, kodi_value, english, tie_break)
    return PickerInputs(
        field=field, title="The Matrix", slot=slot,
        candidates=Candidates(tmdb, fanart_answer, False), kodi_value=kodi_value,
        locked=locked, verdict=verdict, nfo_unknown=nfo_unknown, no_ids=no_ids,
        season=season, media_type=media_type or ("season" if season is not None else "movie"),
        unmanaged=unmanaged,
    )


def _view(inputs: PickerInputs) -> PickerView:
    view = build_picker(inputs, _lang, _language_name)
    assert isinstance(view, PickerView), view
    return view


def _rows(view: PickerView) -> list:
    return [row for group in view.groups for row in group.rows]


def _marked(view: PickerView) -> list[str]:
    return [row.url for row in _rows(view) if row.pick]


def test_groups_follow_tiers_poster():
    view = _view(_inputs())

    assert [g.label for g in view.groups] == ["Dutch", "Without text", "English"]
    assert [g.code for g in view.groups] == ["nl", None, "en"]


def test_groups_textless_first_for_fanart():
    view = _view(_inputs("fanart"))

    assert [g.label for g in view.groups] == ["Without text", "Dutch", "English"]


@pytest.mark.parametrize("folder,fallback,english,codes", [
    ("en-US", "", False, ["en", None]),
    ("nl-NL", "en-US", False, ["nl", "en", None]),
    ("nl-NL", "", True, ["nl", None, "en"]),
])
def test_one_english_group(folder, fallback, english, codes):
    view = _view(_inputs(folder=folder, fallback=fallback, english=english))

    assert [g.code for g in view.groups] == codes


def test_keyart_textless_only():
    view = _view(_inputs("keyart"))

    assert [g.code for g in view.groups] == [None]
    assert {row.url for row in _rows(view)} == {_tmdb_url("p_none"), _fanart_url("f_none")}
    assert _NOTE_TEXTLESS_ONLY in view.notes


def test_foreign_fanart_dropped():
    record = {"poster": [_fanart("f_de", "de", likes=9), _fanart("f_nl", "nl")]}
    view = _view(_inputs(fanart_answer=_ok(record)))

    urls = [row.url for row in _rows(view)]
    assert _fanart_url("f_de") not in urls
    assert _fanart_url("f_nl") in urls


def test_empty_groups_dropped():
    record = {"posters": [_tmdb("p_nl", "nl")]}
    view = _view(_inputs(tmdb=_ok(record), fanart_answer=_ok({"poster": []})))

    assert [g.code for g in view.groups] == ["nl"]


def test_providers_in_tier_order_and_ranked():
    record = {"posters": [_tmdb("low", "nl", avg=5.0, votes=50), _tmdb("high", "nl", avg=8.0, votes=50)]}
    answer = {"poster": [_fanart("f1", "nl", likes=1), _fanart("f9", "nl", likes=9)]}

    tmdb_first = _view(_inputs(tmdb=_ok(record), fanart_answer=_ok(answer)))
    fanart_first = _view(_inputs(tmdb=_ok(record), fanart_answer=_ok(answer), art_source="fanart"))

    assert [r.url for r in tmdb_first.groups[0].rows] == [
        _tmdb_url("high"), _tmdb_url("low"), _fanart_url("f9"), _fanart_url("f1")]
    assert [r.url for r in fanart_first.groups[0].rows] == [
        _fanart_url("f9"), _fanart_url("f1"), _tmdb_url("high"), _tmdb_url("low")]


@pytest.mark.parametrize("code,label", [
    ("nl", "Dutch"),
    ("NL", "Other"),
    ("nld", "Other"),
    ("[COLOR red]nl[/COLOR]", "Other"),
    ("xx", "Other"),
    (None, "Without text"),
])
def test_lang_label(code, label):
    assert language_label(code, _lang, _language_name) == label


def test_row_label_uses_kodi_name():
    view = _view(_inputs())

    assert {r.lang_label for r in view.groups[0].rows} == {"Dutch"}


def test_score_and_size():
    record = {"posters": [_tmdb("p_nl", "nl", avg=7.25, votes=31)]}
    answer = {"poster": [_fanart("hd", "nl", likes=4), _fanart("sd", "nl", likes=2, sd=True)]}
    rows = {r.url: r for r in _rows(_view(_inputs(tmdb=_ok(record), fanart_answer=_ok(answer))))}

    assert (rows[_tmdb_url("p_nl")].score, rows[_tmdb_url("p_nl")].size) == ("7.2 (31 votes)", "")
    assert (rows[_fanart_url("hd")].score, rows[_fanart_url("hd")].size) == ("Likes: 4", "HD")
    assert rows[_fanart_url("sd")].size == "SD"


def test_now_matches_other_size_and_wrapped():
    record = {"posters": [Poster(_tmdb_url("a"), "tmdb", "nl", (7.0, 20)), _tmdb("b", "nl")]}
    kodi_value = "image://https%3a%2f%2fimage.tmdb.org%2ft%2fp%2fw500%2fa.jpg/"
    view = _view(_inputs(tmdb=_ok(record), kodi_value=kodi_value))

    assert [r.url for r in _rows(view) if r.now] == [_tmdb_url("a")]


def test_tiles_small_preview_original():
    rows = {r.provider: r for r in _rows(_view(_inputs()))}

    assert "/w342/" in rows["tmdb"].tile and "/original/" in rows["tmdb"].url
    assert "/preview/" in rows["fanart"].tile and "/fanart/" in rows["fanart"].url


@pytest.mark.parametrize("field,wide", [
    ("poster", False), ("keyart", False), ("fanart", True), ("banner", True),
    ("landscape", True), ("clearlogo", True),
])
def test_wide(field, wide):
    record = {"posters": [_tmdb("p", None)], "backdrops": [_tmdb("b", None)],
              "logos": [_tmdb("l", None)]}
    answer = {key: [_fanart(key, None)] for key in ("poster", "fanart", "banner", "landscape", "clearlogo")}

    assert _view(_inputs(field, _ok(record), _ok(answer))).wide is wide


def test_heading_and_sub():
    view = _view(_inputs())

    assert view.heading == "Poster · The Matrix"
    assert view.sub == "5 images from TMDB, fanart.tv"


@pytest.mark.parametrize("tmdb, fanart_answer, sub", [
    (_DOWN, _FANART_OK, "2 images from fanart.tv"),
    (SiteAnswer(SITE_KEY, None), _FANART_OK, "2 images from fanart.tv"),
    (SiteAnswer(SITE_NO_KEY, None), _FANART_OK, "2 images from fanart.tv"),
    (_TMDB_OK, _DOWN, "3 images from TMDB"),
])
def test_sub_names_only_the_site_that_answered(tmdb, fanart_answer, sub):
    """One site failed and the other answered: the count and the site
    named are the answering site's, and the failed one has its note."""
    view = _view(_inputs("poster", tmdb, fanart_answer))

    assert view.sub == sub
    assert view.notes


# Season art: fanart.tv's answer for the show, TMDB's season posters.
def _uniq_url(name: str, seconds: int) -> str:
    return "https://assets.fanart.tv/fanart/tv/1/seasonposter/{}-{:08x}00000.jpg".format(
        name, seconds)


_SEASON_A = Poster(_uniq_url("a", 0x60000000), "fanart", "nl", (3,))
_SEASON_B = Poster(_uniq_url("b", 0x65000000), "fanart", "nl", (3,))
_SEASON_ONE = Poster(_uniq_url("one", 0x65000100), "fanart", "nl", (1,))
_SHOW_ANSWER = {"show": {"poster": []}, "seasons": {1: [_SEASON_ONE], 2: [_SEASON_A, _SEASON_B]}}

_SHOW_COPY = _tmdb_url("show_copy")


def _case_english(english: bool) -> tuple[PickerInputs, dict, Any, Optional[str]]:
    record = {"posters": [_tmdb("p_en", "en")]}
    inputs = _inputs(tmdb=_ok(record), fanart_answer=_ok({"poster": []}),
                     folder="de-DE", english=english)
    return inputs, record, list, _tmdb_url("p_en") if english else None


def _case_show_copy() -> tuple[PickerInputs, dict, Any, Optional[str]]:
    # The show copy was dropped by the fetch layer, though it is in Kodi.
    record = {"posters": [_tmdb("season_own", "nl", avg=5.0, votes=3)]}
    inputs = _inputs(tmdb=_ok(record), fanart_answer=_ok({"show": {}, "seasons": {}}),
                     kodi_value=_SHOW_COPY, season=1)
    return inputs, record, list, _tmdb_url("season_own")


def _case_tie_break() -> tuple[PickerInputs, dict, Any, Optional[str]]:
    record: dict = {"posters": []}
    tie_break = season_tie_break_for(_SHOW_ANSWER, 2, [1, 2])
    inputs = _inputs(tmdb=SiteAnswer(SITE_NONE, record), fanart_answer=_ok(_SHOW_ANSWER),
                     art_source="fanart", season=2, tie_break=tie_break)
    return inputs, record, lambda: _SHOW_ANSWER["seasons"][2], _SEASON_B.url


def _case_switch_margin() -> tuple[PickerInputs, dict, Any, Optional[str]]:
    record = {"posters": [_tmdb("best", "nl", avg=7.5, votes=100),
                          _tmdb("held", "nl", avg=7.45, votes=100)]}
    current = "image://https%3a%2f%2fimage.tmdb.org%2ft%2fp%2fw500%2fheld.jpg/"
    inputs = _inputs(tmdb=_ok(record), fanart_answer=_ok({"poster": []}), kodi_value=current)
    return inputs, record, list, _tmdb_url("held")


@pytest.mark.parametrize("case", [
    lambda: _case_english(True),
    lambda: _case_english(False),
    _case_show_copy,
    _case_tie_break,
    _case_switch_margin,
], ids=["english_allowed", "english_not_allowed", "show_copy", "tie_break", "switch_margin"])
def test_pick_marker_equals_resolve_art(case):
    inputs, record, fanart_images, expected = case()

    view = _view(inputs)

    # choose_art is the scan's own pick (tests/test_artpick.py holds it to
    # resolve_art); here it gets exactly what the scan would pass.
    scan_pick = choose_art(inputs.slot, record, fanart_images)
    scan_keys = [image_key(scan_pick.url)] if scan_pick else []
    assert scan_keys == ([image_key(expected)] if expected else [])
    assert [image_key(url) for url in _marked(view)] == scan_keys
    assert _SHOW_COPY not in [r.url for r in _rows(view)]


def test_tie_break_changes_the_pick():
    inputs, _record, _images, _expected = _case_tie_break()

    view = _view(inputs._replace(slot=inputs.slot._replace(tie_break=None)))

    assert _marked(view) == [_SEASON_A.url]


def _transient_choose(slot: SlotInputs, record: Any, _fanart: Any) -> Any:
    return choose_art(slot, record, lambda: TRANSIENT)


@pytest.mark.parametrize("kwargs,transient,note", [
    ({"tmdb": _DOWN}, False, _NOTE_TMDB_DOWN),
    ({"fanart_answer": _DOWN}, False, _NOTE_FANART_DOWN),
    ({"tmdb": SiteAnswer(SITE_KEY, None)}, False, _NOTE_TMDB_KEY),
    ({"tmdb": SiteAnswer(SITE_NO_KEY, None)}, False, _NOTE_NO_TMDB_KEY),
    ({}, True, _NOTE_FANART_DOWN),
    ({"verdict": GATE_CHANGED}, False, "#32810"),
    ({"verdict": GATE_LOCAL}, False, "#32811"),
    ({"verdict": GATE_PROTECTED}, False, "#32812"),
    ({"nfo_unknown": True}, False, "#32813"),
    ({"locked": True}, False, "#32809"),
    ({"unmanaged": True}, False, "#32817"),
], ids=["tmdb_down", "fanart_down", "tmdb_key", "no_tmdb_key", "transient", "changed", "local",
        "protected", "nfo_unknown", "locked", "unmanaged"])
def test_no_marker_reasons(kwargs, transient, note):
    # The fanart.tv poster wins on both sites' answers, so it depends on
    # fanart.tv answering.
    answer = {"poster": [_fanart("f_nl", "nl", likes=9)]}
    base = {"fanart_answer": _ok(answer), "art_source": "fanart"}
    base.update(kwargs)
    inputs = _inputs(**base)
    assert _marked(_view(_inputs(fanart_answer=_ok(answer), art_source="fanart")))

    if transient:
        with patch.object(artpicker_model, "choose_art", _transient_choose):
            view = _view(inputs)
    else:
        view = _view(inputs)

    assert _marked(view) == []
    assert note in view.notes


def test_unmanaged_slot_never_asks_for_a_pick():
    with patch.object(artpicker_model, "choose_art") as choose:
        view = _view(_inputs(unmanaged=True))
    choose.assert_not_called()
    assert _marked(view) == [] and view.notes == ["#32817"]
    assert view.groups


@pytest.mark.parametrize("kwargs", [
    {"verdict": GATE_CHANGED}, {"locked": True}, {"nfo_unknown": True},
    {"fanart_answer": _DOWN},
])
def test_no_pick_computed_when_left_alone(kwargs):
    def refuse(*_args: Any) -> Any:
        raise AssertionError("choose_art called")

    with patch.object(artpicker_model, "choose_art", refuse):
        _view(_inputs(**kwargs))


def test_fanart_callable_reads_the_slot_type():
    calls: list[Any] = []

    def spy(slot: SlotInputs, record: Any, fanart_images: Any) -> Any:
        calls.append(fanart_images())
        return None

    with patch.object(artpicker_model, "choose_art", spy):
        _view(_inputs("keyart"))
        _view(_inputs(tmdb=_ok({"posters": []}), fanart_answer=_ok(_SHOW_ANSWER), season=2))
        _view(_inputs("banner", _NOT_ASKED, _ok({"show": FANART_RECORD, "seasons": {}}),
                      media_type="tvshow"))

    assert calls == [FANART_RECORD["poster"], [_SEASON_A, _SEASON_B], FANART_RECORD["banner"]]


@pytest.mark.parametrize("inputs,message", [
    (_inputs(no_ids=True, tmdb=_NOT_ASKED, fanart_answer=_NOT_ASKED), MESSAGE_NO_IDS),
    (_inputs("banner", _NOT_ASKED, _DOWN), MESSAGE_FETCH_FAILED),
    (_inputs("clearlogo", SiteAnswer(SITE_NONE, {"logos": []}), _DOWN), MESSAGE_FETCH_FAILED),
    (_inputs(tmdb=_DOWN, fanart_answer=_DOWN), MESSAGE_FETCH_FAILED),
    (_inputs("clearlogo", SiteAnswer(SITE_NONE, {"logos": []}),
             SiteAnswer(SITE_NONE, {"clearlogo": []})), MESSAGE_NO_IMAGES),
    (_inputs(tmdb=SiteAnswer(SITE_KEY, None), fanart_answer=SiteAnswer(SITE_NONE, None)),
     MESSAGE_TMDB_KEY),
    (_inputs(tmdb=SiteAnswer(SITE_NO_KEY, None), fanart_answer=SiteAnswer(SITE_NONE, None)),
     MESSAGE_NO_TMDB_KEY),
], ids=["no_ids", "banner_fanart_down", "clearlogo_one_down", "both_down", "both_empty",
        "tmdb_key", "no_tmdb_key"])
def test_messages(inputs, message):
    assert build_picker(inputs, _lang, _language_name) == message


def test_message_ids():
    assert (MESSAGE_FETCH_FAILED, MESSAGE_NO_IMAGES, MESSAGE_TMDB_KEY, MESSAGE_NO_IDS,
            MESSAGE_NO_TMDB_KEY) == (32802, 32803, 32804, 32805, 32346)


def test_no_tmdb_key_lists_fanart_with_note():
    view = _view(_inputs(tmdb=SiteAnswer(SITE_NO_KEY, None)))

    assert {r.provider for r in _rows(view)} == {"fanart"}
    assert view.notes == [_NOTE_NO_TMDB_KEY]


def test_fanart_down_lists_tmdb_with_note():
    view = _view(_inputs(fanart_answer=_DOWN))

    assert {r.provider for r in _rows(view)} == {"tmdb"}
    assert _NOTE_FANART_DOWN in view.notes


def test_tmdb_key_lists_fanart_with_note():
    view = _view(_inputs(tmdb=SiteAnswer(SITE_KEY, None)))

    assert {r.provider for r in _rows(view)} == {"fanart"}
    assert _NOTE_TMDB_KEY in view.notes


def test_season_tmdb_serves_posters_only():
    # A season's fanart is fanart.tv's alone: TMDB being down does not
    # leave the list incomplete.
    answer = {"show": {}, "seasons": {}}
    assert build_picker(
        _inputs("fanart", _DOWN, SiteAnswer(SITE_NONE, answer), season=1),
        _lang, _language_name,
    ) == MESSAGE_NO_IMAGES


def _scan_ctx(media_type: MediaType, answer: Any) -> _ScanCtx:
    return _ScanCtx(
        media_type=media_type, tracker=MagicMock(), breaker=CircuitBreaker(),
        pacer=_Pacer(0.0), tmdb_api_key="k", enabled_fields=frozenset({"poster"}),
        show_id_map={}, show_tvdb_map={}, checked_shows=frozenset(), season_cache={},
        tvdb_cache={}, logged_once=set(), counts={}, schedule=(7,), rating_pref=0,
        text_order=0, fallback_order=0, imdb_ready=True, art_source="tmdb",
        # Cached under every key the scan asks with, so no request is made.
        fanart_cache={("movie", "603"): answer, ("collection", "603"): answer,
                      ("tv", "81189"): answer},
    )


_SHOW_ART = {"show": FANART_RECORD, "seasons": _SHOW_ANSWER["seasons"]}


@pytest.mark.parametrize("media_type,field,answer,season", [
    (MOVIE, "poster", FANART_RECORD, None),
    (MOVIE, "keyart", FANART_RECORD, None),
    (MOVIE, "banner", FANART_RECORD, None),
    (SET, "poster", FANART_RECORD, None),
    (TVSHOW, "banner", _SHOW_ART, None),
    (TVSHOW, "keyart", _SHOW_ART, None),
    (SEASON, "poster", _SHOW_ART, 2),
], ids=["movie", "movie_keyart", "movie_banner", "set", "show", "show_keyart", "season"])
def test_model_reads_fanart_answer_as_the_scan_does(media_type, field, answer, season):
    item: dict[str, Any] = {"season": season} if season is not None else {}
    scan_images = artsources._fanart_images(
        _scan_ctx(media_type, answer), item, _Primary(None, "603", None, None, False),
        _Ids("603", None, "81189", False), "tmdb:603", field,
    )
    seen: list[Any] = []

    def spy(slot: SlotInputs, record: Any, fanart_images: Any) -> Any:
        seen.append(fanart_images())
        return None

    with patch.object(artpicker_model, "choose_art", spy):
        build_picker(
            _inputs(field, _NOT_ASKED, _ok(answer), season=season, media_type=media_type.name),
            _lang, _language_name,
        )

    assert scan_images
    assert seen == [scan_images]


def test_dropped_off_host_image_not_listed():
    on_host = _fanart_url("good")
    body = {"movieposter": [
        {"id": "1", "url": on_host, "lang": "nl", "likes": "1"},
        {"id": "2", "url": "https://evil.example/x.jpg", "lang": "nl", "likes": "9"},
        {"id": "3", "url": "smb://nas/x.jpg", "lang": "nl", "likes": "9"},
    ]}
    with patch("resources.lib.providers.fanart.provider_get", return_value=body):
        answer = fanart.fetch_movie_art(1, None, "pk", "")

    view = _view(_inputs(tmdb=_NOT_ASKED, fanart_answer=_ok(answer)))

    assert [r.url for r in _rows(view)] == [on_host]
