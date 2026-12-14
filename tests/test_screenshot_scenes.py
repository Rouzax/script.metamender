"""Every window has a screenshot scene, every scene has a committed screenshot,
and the demo data builds the rows the scenes focus.

The capture itself needs a running Kodi (docker/scripts/screenshots.py);
these checks keep a new window or a new scene from landing without one.
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from resources.lib.ui.artpicker_window import picker_entries

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ROOT / "resources" / "skins" / "Default" / "1080i"
HELPER = ROOT / "docker" / "scripts" / "screenshot_helper"
RUNNER = ROOT / "docker" / "scripts" / "screenshots.py"
SCENES = json.loads((HELPER / "scenes.json").read_text(encoding="utf-8"))
SHOTS = ROOT / "docs" / "screenshots"

GROUPS = {"setup", "update-now", "attention", "details", "library", "help"}
KINDS = {"help", "setup", "details", "attention", "progress", "corner-bar", "context",
         "artpicker"}


def test_every_window_has_a_scene():
    """A window shown only over another (the picker over setup) is the
    scene's active window; the shot is cropped to the one beneath."""
    windows = {path.name for path in WINDOWS.glob("*.xml")}
    assert windows
    shown = {scene["window"] for scene in SCENES.values()}
    shown |= {scene["active"] for scene in SCENES.values() if scene.get("active")}
    assert windows <= shown


def test_every_scene_names_a_shipped_window_or_a_native_one():
    for name, scene in SCENES.items():
        if scene["window"] == "native":
            # Kodi's own dialog: the runner needs its window name and a crop.
            assert scene.get("active") and scene.get("crop"), name
        else:
            assert (WINDOWS / scene["window"]).is_file(), name


def test_every_scene_has_a_known_group_and_kind():
    for name, scene in SCENES.items():
        assert scene.get("group") in GROUPS, name
        assert scene.get("kind") in KINDS, name


def test_scene_names_are_file_and_argument_safe():
    """A name becomes a file name and a RunScript argument, which Kodi splits on commas."""
    for name in SCENES:
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name), name


def test_every_scene_has_a_committed_screenshot():
    for name, scene in SCENES.items():
        path = SHOTS / scene["group"] / f"{name}.png"
        assert path.is_file(), f"run docker/scripts/screenshots.py --only {name}"


def test_no_screenshot_is_left_outside_a_group_folder():
    assert sorted(p.name for p in SHOTS.glob("*.png")) == []


def test_setup_scenes_name_real_steps():
    from resources.lib.ui.setup_model import WIZARD, SetupFlow, SetupState
    steps = set(SetupFlow(WIZARD).steps(SetupState()))
    for name, scene in SCENES.items():
        if scene["kind"] == "setup":
            assert scene["step"] in steps, name
            if scene.get("library"):
                assert scene["step"] == "libraries", name


def test_attention_scenes_name_real_problems():
    from resources.lib.service.attention import WINDOW_KINDS
    for name, scene in SCENES.items():
        if scene["kind"] == "attention":
            assert scene["main"] in WINDOW_KINDS, name
            assert all(kind in WINDOW_KINDS for kind, _ in scene.get("others", [])), name


def test_question_scenes_wait_for_the_question_over_setup():
    """The save question is MetaMender's message window over the setup
    window: the runner waits for it and crops to the setup panel."""
    asking = [name for name, scene in SCENES.items() if scene.get("question")]
    assert asking
    for name in asking:
        scene = SCENES[name]
        assert scene["kind"] == "setup", name
        assert scene["window"] == "script-metamender-setup.xml", name
        assert scene.get("active") == "script-metamender-message.xml", name


def test_picker_scenes_open_the_picker_from_a_row_over_setup():
    """The helper activates the focused row, which opens MetaMender's
    picker the way a click does."""
    picking = [name for name, scene in SCENES.items() if scene.get("pick")]
    assert picking
    for name in picking:
        scene = SCENES[name]
        assert scene["kind"] == "setup" and scene.get("focus"), name
        assert scene["window"] == "script-metamender-setup.xml", name
        assert scene.get("active") == "script-metamender-select.xml", name


