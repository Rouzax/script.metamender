"""Tests for ui/details_window.py: what the details window shows per row."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from resources.lib.ui import details_window
from resources.lib.ui.details_model import DetailRow
from resources.lib.ui.details_window import (
    ROW_ACTION,
    ROW_ACTION_2,
    ROW_ACTION_3,
    UPDATE_NOW,
    details_properties,
    entry_properties,
    first_field_position,
    focus_after_action,
    focus_builtin,
    header_properties,
    list_entries,
    press_row_action,
    row_for_key,
    skip_heading,
)
from resources.lib.ui.theme import THEMES

GOLDEN_HOUR = THEMES[0]

_ROOT = Path(__file__).resolve().parent.parent
_PO = (_ROOT / "resources/language/resource.language.en_gb/strings.po").read_text()
_STRINGS = {
    int(k): v.replace('\\"', '"')
    for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', _PO)
}
_XML = _ROOT / "resources/skins/Default/1080i/script-metamender-details.xml"

PLOT = "Agenten Mardik en Shannon worden opgeroepen voor een melding op Amsterdam Centraal."


@pytest.fixture(autouse=True)
def strings(monkeypatch):
    monkeypatch.setattr(details_window, "lang", lambda i: _STRINGS.get(i, ""))


def _rows():
    """The mockup's list: Ids, three updated fields, two left, one waiting."""
    ids = DetailRow("ids", "Ids", "", "matched by number", "Ids",
                    [("TMDB", "4104123, matched by season and episode number"),
                     ("", "Ids MetaMender found stay in its own records.")])
    plot = DetailRow("plot", "Plot", "updated", "TMDB", "Plot", [
        ("", PLOT),
        ("From", "TMDB, in Dutch"),
        ("Replaced", "your scraper's value"),
        ("Last checked", "12 Nov 2026"),
        ("Next check", "19 Nov 2026"),
    ], ("restore",))
    rating = DetailRow("rating", "Rating", "updated", "IMDb", "Rating",
                       [("", "7.4 (1234 votes)")])
    runtime = DetailRow("runtime", "Runtime", "updated", "TMDB", "Runtime",
                        [("", "45 min")])
    title = DetailRow("title", "Title", "left", "scraper", "Title",
                      [("", "Amsterdam Centraal")])
    aired = DetailRow("firstaired", "Aired", "left", "locked", "Aired",
                      [("", "1 Nov 2026")], ("unlock",))
    director = DetailRow("director", "Director", "waiting", "15 Nov", "Director",
                         [("", "Empty")])
    return [ids, plot, rating, runtime, title, aired, director]


def test_list_has_ids_first_then_a_heading_per_group():
    entries = list_entries(_rows())
    assert [(e.label, e.heading) for e in entries] == [
        ("Ids", False),
        ("Updated by MetaMender", True), ("Plot", False), ("Rating", False),
        ("Runtime", False),
        ("Left as it is", True), ("Title", False), ("Aired", False),
        ("Waiting", True), ("Director", False),
    ]
    assert entries[2].label2 == "TMDB"
    assert entries[1].row is None and entries[2].row.key == "plot"


def test_an_empty_group_gets_no_heading():
    rows = [r for r in _rows() if r.group != "left"]
    labels = [e.label for e in list_entries(rows)]
    assert "Left as it is" not in labels


def test_focus_starts_on_the_first_field():
    entries = list_entries(_rows())
    assert first_field_position(entries) == 2
    assert first_field_position(list_entries(_rows()[:1])) == 0


def test_moving_onto_a_heading_steps_past_it():
    entries = list_entries(_rows())
    # Down from Runtime lands on "Left as it is": on to Title.
    assert skip_heading(entries, 5, 1) == 6
    # Up from Title lands on the heading: on to Runtime.
    assert skip_heading(entries, 5, -1) == 4
    # Up from Plot lands on the first heading: on to Ids.
    assert skip_heading(entries, 1, -1) == 0
    # A field stays where it is.
    assert skip_heading(entries, 3, 1) == 3


def test_skip_heading_turns_back_at_the_ends():
    entries = list_entries(_rows()[1:])  # no Ids: a heading comes first
    assert skip_heading(entries, 0, -1) == 1


def test_mockup_plot_row_properties():
    rows = _rows()
    props = details_properties(rows, 1)
    assert props["MM.RowTitle"] == "Plot"
    assert props["MM.RowValue"] == PLOT
    lines = props["MM.RowLines"].split("\n")
    assert len(lines) == 4
    assert "From" in lines[0] and lines[0].endswith("TMDB, in Dutch")
    assert lines[3].endswith("19 Nov 2026")
    assert props["MM.RowAction"] == "Restore original"


