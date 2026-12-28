"""Tests for ui/details_model.py: what the details window says about an item."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from resources.lib.data.media_types import EPISODE, MOVIE, SEASON, SET, TVSHOW
from resources.lib.engine.protect import fingerprint
from resources.lib.ui import details_model
from resources.lib.ui.details_model import (
    ACTION_CHOOSE,
    ACTION_KEEP,
    ACTION_RESTORE,
    ACTION_UNLOCK,
    build_rows,
    header_line,
)

_ROOT = Path(__file__).resolve().parent.parent
_PO = (_ROOT / "resources/language/resource.language.en_gb/strings.po").read_text()
_STRINGS = {
    int(k): v.replace('\\"', '"')
    for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', _PO)
}

TODAY = "2026-11-12"
PLOT = "Agenten Mardik en Shannon worden opgeroepen voor een melding op Amsterdam Centraal."


@pytest.fixture(autouse=True)
def strings(monkeypatch):
    monkeypatch.setattr(details_model, "lang", lambda i: _STRINGS.get(i, ""))


def _fs(reason, *, source=None, count=1, next_retry=None, fetched="2026-11-12",
        written=None, fallback=0):
    return {
        "source": source, "fetch_count": count, "next_retry": next_retry,
        "fetched_at": fetched, "from_fallback": fallback, "written_value": written,
        "settings_fp": "fp", "last_reason": reason,
    }


def _episode():
    """The mockup's example: a new TVmaze episode matched by number."""
    item = {
        "title": "Amsterdam Centraal", "showtitle": "Het gouden uur",
        "season": 1, "episode": 1, "firstaired": "2026-11-01",
        "plot": PLOT, "rating": 7.4, "votes": 1234, "runtime": 2700,
        "director": [], "writer": ["Ilse Warringa"],
        "uniqueid": {"tvmaze": "2741234"},
    }
    item_row = {
        "tmdb_id": "4104123", "tvdb_id": "9297341", "imdb_id": "tt23020114",
        "tmdb_season": 1, "number_matched": 1, "orig_title": "Amsterdam Centraal",
        "orig_aired": "2026-11-01", "match_note": "", "ids_checked": TODAY,
        "kodi_id": 4, "last_seen": TODAY,
    }
    fs_map = {
        "plot": _fs("updated", source="tmdb", next_retry="2026-11-19",
                    written=fingerprint(PLOT)),
        "rating": _fs("updated", source="imdb", next_retry="2026-11-19",
                      written=json.dumps({"imdb": "x"})),
        "votes": _fs("updated", source="imdb", next_retry="2026-11-19",
                     written=json.dumps({"imdb": "x"})),
        "runtime": _fs("updated", source="tmdb", next_retry="2026-11-19",
                       written=fingerprint(2700)),
        "title": _fs("fill_only", next_retry="2026-11-19"),
        "firstaired": _fs("unchanged", source="tmdb", count=3),
        "director": _fs("nothing", next_retry="2026-11-15"),
    }
    keep = {
        "plot": {"original": "An English plot", "has_original": True,
                 "locked": False, "written_fp": fingerprint(PLOT)},
    }
    return item, item_row, fs_map, keep


def _rows(**kw):
    item, item_row, fs_map, keep = _episode()
    item.update(kw.pop("item", {}))
    item_row.update(kw.pop("item_row", {}))
    fs_map.update(kw.pop("fs_map", {}))
    keep.update(kw.pop("keep", {}))
    return build_rows(EPISODE, item, item_row, fs_map, keep, TODAY, language="Dutch", **kw)


def _by_key(rows):
    return {r.key: r for r in rows}


def test_rows_grouped_like_the_mockup():
    rows = _rows()
    assert rows[0].key == "ids" and rows[0].group == ""
    assert [(r.key, r.group) for r in rows[1:]] == [
        ("plot", "updated"), ("rating", "updated"), ("runtime", "updated"),
        ("firstaired", "left"), ("title", "left"),
        ("director", "waiting"), ("thumb", "waiting"), ("writer", "waiting"),
    ]
    hints = {r.key: r.hint for r in rows}
    assert hints["ids"] == "matched by number"
    assert hints["plot"] == "TMDB"
    assert hints["rating"] == "IMDb"
    assert hints["title"] == "scraper"
    assert hints["firstaired"] == "settled"
    assert hints["director"] == "15 Nov"
    assert hints["writer"] == "not checked"
    labels = {r.key: r.label for r in rows}
    assert labels["firstaired"] == "Aired" and labels["ids"] == "Ids"


def test_plot_story_lines():
    plot = _by_key(_rows())["plot"]
    assert plot.title == "Plot"
    assert plot.lines == [
        ("", PLOT),
        ("From", "TMDB, in Dutch"),
        ("Replaced", "your scraper's value"),
        ("Last checked", "12 Nov 2026"),
        ("Next check", "19 Nov 2026"),
    ]


def test_fallback_and_empty_original_and_unknown_original():
    rows = _by_key(_rows(
        fs_map={"plot": _fs("updated", source="tvdb", next_retry="2026-11-19",
                            written=fingerprint(PLOT), fallback=1)},
        keep={"plot": {"original": "", "has_original": True, "locked": False,
                       "written_fp": fingerprint(PLOT)}},
    ))
    lines = dict(rows["plot"].lines)
    assert lines["From"] == "TheTVDB, in the fallback language"
    assert lines["Replaced"] == "empty"
    runtime = dict(rows["runtime"].lines)
    assert runtime["Replaced"] == "updated before MetaMender kept the old value"
    assert runtime["From"] == "TMDB"
    assert runtime[""] == "45 min"