def test_a_scene_shows_the_notice_for_unread_1_1_settings():
    from resources.lib.service.attention import SETTINGS_UNREAD
    details = {scene.get("main_detail") for scene in SCENES.values()
               if scene["kind"] == "attention" and scene["main"] == "libraries_converted"}
    assert SETTINGS_UNREAD in details


@pytest.fixture
def demo(monkeypatch):
    from resources.lib.ui import details_model
    po = (ROOT / "resources/language/resource.language.en_gb/strings.po").read_text()
    strings = {int(k): v for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', po)}
    monkeypatch.setattr(details_model, "lang", lambda i: strings.get(i, ""))
    monkeypatch.syspath_prepend(str(HELPER))
    sys.modules.pop("demo", None)
    import demo as module
    return module


def test_details_scenes_focus_rows_their_demo_item_has(demo):
    from resources.lib.ui.details_model import build_rows
    for name, scene in SCENES.items():
        if scene["kind"] != "details":
            continue
        media_type, item, item_row, fs_map, keep, language = demo.PRESETS[scene["preset"]]()
        rows = build_rows(media_type, item, item_row, fs_map, keep, demo.TODAY,
                          language=language)
        focused = [r for r in rows if r.key == scene["focus"]]
        assert focused, name
        if scene.get("button"):
            assert focused[0].actions, f"{name}: the focused row has no button"


def _art_row_scenes(demo):
    """(scene name, focused row) of each Details scene focused on a row
    that offers Choose image."""
    from resources.lib.ui.details_model import ACTION_CHOOSE, build_rows
    found = []
    for name, scene in SCENES.items():
        if scene["kind"] != "details":
            continue
        media_type, item, item_row, fs_map, keep, language = demo.PRESETS[scene["preset"]]()
        rows = build_rows(media_type, item, item_row, fs_map, keep, demo.TODAY,
                          language=language)
        row = next(r for r in rows if r.key == scene["focus"])
        if ACTION_CHOOSE in row.actions:
            found.append((name, row))
    return found


def test_a_scene_shows_an_art_row_with_every_action_and_its_preview(demo):
    """docs/details.md shows the buttons of an art row the user chose an
    image for: Restore original, Unlock and Choose image, with the chosen
    image (real fanart.tv art) as its preview."""
    from resources.lib.ui.details_model import ACTION_CHOOSE, ACTION_RESTORE, ACTION_UNLOCK
    rows = [row for _, row in _art_row_scenes(demo)]
    assert any(row.locked and row.actions == (ACTION_RESTORE, ACTION_UNLOCK, ACTION_CHOOSE)
               and row.image == demo.DRAGON_CHOSEN_FANART for row in rows)


def _strings():
    po = (ROOT / "resources/language/resource.language.en_gb/strings.po").read_text()
    strings = {int(k): v for k, v in re.findall(r'msgctxt "#(\d+)"\nmsgid "(.*)"', po)}
    return lambda i: strings.get(i, "")


def _picker_rows_on_screen() -> int:
    """How many list entries the picker shows at once: its list's height
    over its item height (script-metamender-artpicker.xml)."""
    root = ET.parse(WINDOWS / "script-metamender-artpicker.xml").getroot()
    lst = root.find(".//control[@id='50']")
    return int(lst.findtext("height")) // int(lst.find("itemlayout").get("height"))


_LANGUAGES = {"de": "German", "en": "English"}


def test_picker_scenes_show_groups_and_their_markers(demo):
    """The poster picker lists three language groups with the image Kodi
    holds and a different one the scan would pick, and no notes. The wide
    one is the fanart the art row shows locked: Now on that image, no pick
    and the locked note. Every image is a real fanart.tv one; the list
    tiles are its previews."""
    from resources.lib.engine.art import WEB_FANART, classify
    lang = _strings()
    scenes = {name: scene for name, scene in SCENES.items() if scene["kind"] == "artpicker"}
    assert {bool(scene.get("wide")) for scene in scenes.values()} == {False, True}
    for name, scene in scenes.items():
        assert scene["window"] == "script-metamender-artpicker.xml", name
        view = demo.picker_view(scene, lang, lambda code: _LANGUAGES.get(code, ""))
        rows = [row for group in view.groups for row in group.rows]
        assert sum(row.now for row in rows) == 1, name
        if view.wide:
            assert [row.url for row in rows if row.now] == [demo.DRAGON_CHOSEN_FANART]
            assert not any(row.pick for row in rows), name
            assert view.notes == [lang(32809)], name
        else:
            assert [g.label for g in view.groups] == ["German", "Without text", "English"]
            assert [row.url for row in rows if row.now] == [demo.DRAGON_POSTER]
            assert sum(row.pick for row in rows) == 1, name
            assert not any(row.now and row.pick for row in rows), name
            # The pick is on the first screen; Now may be below it.
            entries = picker_entries(view)
            pick = next(i for i, e in enumerate(entries) if e.row is not None and e.row.pick)
            assert pick < _picker_rows_on_screen(), name
            assert view.notes == [], name
        assert all(classify(row.url) == WEB_FANART and "/preview/" in row.tile
                   for row in rows), name
        assert all("{" not in text for text in (view.heading, view.sub)), name


def test_movie_set_demo_preset_builds_its_rows(demo):
    """The set keeps its name for its information folder, has a plot
    MetaMender wrote (with Restore original) and lists the movie it moved
    in from a duplicate set."""
    from resources.lib.data.media_types import SET
    from resources.lib.ui.details_model import build_rows
    media_type, item, item_row, fs_map, keep, language = demo.PRESETS["movie_set"]()
    assert media_type is SET
    rows = {r.key: r for r in build_rows(media_type, item, item_row, fs_map, keep,
                                         demo.TODAY, language=language)}
    assert rows["title"].group == "left" and rows["title"].actions == ("keep",)
    plot = rows["plot"]
    assert plot.group == "updated" and plot.actions == ("restore",)
    ids = [text for _, text in rows["ids"].lines]
    assert any("moved here from" in text for text in ids)


def test_demo_rows_cover_every_group(demo):
    from resources.lib.ui.details_model import build_rows
    groups = set()
    for preset in demo.PRESETS.values():
        media_type, item, item_row, fs_map, keep, language = preset()
        groups |= {r.group for r in build_rows(media_type, item, item_row, fs_map, keep,
                                               demo.TODAY, language=language)}
    assert {"updated", "left", "waiting"} <= groups


def test_runner_guards_the_library_before_the_first_scene():
    """The service never scans while setup is incomplete; the runner refuses
    to run when it is complete, before it installs anything."""
    source = RUNNER.read_text(encoding="utf-8")
    main = source[source.index("def main("):]
    guard = main.index("refuse_if_setup_complete(")
    version = main.index("refuse_if_profile_not_omega(")
    assert version < main.index("install(")
    loop = main.index("for name, scene in chosen.items()")
    assert guard < loop
    assert "finally:" in main[loop:]


@pytest.fixture
def runner(monkeypatch, tmp_path):
    """screenshots.py with its Kodi profile in tmp_path and no real Kodi."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("screenshots_runner", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = tmp_path / "data"
    (data / "addons").mkdir(parents=True)
    monkeypatch.setattr(module, "KODI_DATA", data)
    monkeypatch.setattr(module, "ADDON_DATA", data / "userdata" / "addon_data" / module.ADDON_ID)
    calls = []

    def rpc(url, method, params=None):
        calls.append((method, params))
        raise OSError("no Kodi")

    monkeypatch.setattr(module, "rpc", rpc)
    monkeypatch.setattr(module, "alive", lambda url: False)
    monkeypatch.setattr(module, "kodi_running", lambda url: False)
    monkeypatch.delenv("KODI_START_CMD", raising=False)
    monkeypatch.delenv("KODI_STOP_CMD", raising=False)
    monkeypatch.setattr(module, "_install_imdbratings", lambda addons: True)
    module.calls = calls
    return module


def test_a_failed_install_is_cleaned_up(runner, monkeypatch):
    """Kodi never coming back must not leave this checkout in the profile."""
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(runner, "must", lambda condition, what, timeout=60: sys.exit(what))
    added: dict = {}
    with pytest.raises(SystemExit):
        runner.install("url", ":20", added)
    link = runner.KODI_DATA / "addons" / runner.ADDON_ID
    assert link.is_symlink() and added["addon"]
    runner.uninstall("url", added)
    assert not link.is_symlink()
    assert not (runner.KODI_DATA / "addons" / runner.HELPER_ID).exists()


def test_cleanup_leaves_an_existing_install_enabled(runner):
    added = {"addon": False, "imdbratings": False, "addon_data": False, "kodi": True}
    runner.uninstall("url", added)
    disabled = [p["addonid"] for m, p in runner.calls if m == "Addons.SetAddonEnabled"]
    assert runner.ADDON_ID not in disabled
    assert runner.HELPER_ID in disabled


def test_cleanup_asks_nothing_of_a_kodi_this_run_did_not_start(runner):
    """A run that stopped before starting Kodi removes its files but never
    talks to a Kodi that may be another session's."""
    target = runner.KODI_DATA / "addons" / runner.HELPER_ID
    target.mkdir()
    runner.uninstall("url", {"addon": True, "imdbratings": False, "addon_data": False})
    assert runner.calls == []
    assert not target.exists()


def test_install_refuses_while_any_kodi_runs(runner, monkeypatch):
    """Nothing in the profile changes while a Kodi runs, even one that does
    not answer on the web server yet."""
    monkeypatch.setattr(runner, "kodi_running", lambda url: True)
    added: dict = {}
    with pytest.raises(SystemExit):
        runner.install("url", ":20", added)
    assert added == {}
    assert list((runner.KODI_DATA / "addons").iterdir()) == []


def test_install_refuses_half_a_launcher(runner, monkeypatch):
    monkeypatch.setenv("KODI_START_CMD", "launcher start data")
    added: dict = {}
    with pytest.raises(SystemExit):
        runner.install("url", ":20", added)
    assert added == {}


def test_setup_scenes_open_on_their_library_and_row(demo, monkeypatch):
    from resources.lib.ui import setup_window
    from resources.lib.ui.setup_window import PAGE, SetupController
    monkeypatch.setattr(setup_window, "lang", lambda i: "#%d" % i)
    for name, scene in SCENES.items():
        if scene["kind"] != "setup":
            continue
        state = demo.setup_state(scene)
        c = SetupController("wizard", state, demo.DEMO_UI_LANGUAGE, "", True,
                            name=lambda code: code)
        c.flow.current = scene["step"]
        assert c.view == (PAGE if scene.get("library") else scene["step"]), name
        if scene.get("library"):
            assert c.heading() == scene["library"], name
        if scene.get("focus"):
            assert scene["focus"] in [row.key for row in c.rows()], name
        assert scene.get("scroll") in (None, "end"), name


def test_a_scene_shows_the_art_group_of_a_library_with_both_art_toggles(demo):
    """docs/libraries.md shows the Art group; the scene's library ticks
    both art toggles without changing the demo libraries other scenes show."""
    scenes = [scene for scene in SCENES.values()
              if scene["kind"] == "setup" and scene.get("focus") == "art_source"]
    assert scenes
    for scene in scenes:
        state = demo.setup_state(scene)
        lib = state.libraries.by_path(state.open_library)
        assert {"posters", "episode_thumbs"} <= lib.toggles


def test_demo_libraries_cover_every_list_state(demo):
    libraries = demo.demo_libraries()
    assert [lib.label for lib in libraries] == ["Movies", "Kids Movies", "TV Shows",
                                                "Sport Videos"]
    assert [lib.included for lib in libraries] == [True, True, True, False]
    assert [bool(lib.toggles) for lib in libraries] == [True, True, False, False]