def test_unlock_row_offers_the_way_back_and_no_action_row_none():
    rows = _rows()
    assert details_properties(rows, 5)["MM.RowAction"] == "Let MetaMender update this again"
    assert details_properties(rows, 2)["MM.RowAction"] == ""


_PICKED = DetailRow("poster", "Poster", "left", "locked", "Poster",
                    [("", "Image from TMDB")], ("restore", "unlock", "choose"),
                    locked=True, image="https://image.tmdb.org/t/p/original/a.jpg")


def test_each_action_gets_a_button_in_order():
    props = details_properties([_PICKED], 0)
    assert props["MM.RowAction"] == "Restore original"
    assert props["MM.RowAction2"] == "Let MetaMender update this again"
    assert props["MM.RowAction3"] == "Choose image"
    assert props["MM.RowImage"] == "https://image.tmdb.org/t/p/original/a.jpg"
    plot = details_properties(_rows(), 1)
    assert plot["MM.RowAction"] == "Restore original"
    assert plot["MM.RowAction2"] == "" and plot["MM.RowAction3"] == ""
    assert plot["MM.RowImage"] == ""


class _Session:
    def __init__(self):
        self.calls = []

    def run_action(self, row, action):
        self.calls.append(("run", row.key, action))

    def choose_image(self, row):
        self.calls.append(("choose", row.key))


def test_each_button_runs_its_own_action():
    session = _Session()
    assert press_row_action(session, _PICKED, ROW_ACTION) == "restore"
    assert press_row_action(session, _PICKED, ROW_ACTION_2) == "unlock"
    assert press_row_action(session, _PICKED, ROW_ACTION_3) == "choose"
    assert session.calls == [("run", "poster", "restore"), ("run", "poster", "unlock"),
                             ("choose", "poster")]


def test_a_button_without_an_action_does_nothing():
    session = _Session()
    plot = _rows()[1]
    assert press_row_action(session, plot, ROW_ACTION_2) is None
    assert press_row_action(session, None, ROW_ACTION) is None
    assert session.calls == []


# The poster before a pick, and after it: the pick adds Restore and the
# unlock, so Choose image moves from the first button to the third.
_UNPICKED = DetailRow("poster", "Poster", "", "", "Poster", [], ("choose",))


def test_focus_follows_the_pressed_action_to_its_new_button():
    assert focus_after_action("poster", "choose", _PICKED) == ROW_ACTION_3
    assert focus_after_action("poster", "restore", _PICKED) == ROW_ACTION
    assert focus_after_action("poster", "choose", _UNPICKED) == ROW_ACTION


def test_focus_goes_to_update_now_when_the_action_is_gone():
    # Restore after a pick leaves only Choose image: Restore is gone.
    assert focus_after_action("poster", "restore", _UNPICKED) == UPDATE_NOW
    assert focus_after_action("poster", "unlock", _UNPICKED) == UPDATE_NOW


def test_row_for_key_reads_the_reloaded_rows():
    rows = _rows()
    assert row_for_key(rows, "plot") is rows[1]
    assert row_for_key(rows, "poster") is None


def test_focus_is_moved_by_a_queued_builtin():
    assert focus_builtin(ROW_ACTION_3) == "SetFocus(35)"
    assert focus_builtin(UPDATE_NOW) == "SetFocus(32)"


def test_focus_goes_to_update_now_when_the_row_is_not_the_pressed_one():
    # The reload selected another row (the pressed one is gone), or none.
    assert focus_after_action("fanart", "choose", _PICKED) == UPDATE_NOW
    assert focus_after_action("poster", "choose", None) == UPDATE_NOW


def test_ids_row_has_no_value_box_and_keeps_its_note():
    props = details_properties(_rows(), 0)
    assert props["MM.RowValue"] == ""
    lines = props["MM.RowLines"].split("\n")
    assert lines[-1] == "Ids MetaMender found stay in its own records."
    assert "TMDB" in lines[0]


def test_header_properties_carry_colours_and_labels():
    props = header_properties("Het gouden uur · Season 1, episode 1",
                              "Dutch folder · last looked at 12 Nov 2026")
    assert props["MM.Heading"] == "Het gouden uur · Season 1, episode 1"
    assert props["MM.Sub"] == "Dutch folder · last looked at 12 Nov 2026"
    assert props["MM.UpdateNow"] == "Update now"
    assert props["MM.Close"] == "Close"
    assert not set(GOLDEN_HOUR) & set(props)  # theme colours live on the Home window