def test_nfo_field_says_it_is_only_filled_when_empty():
    """may_write fills an empty NFO field and updates MetaMender's own
    earlier value, so the text must not say "never"."""
    rows = _by_key(_rows(fs_map={"title": _fs("nfo", next_retry="2026-11-19")}))
    assert dict(rows["title"].lines)["Why"] == (
        "Your NFO file sets this field, so MetaMender only fills it when it is empty.")


def test_left_and_waiting_fields_say_why():
    rows = _by_key(_rows())
    title = dict(rows["title"].lines)
    # The kept value may be the user's own edit, so it is not called the
    # scraper's.
    assert title["Why"] == ("This folder has no language set, so MetaMender only "
                            "fills empty fields and keeps this value.")
    assert dict(rows["firstaired"].lines)["Next check"] == "settled, not checked again"
    director = dict(rows["director"].lines)
    assert director[""] == "Empty"
    assert "nothing" in director["Why"]
    assert director["Next check"] == "15 Nov 2026"


def test_settled_follows_the_maturity_model():
    """Content past the stability age is final whatever next_retry holds."""
    rows = _by_key(_rows(
        item={"firstaired": "2020-01-01"},
        fs_map={"title": _fs("unchanged", source="tmdb", next_retry="2026-12-01")},
    ))
    assert rows["title"].group == "left"
    assert rows["title"].hint == "settled"
    assert dict(rows["title"].lines)["Next check"] == "settled, not checked again"
    # a young field due now waits for the next scan
    young = _by_key(_rows(fs_map={"director": _fs("nothing", next_retry="2026-11-01")}))
    assert young["director"].hint == "next scan"


def test_field_sampled_while_young_is_due_after_the_stability_age():
    """The scan's settle-capture: last sampled when the episode was 100 days
    old, now past a year, so it is checked once more."""
    young = _fs("nothing", count=4, next_retry="2026-08-01", fetched="2025-11-09")
    rows = _by_key(_rows(item={"firstaired": "2025-08-01"}, fs_map={"director": young}))
    assert rows["director"].hint == "next scan"
    settled = dict(young, fetch_count=5, fetched_at="2026-08-02")
    rows = _by_key(_rows(item={"firstaired": "2025-08-01"}, fs_map={"director": settled}))
    assert rows["director"].hint == "settled"


def test_locked_field_offers_unlock_and_restorable_offers_restore():
    rows = _by_key(_rows(
        fs_map={"title": _fs("locked", count=0, fetched=None)},
        keep={"title": {"original": "Amsterdam Centraal", "has_original": True,
                        "locked": True, "written_fp": fingerprint("Het gouden uur")}},
    ))
    assert rows["title"].group == "left"
    assert rows["title"].actions == ("unlock",)
    assert rows["title"].hint == "locked"
    assert "locked" in dict(rows["title"].lines)["Why"]
    assert rows["plot"].actions == ("restore",)
    assert rows["runtime"].actions == ("keep",)  # no original kept
    assert rows["ids"].actions == ()


def test_ratings_never_offer_restore():
    rows = _rows(
        keep={"rating": {"original": 6.0, "has_original": True, "locked": True,
                         "written_fp": None}},
    )
    rating = _by_key(rows)["rating"]
    assert rating.actions == ()
    assert rating.group == "updated"
    assert "votes" not in _by_key(rows)
    assert dict(rating.lines)[""] == "7.4 (1234 votes)"
    assert dict(rating.lines)["From"] == "IMDb"


@pytest.mark.parametrize("votes, text", [(32893, "7.4 (32893 votes)"), (0, "7.4")])
def test_a_rating_shows_one_decimal(votes, text):
    """Kodi hands back its float32 rating, 7.4 read as 7.400000095367432."""
    rows = _rows(item={"rating": 7.400000095367432, "votes": votes})
    assert dict(_by_key(rows)["rating"].lines)[""] == text


def test_ids_lines_for_a_number_match():
    ids = _rows()[0]
    assert ids.title == "Ids"
    assert ids.lines == [
        ("TMDB", "4104123, matched by season and episode number"),
        ("TheTVDB", "9297341, matched by season and episode number"),
        ("IMDb", "tt23020114, from TMDB's id list"),
        ("", "Kodi has only a TVmaze id."),
        ("", "Ids MetaMender found stay in its own records."),
    ]


def test_ids_from_kodi_and_found_otherwise():
    item = {"title": "Heat", "premiered": "1995-12-15", "uniqueid": {"tmdb": "949"}}
    row = {"tmdb_id": "949", "imdb_id": "tt0113277", "tvdb_id": None, "number_matched": 0,
           "match_note": "", "last_seen": TODAY}
    ids = build_rows(MOVIE, item, row, {}, {}, TODAY)[0]
    assert ids.hint == "from Kodi"
    assert ids.lines[:2] == [("TMDB", "949, from Kodi"), ("IMDb", "tt0113277, from TMDB's id list")]


def test_rejected_match_lines():
    note = [
        {"site": "tmdb", "site_title": "Traveling Salesmen", "site_aired": "2007-01-11",
         "kodi_title": "Back from Vacation", "kodi_aired": "2007-01-04"},
        {"site": "conflict", "tmdb_id": "1", "tmdb_tvdb_id": "2", "tvdb_id": "3"},
    ]
    ids = _rows(item_row={"tmdb_id": None, "tvdb_id": None, "imdb_id": None,
                          "number_matched": 0, "match_note": json.dumps(note)})[0]
    assert ids.hint == "not matched"
    assert ("TMDB", '"Traveling Salesmen", aired 11 Jan 2007') in ids.lines
    assert ("Yours", '"Back from Vacation", aired 4 Jan 2007') in ids.lines
    why = [text for label, text in ids.lines if label == "Why"]
    assert why == ["The title and date did not agree, so nothing from TMDB was used."]
    assert any("different episodes" in text for _, text in ids.lines)


