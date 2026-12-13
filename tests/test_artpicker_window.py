"""Tests for ui/artpicker_window.py: what the Choose image picker shows and
what its buttons do."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from resources.lib.ui import artpicker_window
from resources.lib.ui.artpicker_model import PickerGroup, PickerRow, PickerView
from resources.lib.ui.artpicker_window import (
    CLOSE,
    CLOSE_WINDOW,
    ROW_LIST,
    USE,
    PickerChoice,
    entry_properties,
    first_row_position,
    picker_entries,
    window_properties,
)
from resources.lib.ui.details_window import skip_heading

_ROOT = Path(__file__).resolve().parent.parent
_PO = (_ROOT / "resources/language/resource.language.en_gb/strings.po").read_text()
_STRINGS = {
    int(k): v.replace('\\"', '"')
    for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', _PO)
}
_XML = _ROOT / "resources/skins/Default/1080i/script-metamender-artpicker.xml"

TMDB_URL = "https://image.tmdb.org/t/p/original/a.jpg"
FANART_URL = "https://assets.fanart.tv/fanart/movies/862/movieposter/b.jpg"


@pytest.fixture(autouse=True)
def strings(monkeypatch):
    monkeypatch.setattr(artpicker_window, "lang", lambda i: _STRINGS.get(i, ""))


def _row(url=TMDB_URL, provider="tmdb", now=False, pick=False, lang_label="Without text"):
    tile = url.replace("original", "w342")
    return PickerRow(url, tile, provider, None, lang_label, "5.8 (14 votes)",
                     "" if provider == "tmdb" else "HD", now, pick)


def _view(wide=False):
    textless = PickerGroup(None, "Without text", [
        _row(pick=True), _row(FANART_URL, "fanart")])
    english = PickerGroup("en", "English", [
        _row(TMDB_URL.replace("a.jpg", "c.jpg"), now=True, lang_label="English")])
    return PickerView("Poster · Toy Story Collectie", "3 images from TMDB, fanart.tv",
                      ["fanart.tv could not be reached: only TMDB's images are listed."],
                      [textless, english], wide)


def test_entries_put_a_heading_before_each_group():
    entries = picker_entries(_view())
    assert [e.heading for e in entries] == [True, False, False, True, False]
    assert [e.label for e in entries] == ["Without text", "TMDB", "fanart.tv", "English", "TMDB"]
    assert entries[1].label2 == "5.8 (14 votes)"
    assert entries[0].row is None and entries[2].row.provider == "fanart"


def test_navigation_skips_the_headings():
    entries = picker_entries(_view())
    assert first_row_position(entries) == 1
    assert skip_heading(entries, 3, 1) == 4
    assert skip_heading(entries, 3, -1) == 2
    assert skip_heading(entries, 0, -1) == 1


def test_row_properties_carry_the_preview_and_details():
    entries = picker_entries(_view())
    props = entry_properties(entries[2])
    assert props["MM.Preview"] == FANART_URL
    assert props["MM.Source"] == "fanart.tv"
    assert props["MM.Lang"] == "Without text"
    assert props["MM.Score"] == "5.8 (14 votes)"
    assert props["MM.Size"] == "HD"
    assert props["heading"] == ""
    heading = entry_properties(entries[0])
    assert heading["heading"] == "1" and heading["MM.Preview"] == ""


def test_markers_only_on_their_rows():
    entries = picker_entries(_view())
    picks = [entry_properties(e)["MM.Pick"] for e in entries]
    assert picks == ["", "MetaMender's pick", "", "", ""]
    nows = [entry_properties(e)["MM.Now"] for e in entries]
    assert nows == ["", "", "", "", "Now"]


def test_markers_share_one_line_without_a_dangling_separator():
    """The list rows and the wide preview show both markers on one line:
    a lone marker has no separator before it."""
    both = picker_entries(PickerView("h", "s", [], [PickerGroup(None, "Without text", [
        _row(now=True, pick=True), _row(FANART_URL, "fanart", pick=True),
        _row(TMDB_URL.replace("a.jpg", "c.jpg"), now=True), _row(FANART_URL, "fanart"),
    ])], False))
    assert [entry_properties(e)["MM.Markers"] for e in both] == [
        "", "Now · MetaMender's pick", "MetaMender's pick", "Now", ""]


def test_window_properties():
    props = window_properties(_view())
    assert props["MM.Heading"] == "Poster · Toy Story Collectie"
    assert props["MM.Sub"] == "3 images from TMDB, fanart.tv"
    assert props["MM.Notes"] == "fanart.tv could not be reached: only TMDB's images are listed."
    assert props["MM.Wide"] == ""
    assert props["MM.Use"] == "Use this image"
    assert props["MM.Close"] == "Close"
    assert window_properties(_view(wide=True))["MM.Wide"] == "true"


def test_a_list_click_moves_focus_to_use():
    choice = PickerChoice(picker_entries(_view()))
    assert choice.on_click(ROW_LIST, 2) == USE
    assert choice.chosen is None
    assert choice.on_click(ROW_LIST, 0) is None


def test_use_returns_the_selected_row():
    entries = picker_entries(_view())
    choice = PickerChoice(entries)
    assert choice.on_click(USE, 2) == CLOSE_WINDOW
    assert choice.chosen == entries[2].row


def test_use_on_a_heading_does_nothing():
    choice = PickerChoice(picker_entries(_view()))
    assert choice.on_click(USE, 3) is None
    assert choice.chosen is None


def test_close_and_back_return_none():
    choice = PickerChoice(picker_entries(_view()))
    assert choice.on_click(CLOSE, 2) == CLOSE_WINDOW
    assert choice.chosen is None
    choice.on_click(USE, 2)
    choice.on_back()
    assert choice.chosen is None


def test_show_returns_none_when_nothing_was_chosen(monkeypatch):
    monkeypatch.setattr(artpicker_window, "publish_theme", lambda: None)
    assert artpicker_window.show_picker_window(_view()) is None


def test_window_xml_parses_and_reads_every_property():
    xml = _XML.read_text()
    root = ET.fromstring(xml)
    ids = {c.get("id") for c in root.iter("control") if c.get("id")}
    assert {str(ROW_LIST), str(USE), str(CLOSE)} <= ids
    for key in window_properties(_view()):
        assert "Window.Property(%s)" % key in xml, key
    for key in entry_properties(picker_entries(_view())[1]):
        assert "ListItem.Property(%s)" % key in xml, key
    assert "ListItem.Art(thumb)" in xml
    assert "Window(Home).Property(MetaMender.Accent)" in xml


def test_note_lines_counts_the_notes():
    view = _view()
    assert window_properties(view)["MM.NoteLines"] == "1"
    assert window_properties(view._replace(notes=["a", "b", "c"]))["MM.NoteLines"] == "3"
    assert window_properties(view._replace(notes=[]))["MM.NoteLines"] == ""


# A font10 line of the notes is about 32 pixels high.
_NOTE_LINE = 32


def _box(control):
    return {k: int(control.findtext(k) or 0) for k in ("left", "top", "width", "height")}


def _shift(control, lines):
    """The vertical slide of the control's Conditional animation for this
    many note lines, 0 without one."""
    for anim in control.findall("animation"):
        if anim.text == "Conditional" and anim.get("effect") == "slide" and (
                anim.get("condition", "").endswith(",{})".format(lines))):
            return int(anim.get("end").split(",")[1])
    return 0


def _shown(control, lines):
    cond = control.findtext("visible") or ""
    if not cond:
        return True
    shown_for = {n for n in (2, 3) if "MM.NoteLines),{})".format(n) in cond}
    if cond.startswith("String.IsEqual"):
        return lines in shown_for
    return lines not in shown_for


@pytest.mark.parametrize("lines", [0, 1, 2, 3])
def test_every_note_fits_above_the_divider(lines):
    """Each note is one line; the list, preview and buttons move down by a
    line for each note past the first, the panel grows to hold them and the
    dialog stays centred, so with one note or none the window is as
    before."""
    root = ET.fromstring(_XML.read_text())
    dialog = root.find("controls/control[@type='group']")
    panels = [c for c in dialog.findall("control[@type='image']")
              if c.findtext("texture") == "metamender/panel.png" and _shown(c, lines)]
    frames = [c for c in dialog.findall("control[@type='image']")
              if c.findtext("texture") == "metamender/frame.png" and _shown(c, lines)]
    assert len(panels) == 1 and len(frames) == 1
    height = _box(panels[0])["height"]
    assert _box(frames[0])["height"] == height
    notes = next(c for c in dialog.iter("control")
                 if "MM.Notes" in (c.findtext("label") or ""))
    body = next(c for c in dialog.findall("control[@type='group']")
                if c.find("control[@id='50']") is not None)
    divider = next(c for c in body.findall("control[@type='image']")
                   if c.findtext("texture") == "metamender/divider.png")
    buttons = body.find("control[@id='9001']")
    extra = max(lines - 1, 0) * _shift(body, 2)

    assert _shift(body, 2) >= _NOTE_LINE
    assert _shift(body, lines) == extra
    assert height == 880 + extra
    assert _shift(dialog, lines) == -extra // 2
    top = _box(dialog)["top"] + _shift(dialog, lines)
    assert top >= 0 and top + height <= 1080
    note_bottom = _box(notes)["top"] + max(lines, 1) * _NOTE_LINE
    assert note_bottom <= _box(notes)["top"] + _box(notes)["height"]
    # The gap above the divider is at least the one a single note has.
    assert _box(divider)["top"] + extra - note_bottom >= (
        _box(divider)["top"] - _box(notes)["top"] - _NOTE_LINE)
    assert _box(buttons)["top"] + _box(buttons)["height"] + extra <= height - 40