def test_window_xml_parses_and_reads_every_property():
    xml = _XML.read_text()
    root = ET.fromstring(xml)
    ids = {c.get("id") for c in root.iter("control") if c.get("id")}
    assert {"50", "31", "34", "35", "32", "33"} <= ids
    keys = list(header_properties("h", "s")) + list(details_properties(_rows(), 1))
    assert {"MM.RowAction2", "MM.RowAction3", "MM.RowImage"} <= set(keys)
    for key in keys:
        assert "Window.Property(%s)" % key in xml, key
    assert "ListItem.Property(heading)" in xml


def _list_control():
    root = ET.fromstring(_XML.read_text())
    return next(c for c in root.iter("control") if c.get("id") == "50"), root


def test_headings_switch_by_visibility_in_one_layout():
    # Kodi 22 ignored layouts chosen by a condition, so each layout shows
    # the heading or the row parts by ListItem.Property(heading).
    lst, _ = _list_control()
    for tag in ("itemlayout", "focusedlayout"):
        layouts = lst.findall(tag)
        assert len(layouts) == 1 and layouts[0].get("condition") is None
        visible = [v.text for v in layouts[0].iter("visible")]
        assert any(v.startswith("!String.IsEmpty(ListItem.Property(heading))") for v in visible)
        assert any(v.startswith("String.IsEmpty(ListItem.Property(heading))") for v in visible)


def test_right_from_the_list_goes_to_the_action_button_when_there_is_one():
    lst, _ = _list_control()
    targets = {(e.get("condition") or ""): e.text for e in lst.findall("onright")}
    assert targets == {
        "!String.IsEmpty(Window.Property(MM.RowAction))": "31",
        "String.IsEmpty(Window.Property(MM.RowAction))": "32",
    }


def _control(root, control_id):
    return next(c for c in root.iter("control") if c.get("id") == control_id)


def test_row_action_buttons_follow_31_and_show_only_with_an_action():
    _, root = _list_control()
    buttons = _control(root, "9001")
    assert [c.get("id") for c in buttons.findall("control")] == ["31", "34", "35", "32", "33"]
    first = _control(root, "31")
    for control_id, prop in (("31", "MM.RowAction"), ("34", "MM.RowAction2"),
                             ("35", "MM.RowAction3")):
        button = _control(root, control_id)
        assert button.findtext("visible") == "!String.IsEmpty(Window.Property(%s))" % prop
        assert button.findtext("label") == "$INFO[Window.Property(%s)]" % prop
        for tag in ("texturenofocus", "texturefocus", "textcolor", "focusedcolor", "font"):
            assert ET.tostring(button.find(tag)) == ET.tostring(first.find(tag)), tag


def test_row_action_buttons_size_to_their_labels():
    """The unlock label is the longest; a button sized to its label fits it
    in any of the three places."""
    _, root = _list_control()
    for control_id in ("31", "34", "35"):
        button = _control(root, control_id)
        assert button.findtext("width") == "auto", control_id
        assert button.find("width").get("min"), control_id


def test_art_preview_shows_only_when_the_row_has_an_image():
    xml = _XML.read_text()
    root = ET.fromstring(xml)
    images = [c for c in root.iter("control") if c.get("type") == "image"
              and "MM.RowImage" in (c.findtext("texture") or "")]
    assert len(images) == 1
    assert images[0].findtext("visible") == "!String.IsEmpty(Window.Property(MM.RowImage))"


def test_only_a_locked_row_carries_the_padlock():
    rows = _rows()
    aired = next(r for r in rows if r.key == "firstaired")
    aired.locked = True
    entries = list_entries(rows)
    props = {e.row.key if e.row else e.label: entry_properties(e) for e in entries}
    assert props["firstaired"] == {"heading": "", "locked": "1"}
    assert props["title"] == {"heading": "", "locked": ""}
    heading = next(e for e in entries if e.heading)
    assert entry_properties(heading) == {"heading": "1", "locked": ""}


def test_padlock_shows_in_both_layouts_by_the_locked_property():
    lst, _ = _list_control()
    for tag in ("itemlayout", "focusedlayout"):
        layout = lst.find(tag)
        locks = [c for c in layout.iter("control") if c.get("type") == "image"
                 and "metamender/lock.png" in (c.findtext("texture") or "")]
        assert locks, tag
        assert all("ListItem.Property(locked)" in (c.findtext("visible") or "") for c in locks)