def test_rejected_match_hidden_once_the_episode_has_its_own_id():
    note = [{"site": "tvdb", "site_title": "A", "site_aired": "2007-01-11",
             "kodi_title": "B", "kodi_aired": "2007-01-04"}]
    ids = _rows(item={"uniqueid": {"tvdb": "555"}},
                item_row={"tmdb_id": None, "tvdb_id": "555", "imdb_id": None,
                          "number_matched": 0, "match_note": json.dumps(note)})[0]
    assert ("TheTVDB", "555, from Kodi") in ids.lines
    assert not any(label in ("Why", "Yours") for label, _ in ids.lines)


def test_never_checked_item():
    item = {"title": "New film", "premiered": "2026-11-01", "plot": "",
            "uniqueid": {"imdb": "tt9999999"}}
    rows = build_rows(MOVIE, item, None, {}, {}, TODAY)
    assert rows[0].key == "ids"
    assert rows[0].lines == [("IMDb", "tt9999999, from Kodi")]
    fields = rows[1:]
    assert fields and all(r.group == "waiting" for r in fields)
    assert all(r.hint == "not checked" for r in fields)
    assert all(
        dict(r.lines)["Why"] == "Not checked by MetaMender yet." for r in fields
    )
    assert all("restore" not in r.actions for r in rows)
    assert "votes" not in {r.key for r in rows}
    assert header_line(None, {}, "Dutch") == "Dutch folder · not checked by MetaMender yet"


def test_fields_limited_to_those_the_scan_manages():
    item, item_row, fs_map, keep = _episode()
    rows = build_rows(EPISODE, item, item_row, fs_map, keep, TODAY,
                      fields=["plot", "rating", "votes"])
    assert [r.key for r in rows] == ["ids", "plot", "rating"]


def test_header_line():
    _, item_row, fs_map, _ = _episode()
    assert header_line(item_row, fs_map, "Dutch") == "Dutch folder · last looked at 12 Nov 2026"
    assert header_line({"last_seen": None}, fs_map, "") == (
        "No folder language · last looked at 12 Nov 2026"
    )


def test_header_line_of_a_row_only_a_pick_made():
    """A row without a Kodi id was made by Choose image and no scan has met
    it: its last_seen is the pick's, not a look."""
    picked = {"kodi_id": None, "last_seen": TODAY}
    assert header_line(picked, {}, "") == "No folder language · not checked by MetaMender yet"
    assert header_line(dict(picked, kodi_id=7), {}, "") == (
        "No folder language · last looked at 12 Nov 2026")


def test_unlocked_field_is_due_at_the_next_scan():
    """After an unlock the last reason stays "locked" until the next scan,
    which checks the field again whatever its clock says."""
    unlocked = {"original": "Amsterdam Centraal", "has_original": True,
                "locked": False, "written_fp": None}
    for fs in (_fs("locked", count=2, next_retry="2026-11-19"), _fs("locked", count=2)):
        title = _by_key(_rows(fs_map={"title": fs}, keep={"title": unlocked}))["title"]
        assert title.group == "waiting"
        assert title.hint == "next scan"
        assert "restore" not in title.actions
        lines = dict(title.lines)
        assert lines["Next check"] == "at the next scan"
        assert lines["Why"] == (
            "You unlocked this field, so MetaMender checks it again at the next scan."
        )


def test_unlocked_wins_over_changed_after_a_restore():
    """Restore put the original back (not MetaMender's value), then Unlock:
    the row tells the unlock, not "changed since MetaMender's update"."""
    entry = {"original": "Old plot", "has_original": True, "locked": False,
             "written_fp": fingerprint(PLOT)}
    plot = _by_key(_rows(
        item={"plot": "Old plot"},
        fs_map={"plot": _fs("locked", source="tmdb", count=3, written=fingerprint(PLOT))},
        keep={"plot": entry},
    ))["plot"]
    assert plot.group == "waiting" and plot.hint == "next scan"
    lines = dict(plot.lines)
    assert lines["Next check"] == "at the next scan"
    assert "unlocked" in lines["Why"] and "Changed since" not in lines["Why"]


def test_partial_number_match_names_the_rejected_site():
    note = [{"site": "tmdb", "site_title": "Traveling Salesmen", "site_aired": "2007-01-11",
             "kodi_title": "Back from Vacation", "kodi_aired": "2007-01-04"}]
    ids = _rows(item_row={"tmdb_id": None, "tvdb_id": "9297341", "imdb_id": None,
                          "number_matched": 1, "match_note": json.dumps(note)})[0]
    assert ("TheTVDB", "9297341, matched by season and episode number") in ids.lines
    why = [text for label, text in ids.lines if label == "Why"]
    assert why == ["The title and date did not agree, so nothing from TMDB was used."]


def test_found_ids_line_does_not_promise_kodi_is_unchanged():
    ids = _rows()[0]
    assert ("", "Ids MetaMender found stay in its own records.") in ids.lines
    assert not any("not changed" in text for _, text in ids.lines)


def test_value_changed_since_metamenders_update_is_left_as_it_is():
    rows = _by_key(_rows(item={"plot": "Edited by hand"}))
    plot = rows["plot"]
    assert plot.group == "left"
    assert plot.hint == "changed"
    lines = dict(plot.lines)
    assert lines["Why"] == "Changed since MetaMender's update (your edit or a re-scrape)."
    assert "From" not in lines and "Replaced" not in lines
    assert "restore" not in plot.actions


def test_ids_say_how_a_number_match_found_them():
    note = [{"site": "tmdb", "matched": "date"}, {"site": "tvdb", "matched": "tmdb_list"}]
    ids = _rows(item_row={"match_note": json.dumps(note)})[0]
    assert ("TMDB", "4104123, matched by season and episode number (the dates agreed)") \
        in ids.lines
    assert ("TheTVDB", "9297341, from TMDB's id list") in ids.lines
    # A pass is not a rejection.
    assert not any(label in ("Why", "Yours") for label, _ in ids.lines)
    titles = _rows(item_row={"match_note": json.dumps(
        [{"site": "tvdb", "matched": "title"}])})[0]
    assert ("TheTVDB", "9297341, matched by season and episode number (the titles agreed)") \
        in titles.lines


def test_tvmaze_note_only_when_kodi_has_nothing_else():
    ids = _rows(item={"uniqueid": {"tvmaze": "1", "tvdb": "9297341"}})[0]
    assert ("", "Kodi has only a TVmaze id.") not in ids.lines
    ids = _rows(item={"uniqueid": {"tvmaze": "1", "imdb": ""}})[0]
    assert ("", "Kodi has only a TVmaze id.") in ids.lines


def test_settled_nothing_does_not_say_yet():
    director = _by_key(_rows(
        item={"firstaired": "2020-01-01"},
        fs_map={"director": _fs("nothing", next_retry="2026-12-01")},
    ))["director"]
    assert director.hint == "settled"
    assert dict(director.lines)["Why"] == (
        "The sites MetaMender asks had nothing for this field.")


def test_blank_written_by_an_unfilled_refill_is_not_metamenders():
    """A refill that found nothing records the blank as written, so it does
    not trigger again; the blank is still no value of MetaMender's."""
    blank = fingerprint("")
    rows = _by_key(_rows(
        item={"plot": ""},
        fs_map={"plot": _fs("nothing", source="tmdb", next_retry="2026-11-19",
                            written=blank)},
        keep={"plot": {"original": "Old", "has_original": True, "locked": False,
                       "written_fp": blank}},
    ))
    plot = rows["plot"]
    assert plot.group != "updated"
    assert "restore" not in plot.actions
    assert "From" not in dict(plot.lines)


def test_blanked_final_field_is_filled_again_at_the_next_scan():
    """Kodi lost a settled field's MetaMender value: the scan refills it."""
    plot = _by_key(_rows(
        item={"plot": "", "firstaired": "2020-01-01"},
        fs_map={"plot": _fs("updated", source="tmdb", written=fingerprint(PLOT))},
    ))["plot"]
    assert plot.group == "waiting" and plot.hint == "next scan"
    lines = dict(plot.lines)
    assert lines["Next check"] == "at the next scan"
    assert lines["Why"] == ("Kodi lost MetaMender's value (a refresh or a re-scrape), "
                            "so the next scan fills it again.")
    assert "restore" not in plot.actions


def test_unmanaged_field_promises_no_next_scan():
    """A field shown only for its lock (its group is switched off) is not
    checked at the next scan."""
    unlocked = {"original": "Amsterdam Centraal", "has_original": True,
                "locked": False, "written_fp": None}
    item, item_row, fs_map, keep = _episode()
    fs_map["title"] = _fs("locked", count=2, next_retry="2026-11-19")
    keep["title"] = unlocked
    rows = _by_key(build_rows(EPISODE, item, item_row, fs_map, keep, TODAY,
                              fields=["plot", "title"], managed=["plot"]))
    title = rows["title"]
    assert title.hint == "switched off"
    lines = dict(title.lines)
    assert lines["Next check"] == "not while this field is switched off in the settings"
    assert lines["Why"] == ("You unlocked this field; MetaMender checks it again once "
                            "the field is switched on in the settings.")
    assert dict(rows["plot"].lines)["Next check"] == "19 Nov 2026"


def test_dates_and_separator_come_from_the_strings():
    assert details_model.long_date("2026-11-12") == "12 Nov 2026"
    assert details_model.long_date("2007-01-04") == "4 Jan 2007"
    assert details_model.long_date("soon") == "soon"
    assert details_model._short_date("2026-12-05") == "5 Dec"
    for code in range(32610, 32625):
        assert _STRINGS.get(code), code


def test_refilled_placeholder_is_not_metamenders():
    """The scan refills a placeholder like an empty value; a refill that
    found nothing records the placeholder as written. It is no value of
    MetaMender's: not updated, no Restore."""
    held = fingerprint("Episode 5")
    title = _by_key(_rows(
        item={"title": "Episode 5"},
        fs_map={"title": _fs("nothing", source="tmdb", next_retry="2026-11-19",
                             written=held)},
        keep={"title": {"original": "Episode 5", "has_original": True,
                        "locked": False, "written_fp": held}},
    ))["title"]
    assert title.group != "updated"
    assert "restore" not in title.actions
    # The placeholder is the scraper's, not TMDB's.
    assert dict(title.lines)["From"] == "your scraper"
    assert title.hint != "changed"


def test_unmanaged_certification_without_a_country_says_so():
    item = {"title": "Heat", "premiered": "1995-12-15", "mpaa": "NL:12",
            "uniqueid": {"tmdb": "949"}}
    fs_map = {"mpaa": _fs("locked", count=2, next_retry="2026-11-19")}
    keep = {"mpaa": {"original": "", "has_original": True, "locked": False,
                     "written_fp": None}}
    rows = _by_key(build_rows(MOVIE, item, None, fs_map, keep, TODAY,
                              fields=["mpaa", "plot"], managed=["plot"],
                              cert_country_missing=True))
    mpaa = rows["mpaa"]
    lines = dict(mpaa.lines)
    assert lines["Next check"] == "not while no age rating country is set up"
    assert mpaa.hint == "no country"
    assert lines["Why"] == ("You unlocked this field; MetaMender checks it again once "
                            "an age rating country is set up.")


def test_a_lockable_field_offers_keep_this_value():
    """Any managed field that is not locked and has no Restore can be kept
    as it is; a restorable one offers Restore (which locks too), a locked
    one the unlock, a rating nothing."""
    rows = _by_key(_rows())
    assert rows["title"].actions == ("keep",)
    assert rows["director"].actions == ("keep",)
    assert rows["plot"].actions == ("restore",)
    assert rows["rating"].actions == ()
    locked = _by_key(_rows(keep={"title": {"locked": True}}))
    assert locked["title"].actions == ("unlock",)



_POSTER = "https://image.tmdb.org/t/p/original/a.jpg"


def _keep(original, written, locked):
    return {"original": original, "has_original": True, "locked": locked,
            "written_fp": fingerprint(written)}


def test_locked_restorable_offers_restore_and_unlock():
    rows = _by_key(_rows(keep={"plot": _keep("An English plot", PLOT, True)}))
    assert rows["plot"].actions == (ACTION_RESTORE, ACTION_UNLOCK)


def test_locked_not_restorable_offers_unlock():
    # Kodi no longer holds MetaMender's value, so there is nothing to restore.
    rows = _by_key(_rows(keep={"plot": _keep("An English plot", "another plot", True)}))
    assert rows["plot"].actions == (ACTION_UNLOCK,)


def test_picked_art_row_actions():
    keep = {"poster": _keep("https://example.org/old.jpg", _POSTER, True)}
    row = _art_rows({"poster": _POSTER}, fs={"source": "tmdb:user"}, keep=keep,
                    media_type=MOVIE, field="poster")
    assert row.actions == (ACTION_RESTORE, ACTION_UNLOCK, ACTION_CHOOSE)


def test_unlocked_restorable_unchanged():
    keep = {"poster": _keep("https://example.org/old.jpg", _POSTER, False)}
    row = _art_rows({"poster": _POSTER}, keep=keep, media_type=MOVIE, field="poster")
    assert row.actions == (ACTION_RESTORE, ACTION_CHOOSE)
    assert _by_key(_rows())["plot"].actions == (ACTION_RESTORE,)


def test_thumb_has_no_choose():
    row = _art_rows({"thumb": _POSTER})
    assert row.actions == (ACTION_KEEP,)
    assert row.image == ""


def test_second_entry_rows_have_no_actions():
    item = {"title": "T", "poster": _POSTER, "fanart": _POSTER}
    rows = build_rows(MOVIE, item, {}, {}, {}, TODAY, fields=["poster", "fanart", "plot"],
                      entry="second")
    assert [r.actions for r in rows] == [()] * len(rows)
    assert rows[0].lines[0] == ("", _STRINGS[32789])


def test_undecided_entry_rows_have_no_actions():
    item = {"title": "T", "poster": _POSTER, "fanart": _POSTER}
    rows = build_rows(MOVIE, item, {}, {}, {}, TODAY, fields=["poster", "fanart", "plot"],
                      entry="undecided")
    assert [r.actions for r in rows] == [()] * len(rows)
    assert rows[0].lines[0] == ("", _STRINGS[32825])


def test_an_unknown_entry_state_strips_the_actions():
    """Only the item's own rows offer actions: a state build_rows does not
    know fails closed, as if Kodi could not say whose the rows are."""
    item = {"title": "T", "poster": _POSTER, "fanart": _POSTER}
    rows = build_rows(MOVIE, item, {}, {}, {}, TODAY, fields=["poster", "fanart", "plot"],
                      entry="third")
    assert [r.actions for r in rows] == [()] * len(rows)
    assert rows[0].lines[0] == ("", _STRINGS[32825])


def test_chosen_by_you_label():
    row = _art_rows({"fanart": "https://assets.fanart.tv/fanart/x.jpg"},
                    fs={"source": "fanart:user"}, media_type=MOVIE, field="fanart")
    assert dict(row.lines)["From"] == "fanart.tv (chosen by you)"
    assert row.hint == "fanart.tv"
    # Checked before the English last resort label.
    assert details_model._from_text("poster", "tmdb:user", {"from_fallback": 1},
                                    "Dutch") == "TMDB (chosen by you)"


def test_details_source_of_textless_key_art():
    row = _art_rows({"keyart": "https://image.tmdb.org/t/p/original/k.jpg"},
                    fs={"source": "tmdb:textless"}, media_type=MOVIE, field="keyart")
    assert dict(row.lines)["From"] == "TMDB"


def test_art_row_carries_image():
    row = _art_rows({"poster": _POSTER}, media_type=MOVIE, field="poster")
    assert row.image == _POSTER
    empty = _art_rows({"poster": ""}, media_type=MOVIE, field="poster")
    assert empty.image == ""
    assert _by_key(_rows())["plot"].image == ""


def test_a_field_the_scan_does_not_manage_offers_no_keep():
    rows = _by_key(_rows(managed=["plot", "rating", "votes", "runtime", "firstaired",
                                  "title", "writer"]))
    assert rows["director"].actions == ()


def test_only_a_locked_field_row_is_marked_locked():
    rows = _by_key(_rows(keep={"title": {"locked": True}}))
    assert rows["title"].locked is True
    assert rows["plot"].locked is False and rows["ids"].locked is False


def _cert_from(source, fallback):
    item = {"title": "Heat", "premiered": "1995-12-15", "mpaa": "AU:MA 15+",
            "uniqueid": {"tmdb": "949"}}
    fs_map = {"mpaa": _fs("updated", source=source, written=fingerprint("AU:MA 15+"),
                          fallback=fallback, next_retry="2026-12-12")}
    rows = _by_key(build_rows(MOVIE, item, None, fs_map, {}, TODAY, fields=["mpaa"]))
    return dict(rows["mpaa"].lines)["From"]


def test_a_converted_age_rating_says_so():
    assert _cert_from("tmdb-gb", 1) == "TMDB (GB), converted"
    assert _cert_from("fsk", 1) == "FSK, converted"
    assert _cert_from("tmdb", 0) == "TMDB"
    assert _cert_from("bbfc", 0) == "BBFC"


def _art_rows(item=None, fs=None, keep=None, media_type=EPISODE, field="thumb"):
    item = dict({"title": "T", "showtitle": "S", "season": 1, "episode": 1}, **(item or {}))
    fs_map = {field: _fs("updated", source="tmdb", written=fingerprint(item.get(field, "")))}
    fs_map[field].update(fs or {})
    return _by_key(build_rows(media_type, item, {}, fs_map, keep or {}, TODAY,
                              language="Dutch", fields=[field]))[field]


@pytest.mark.parametrize("url, text", [
    ("", "No image"),
    ("image://video@smb%3a%2f%2fnas%2fe.mkv", "Frame grab from the video"),
    ("https://thetvdb.com/banners/episodes/1/", "Broken link"),
    ("https://image.tmdb.org/t/p/original/a.jpg", "Image from TMDB"),
    ("https://assets.fanart.tv/fanart/x.jpg", "Image from fanart.tv"),
    ("https://example.org/a.jpg", "Image from another website"),
    ("/media/poster.jpg", "Local image file"),
])
def test_art_value_text_never_shows_url(url, text):
    row = _art_rows({"thumb": url})
    assert row.label == "Episode thumb"
    assert row.lines[0] == ("", text)
    assert all("http" not in t and "/media" not in t for _l, t in row.lines)


def test_poster_label():
    row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                    media_type=MOVIE, field="poster")
    assert row.label == "Poster"


@pytest.mark.parametrize("original, text", [
    ("", "empty"),
    ("image://video@smb%3a%2f%2fnas%2fe.mkv", "was a frame grab"),
    ("https://thetvdb.com/banners/episodes/1/", "was a broken link"),
    ("https://example.org/old.jpg", "your scraper's value"),
    ("smb://nas/movies/poster.jpg", "was a local file that no longer exists"),
    ("image://smb%3a%2f%2fnas%2fposter.jpg/", "was a local file that no longer exists"),
])
def test_art_replaced_text_frame_grab(original, text):
    keep = {"thumb": {"original": original, "has_original": True, "locked": False,
                      "written_fp": None}}
    row = _art_rows({"thumb": "https://image.tmdb.org/t/p/original/a.jpg"}, keep=keep)
    assert dict(row.lines)["Replaced"] == text


def test_poster_from_text_has_language():
    row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                    media_type=MOVIE, field="poster")
    assert dict(row.lines)["From"] == "TMDB, in Dutch"
    row = _art_rows({"poster": "https://assets.fanart.tv/x.jpg"},
                    fs={"source": "fanart"}, media_type=MOVIE, field="poster")
    assert dict(row.lines)["From"] == "fanart.tv, in Dutch"
    # An episode thumb has no language.
    row = _art_rows({"thumb": "https://image.tmdb.org/t/p/original/a.jpg"})
    assert dict(row.lines)["From"] == "TMDB"


def test_poster_from_text_says_without_text_for_a_textless_poster():
    for source, name in (("tmdb:textless", "TMDB"), ("fanart:textless", "fanart.tv")):
        row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                        fs={"source": source, "from_fallback": 1},
                        media_type=MOVIE, field="poster")
        assert dict(row.lines)["From"] == name + ", without text"
    row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                    fs={"from_fallback": 1}, media_type=MOVIE, field="poster")
    assert dict(row.lines)["From"] == "TMDB, in the fallback language"


def test_details_source_english():
    fs = {"source": "tmdb:english", "from_fallback": 1}
    assert details_model._from_text("poster", "tmdb:english", fs, "Dutch") == (
        "TMDB, in English as a last resort")
    row = _art_rows({"poster": "https://assets.fanart.tv/x.jpg"},
                    fs={"source": "fanart:english", "from_fallback": 1},
                    media_type=MOVIE, field="poster")
    assert dict(row.lines)["From"] == "fanart.tv, in English as a last resort"


@pytest.mark.parametrize("reason, text", [
    ("local_art", "Local image file, left as it is"),
    ("other_art", "Image from another source, left as it is"),
    ("changed_outside", "Changed outside MetaMender, left as it is"),
])
def test_why_changed_outside(reason, text):
    keep = {"thumb": {"locked": reason == "changed_outside"}}
    row = _art_rows({"thumb": "/media/x.jpg"}, keep=keep,
                    fs={"last_reason": reason, "source": None, "written_value": None})
    assert dict(row.lines)["Why"] == text
    assert row.group == "left"


def test_season_ids_show_each_id_once_when_the_row_holds_them():
    item = {"season": 2, "showtitle": "S", "show_tmdb_id": "250000", "poster": ""}
    row = {"tmdb_id": "250000", "tvdb_id": "9001", "last_seen": TODAY}
    ids = build_rows(SEASON, item, row, {}, {}, TODAY, fields=["poster"])[0]
    assert ids.lines == [("TMDB", "250000"), ("TheTVDB", "9001")]


@pytest.mark.parametrize("field, label", [
    ("fanart", "Fanart"), ("clearlogo", "Clear logo"), ("keyart", "Key art"),
    ("landscape", "Landscape"), ("banner", "Banner"), ("discart", "Disc art"),
    ("clearart", "Clear art"), ("characterart", "Character art"),
])
def test_details_labels_for_new_art(field, label):
    media_type = TVSHOW if field == "characterart" else MOVIE
    row = _art_rows({field: "https://assets.fanart.tv/x.png"}, fs={"source": "fanart"},
                    media_type=media_type, field=field)
    assert row.label == label


def test_details_source_of_new_art():
    url = "https://image.tmdb.org/t/p/original/a.jpg"
    row = _art_rows({"clearlogo": url}, media_type=MOVIE, field="clearlogo")
    assert dict(row.lines)["From"] == "TMDB, in Dutch"
    row = _art_rows({"fanart": url}, fs={"source": "tmdb:textless"},
                    media_type=MOVIE, field="fanart")
    assert dict(row.lines)["From"] == "TMDB, without text"
    # Fanart with text is a step after the textless one, whatever its
    # language, so Details does not name one.
    row = _art_rows({"fanart": url}, fs={"from_fallback": 1}, media_type=MOVIE, field="fanart")
    assert dict(row.lines)["From"] == "TMDB"
    # Key art never has text.
    row = _art_rows({"keyart": url}, fs={"source": "tmdb"}, media_type=MOVIE, field="keyart")
    assert dict(row.lines)["From"] == "TMDB"


def test_replaced_text_for_local_original():
    """A missing local original offers no Restore; Keep this value stays."""
    keep = {"poster": {"original": "smb://nas/movies/poster.jpg", "has_original": True,
                       "locked": False, "written_fp": None}}
    row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                    keep=keep, media_type=MOVIE, field="poster")
    assert dict(row.lines)["Replaced"] == "was a local file that no longer exists"
    assert row.actions == (ACTION_KEEP, ACTION_CHOOSE)
    keep["poster"]["original"] = "https://example.org/old.jpg"
    row = _art_rows({"poster": "https://image.tmdb.org/t/p/original/a.jpg"},
                    keep=keep, media_type=MOVIE, field="poster")
    assert row.actions == (ACTION_RESTORE, ACTION_CHOOSE)


# ---------------------------------------------------------------------------
# Movie sets and set moves on the Ids row
# ---------------------------------------------------------------------------


def _set_ids(**item):
    base = {"setid": 40, "title": "Heat Collection", "plot": "", "poster": ""}
    base.update(item)
    rows = build_rows(SET, base, {"tmdb_id": "1001"}, {}, {}, TODAY)
    return rows[0]


@pytest.mark.parametrize("reason, name, text", [
    ("tie_library", "", "Left alone: its movies are split evenly between libraries"),
    ("no_members", "", "Left alone: none of its movies is in an included library"),
    ("off", "Films", "Left alone: Movie sets is not ticked for Films"),
    ("no_collection", "", "Left alone: TMDB has no collection for its movies"),
    ("no_majority", "", "Left alone: no TMDB collection holds more than half of its movies"),
    ("duplicate", "Heat Collection",
     "Merged into Heat Collection: Kodi removes this set at its next library clean"),
    ("shared", "Heat Collection",
     "Left alone: the set Heat Collection already follows this TMDB collection"),
])
def test_set_ids_row_says_why_a_set_is_left_alone(reason, name, text):
    ids = _set_ids(set_reason=reason, set_reason_name=name)
    assert ("", text) in ids.lines


@pytest.mark.parametrize("reason", ["no_collection", "no_majority"])
def test_set_ids_row_says_when_tmdb_was_not_asked_about_every_movie(reason):
    ids = _set_ids(set_reason=reason, set_unasked=True)
    assert ("", ("Left alone for now: MetaMender has not yet asked TMDB about all of "
                 "its movies")) in ids.lines
    assert not any("has no collection" in text or "no TMDB collection holds" in text
                   for _key, text in ids.lines)


def test_movie_ids_row_says_a_readded_movie_is_no_longer_moved():
    item = {"movieid": 7, "title": "Heat", "plot": "", "poster": "",
            "set_move": {"user": True, "readded": True, "set": "Favourites"}}
    rows = build_rows(MOVIE, item, {"tmdb_id": "949"}, {}, {}, TODAY)
    ids = next(r for r in rows if r.key == "ids")
    assert ("", "Left in the set Favourites: MetaMender no longer moves this movie") in ids.lines


def test_set_ids_row_names_its_collection_and_lists_moves():
    ids = _set_ids(collection_id="1001", set_moves=[
        {"title": "Heat", "from_name": "Heat Collectie", "moved_on": "2026-11-10"},
    ])
    assert ids.lines[0] == ("TMDB collection", "1001")
    assert ("", "Heat: moved here from Heat Collectie on 10 Nov 2026") in ids.lines
    # A set's collection is not one of the movie ids MetaMender found.
    assert not any(label == "TMDB" for label, _ in ids.lines)


def test_set_ids_row_falls_back_to_the_stored_collection():
    assert _set_ids().lines[0] == ("TMDB collection", "1001")


def test_movie_ids_row_shows_its_move():
    item = {"title": "Heat", "uniqueid": {"tmdb": "949"}}
    move = {"user": False, "set": "Heat Collection", "from_name": "Heat Collectie",
            "moved_on": "2026-11-10"}
    ids = build_rows(MOVIE, dict(item, set_move=move), None, {}, {}, TODAY)[0]
    assert ("", "Moved by MetaMender from the set Heat Collectie on 10 Nov 2026") in ids.lines
    ids = build_rows(MOVIE, dict(item, set_move=dict(move, user=True, set="Favourites")),
                     None, {}, {}, TODAY)[0]
    assert ("", "Left in the set Favourites: you moved it there") in ids.lines


def test_set_ids_row_lists_a_movie_added_to_it():
    # A join has no set it came from: the line says added, not moved.
    ids = _set_ids(collection_id="1001", set_moves=[
        {"title": "Heat", "from_name": "", "moved_on": "2026-11-10"},
    ])
    assert ("", "Heat: added here on 10 Nov 2026") in ids.lines
    assert not any("moved here" in text for _, text in ids.lines)


def test_movie_ids_row_shows_it_was_added_to_its_set():
    item = {"title": "Heat", "uniqueid": {"tmdb": "949"}}
    move = {"user": False, "set": "Heat Collection", "from_name": "", "moved_on": "2026-11-10"}
    ids = build_rows(MOVIE, dict(item, set_move=move), None, {}, {}, TODAY)[0]
    assert ("", "Added to this set by MetaMender on 10 Nov 2026") in ids.lines
    assert not any("from the set" in text for _, text in ids.lines)


def test_set_name_kept_for_the_set_information_folder():
    item = {"setid": 40, "title": "Heat Collection", "plot": "", "poster": ""}
    fs_map = {"title": _fs("set_folder", next_retry="2026-11-19")}
    title = _by_key(build_rows(SET, item, {"tmdb_id": "1001"}, fs_map, {}, TODAY))["title"]
    assert title.group == "left"
    assert dict(title.lines)["Why"] == "Named after your movie set information folder"
    assert title.hint == "set folder"


def test_set_name_from_the_folder_keeps_its_hint_once_settled():
    # An old set whose folder name was sampled once is FINAL; the hint still
    # says where the name came from.
    item = {"setid": 40, "title": "Heat Collection", "plot": "", "poster": "",
            "premiered": "1995-12-15"}
    fs_map = {"title": _fs("set_folder")}
    title = _by_key(build_rows(SET, item, {"tmdb_id": "1001"}, fs_map, {}, TODAY))["title"]
    assert title.group == "left"
    assert title.hint == "set folder"


def test_runtime_kodi_takes_from_the_file():
    # Kodi shows the file's 57 minutes over the 45 MetaMender wrote: the row
    # says what Kodi shows and that MetaMender leaves it.
    runtime = _by_key(_rows(item={"file_runtime": 3424}))["runtime"]
    assert runtime.group == "left"
    assert runtime.hint == "video file"
    lines = dict(runtime.lines)
    assert lines[""] == "57 min"
    assert lines["Why"] == (
        "Kodi shows the length of the video file itself, so MetaMender leaves the runtime alone.")
    assert "Next check" not in lines and "From" not in lines
    assert runtime.actions == ()


def test_runtime_from_file_reason_without_a_file_length():
    # Recorded by a scan, but the file is not read now (moved, not probed
    # again): the reason still explains why nothing was written.
    runtime = _by_key(_rows(item={"runtime": 3360}, fs_map={
        "runtime": _fs("from_file", source="tmdb", next_retry="2026-11-19")}))["runtime"]
    assert runtime.group == "left"
    assert dict(runtime.lines)["Why"].startswith("Kodi shows the length of the video file")


def test_runtime_without_a_file_length_is_an_ordinary_row():
    runtime = _by_key(_rows(item={"file_runtime": None}))["runtime"]
    assert runtime.group == "updated" and runtime.hint == "TMDB"


def _show_plot(age_date=None, next_retry=None, count=4, premiered="2010-01-01"):
    item = {"title": "Show", "premiered": premiered, "plot": PLOT}
    if age_date is not None:
        item["age_date"] = age_date
    fs_map = {"plot": _fs("unchanged", source="tmdb", count=count, next_retry=next_retry)}
    return _by_key(build_rows(TVSHOW, item, {"kodi_id": 5}, fs_map, {}, TODAY,
                              fields=["plot"]))["plot"]


def test_running_show_field_without_a_next_date_is_due_as_the_scan_makes_it():
    """An old show with a recent episode is young: a field left without a
    next sample date is due at the next scan (maturity.apply_running_show)."""
    plot = _show_plot(age_date="2026-11-01")
    assert plot.hint != "settled"
    assert dict(plot.lines)["Next check"] == "at the next scan"


def test_running_show_field_with_a_next_date_waits_for_it():
    plot = _show_plot(age_date="2026-11-01", next_retry="2026-12-01")
    assert plot.hint != "settled"
    assert dict(plot.lines)["Next check"] == "1 Dec 2026"


def test_show_without_an_age_date_ages_from_its_first_air_date():
    plot = _show_plot()
    assert plot.hint == "settled"
    assert dict(plot.lines)["Next check"] == "settled, not checked again"


def test_running_show_rule_is_for_shows_only():
    """A movie young by its own date with no next sample date is not made
    due: only a show keeps being sampled while it airs."""
    item = {"title": "Heat", "premiered": "2026-11-01", "plot": PLOT,
            "age_date": "2026-11-01"}
    fs_map = {"plot": _fs("unchanged", source="tmdb", count=4, next_retry=None)}
    plot = _by_key(build_rows(MOVIE, item, {"kodi_id": 7}, fs_map, {}, TODAY,
                              fields=["plot"]))["plot"]
    assert dict(plot.lines)["Next check"] != "at the next scan"
