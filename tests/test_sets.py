"""Tests for movie set planning (engine/sets.py): which library a set
follows, which TMDB collection it stands for, managed, duplicate and shared
sets, and which movies move."""
from __future__ import annotations

from typing import Any

from resources.lib.data.libraries import Library, LibraryConfig
from resources.lib.data.identity import compute_identity
from resources.lib.data.media_types import MOVIE, SET
from resources.lib.engine.sets import (
    LEFT_DUPLICATE,
    LEFT_NO_COLLECTION,
    LEFT_NO_MAJORITY,
    LEFT_NO_MEMBERS,
    LEFT_OFF,
    LEFT_SHARED,
    LEFT_TIE_LIBRARY,
    NONE_RECHECK_DAYS,
    NONE_RECHECK_SPREAD_DAYS,
    Move,
    collection_is_stale,
    collections_with_sets,
    describe_set,
    like_matches,
    name_collides,
    plan_joins,
    plan_sets,
    user_moved,
)

MOVIES = "smb://nas/Movies/"
KIDS = "smb://nas/Movies/Kids/"
EXCLUDED = "smb://nas/Movies/Skip/"
SERIES = "smb://nas/Series/"
ELSEWHERE = "smb://other/"

_SETS_ON = frozenset({"movie_sets", "plots"})


def _config(movies_toggles: frozenset[str] = _SETS_ON,
            series_toggles: frozenset[str] = _SETS_ON) -> LibraryConfig:
    """Movies (English) with a Dutch Kids subfolder and an excluded folder,
    and a second library Series. Both have Movie sets ticked by default."""
    return LibraryConfig([
        Library(path=MOVIES, label="Movies", included=True, language="en-US",
                fallback_language="", toggles=movies_toggles,
                subfolders=(
                    {"path": KIDS, "language": "nl-NL", "fallback_language": "en-US"},
                    {"path": EXCLUDED, "enabled": False},
                )),
        Library(path=SERIES, label="Series", included=True, language="en-US",
                fallback_language="", toggles=series_toggles),
    ])


def M(setid: int, title: str) -> dict[str, Any]:
    """A Kodi set as GetMovieSets lists it."""
    return {"setid": setid, "title": title, "plot": "", "art": {}}


D = M


def _movie(movieid: int, setid: int, folder: str, tmdb: str = "",
           premiered: str = "2010-01-01") -> dict[str, Any]:
    return {
        "movieid": movieid, "title": "Film {}".format(movieid), "set": "",
        "setid": setid, "file": "{}film{:03d}.mkv".format(folder, movieid),
        "uniqueid": {"tmdb": tmdb or str(1000 + movieid)}, "premiered": premiered,
    }


def _plan(sets=None, members=None, libraries=None, collections=None, holders=None,
          names=None, set_moves=None, merged_names=None):
    if members is None:
        members = [_movie(i, 1, KIDS) for i in range(1, 4)]
    if collections is None:
        collections = {m["uniqueid"]["tmdb"]: "86066" for m in members}
    return plan_sets(
        sets if sets is not None else [M(1, "Set")],
        members,
        libraries or _config(),
        collections,
        holders or {},
        names or {},
        set_moves or {},
        merged_names=merged_names,
    )


def _only(**kwargs):
    plans, _ = _plan(**kwargs)
    assert len(plans) == 1
    return plans[0]


# ---------------------------------------------------------------------------
# Which library a set follows
# ---------------------------------------------------------------------------


def test_majority_library_by_effective_folder_settings():
    # One Kodi library, but the Kids subfolder is Dutch: its 8 members beat
    # the 1 English member, whose file sorts first.
    members = [_movie(1, 1, MOVIES)] + [_movie(i, 1, KIDS) for i in range(2, 10)]
    plan = _plan(members=members)[0][0]
    assert plan.reason is None and plan.file.startswith(KIDS)
    assert plan.file == members[1]["file"]
    assert plan.collection_id == "86066"
    assert plan.member_files == tuple(sorted(m["file"] for m in members))


def test_library_tie_leaves_set_alone():
    members = [_movie(1, 1, MOVIES), _movie(2, 1, KIDS)]
    assert _only(members=members).reason == LEFT_TIE_LIBRARY


def test_excluded_members_do_not_count():
    members = [_movie(1, 1, EXCLUDED), _movie(2, 1, EXCLUDED), _movie(3, 1, SERIES),
               _movie(4, 1, ELSEWHERE)]
    plan = _only(members=members)
    assert plan.reason is None
    assert plan.file == members[2]["file"]
    assert plan.member_files == (members[2]["file"],)


def test_excluded_library_does_not_count():
    config = _config()
    config.libraries[1] = Library(path=SERIES, label="Series", included=False,
                                  language="en-US", fallback_language="",
                                  toggles=_SETS_ON)
    members = [_movie(1, 1, SERIES), _movie(2, 1, SERIES), _movie(3, 1, KIDS)]
    plan = _only(members=members, libraries=config)
    assert plan.reason is None and plan.file == members[2]["file"]


def test_no_counted_member():
    members = [_movie(1, 1, EXCLUDED), _movie(2, 1, ELSEWHERE)]
    assert _only(members=members).reason == LEFT_NO_MEMBERS


def test_set_without_any_member_has_no_members():
    assert _only(members=[], sets=[M(1, "Empty")]).reason == LEFT_NO_MEMBERS


def test_winning_library_without_movie_sets_tick():
    members = [_movie(1, 1, SERIES), _movie(2, 1, SERIES), _movie(3, 1, KIDS)]
    plan = _only(members=members, libraries=_config(series_toggles=frozenset({"plots"})))
    assert plan.reason == LEFT_OFF
    assert plan.collection_id is None


# ---------------------------------------------------------------------------
# Which collection a set stands for
# ---------------------------------------------------------------------------


def _with_collections(*collection_ids: str):
    members = [_movie(i, 1, KIDS) for i in range(1, len(collection_ids) + 1)]
    collections = {}
    for member, cid in zip(members, collection_ids):
        if cid is not None:
            collections[member["uniqueid"]["tmdb"]] = cid
    return _only(members=members, collections=collections)


def test_collection_needs_more_than_half():
    plan = _with_collections("C1", "C1", "C2")
    assert plan.reason is None and plan.collection_id == "C1"
    plan = _with_collections("C1", "C2")
    assert plan.reason == LEFT_NO_MAJORITY and plan.collection_id is None
    # A hand-made "Favourites": a member without a collection counts against.
    assert _with_collections("C1", "C1", "C2", "").reason == LEFT_NO_MAJORITY
    plan = _with_collections("", "")
    assert plan.reason == LEFT_NO_COLLECTION and plan.collection_id is None


def test_member_without_stored_collection_counts_against():
    assert _with_collections("C1", None).reason == LEFT_NO_MAJORITY
    assert _with_collections(None, None).reason == LEFT_NO_COLLECTION
    assert _with_collections("C1", "C1", None).collection_id == "C1"


def test_collection_vote_counts_every_counted_member():
    # The winning Kids group alone is all C1, but the English member counts
    # too: two of three is still more than half.
    members = [_movie(1, 1, MOVIES), _movie(2, 1, KIDS), _movie(3, 1, KIDS)]
    collections = {"1001": "C2", "1002": "C1", "1003": "C1"}
    assert _only(members=members, collections=collections).collection_id == "C1"


def test_newest_member_is_the_set_age():
    members = [_movie(1, 1, KIDS, premiered="2010-07-09"),
               _movie(2, 1, KIDS, premiered="2024-06-01"),
               _movie(3, 1, KIDS, premiered=""),
               _movie(4, 1, ELSEWHERE, premiered="2030-01-01")]
    assert _only(members=members).premiered == "2024-06-01"


# ---------------------------------------------------------------------------
# Managed, duplicate and shared sets
# ---------------------------------------------------------------------------


def _two_sets(second_title: str, names=None, holders=None, dup_folder: str = KIDS,
              set_moves=None, libraries=None):
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    duplicate = [_movie(7, 2, dup_folder)]
    return _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, second_title)],
        members=managed + duplicate,
        collections={m["uniqueid"]["tmdb"]: "86066" for m in managed + duplicate},
        names=names, holders=holders, set_moves=set_moves, libraries=libraries,
    )


def test_duplicate_by_known_name_is_merged():
    plans, moves = _two_sets(
        "Despicable Me Collection",
        names={"collection:86066": frozenset({"despicable me collection"})},
        holders={"collection:86066": 1})
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    assert [m.to_setid for m in moves] == [1]
    assert plans[1].managed_setid == 1
    assert plans[1].collection_id == "86066"
    assert moves == [Move(movieid=7, identity="tmdb:1007", from_setid=2,
                          from_name="Despicable Me Collection", to_setid=1)]


def test_known_name_matches_trimmed_and_any_case():
    plans, moves = _two_sets(
        "  DESPICABLE Me Collection ",
        names={"collection:86066": frozenset({"despicable me collection"})},
        holders={"collection:86066": 1})
    assert plans[1].reason == LEFT_DUPLICATE and len(moves) == 1


def test_second_set_with_another_collection_movie_stays_shared():
    # Favourites mostly holds movies of the managed collection, but one of
    # its movies belongs to another: it is the user's own set, and nothing
    # moves out of it or into it.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    favourites = [_movie(7, 2, KIDS), _movie(8, 2, KIDS), _movie(9, 2, KIDS)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + favourites}
    collections["1009"] = "2150"
    plans, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Favourites")],
        members=managed + favourites, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert [p.reason for p in plans] == [None, LEFT_SHARED]
    assert plans[1].managed_setid is None
    assert not moves


def test_second_set_with_a_member_of_no_known_collection_stays_shared():
    # A counted member TMDB was never asked about, or did not answer, is not
    # known to belong to the collection.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    favourites = [_movie(7, 2, KIDS), _movie(8, 2, KIDS), _movie(9, 2, KIDS)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + favourites}
    del collections["1009"]
    plans, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Favourites")],
        members=managed + favourites, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert plans[1].reason == LEFT_SHARED
    assert not moves
    # A stored "in no collection" answer keeps it shared too.
    collections["1009"] = ""
    plans, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Favourites")],
        members=managed + favourites, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert plans[1].reason == LEFT_SHARED
    assert not moves


def test_second_set_with_only_collection_movies_merges():
    # htpc1: the scraper filed a movie under TMDB's older name of the
    # collection, which is not among the names on record.
    names = {"collection:1434561": frozenset({"the super mario collectie"})}
    managed = [_movie(1, 1, KIDS, tmdb="502356")]
    second = [_movie(2, 2, KIDS, tmdb="1294203")]
    plans, moves = _plan(
        sets=[M(1, "The Super Mario Collectie"), D(2, "The Super Mario Bros. Collection")],
        members=managed + second,
        collections={"502356": "1434561", "1294203": "1434561"},
        names=names, holders={"collection:1434561": 1})
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    assert plans[1].managed_setid == 1
    assert moves == [Move(movieid=2, identity="tmdb:1294203", from_setid=2,
                          from_name="The Super Mario Bros. Collection", to_setid=1)]


def test_second_set_with_no_counted_member_stays_shared():
    # Its only member is in an excluded folder: the set is not read at all.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    plans, moves = _two_sets("Favourites", names=names, holders={"collection:86066": 1},
                             dup_folder=EXCLUDED)
    assert plans[1].reason == LEFT_NO_MEMBERS
    assert not moves


def test_uncounted_member_of_another_collection_does_not_keep_a_set_shared():
    # Only counted members decide; the member in the excluded folder stays.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    second = [_movie(7, 2, KIDS), _movie(8, 2, EXCLUDED)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + second}
    collections["1008"] = "2150"
    plans, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Favourites")],
        members=managed + second, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert plans[1].reason == LEFT_DUPLICATE
    assert [m.movieid for m in moves] == [7]


def test_user_moved_movie_not_merged_back():
    # MetaMender merged movie 7 into set 1; the user put it back in the
    # second set, whose name is not a known one.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    move = {"kodi_id": 7, "from_name": "Favourites", "to_setid": 1,
            "moved_on": "2026-11-01", "locked": 0}
    plans, moves = _two_sets("Favourites", names=names, holders={"collection:86066": 1},
                             set_moves={"tmdb:1007": move})
    assert plans[1].reason == LEFT_DUPLICATE
    assert not moves


def test_shared_set_is_never_a_merge_target():
    # The tracker records the scraper-named set as the collection's set, so
    # it stays managed although Favourites has more members.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 3)]
    favourites = [_movie(i, 3, KIDS) for i in range(10, 15)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + favourites}
    collections["1014"] = "2150"
    plans, moves = _plan(
        sets=[M(1, "Despicable Me Collection"), D(3, "Favourites")],
        members=managed + favourites, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert [p.reason for p in plans] == [None, LEFT_SHARED]
    assert not moves


def test_managed_set_is_the_holder():
    # The holder has fewer members than the other set; the record wins.
    names = {"collection:86066": frozenset({"verschrikkelijke ikke collectie"})}
    plans, moves = _two_sets("Despicable Me Collection", names=names,
                             holders={"collection:86066": 2})
    assert [p.reason for p in plans] == [LEFT_DUPLICATE, None]
    assert plans[0].managed_setid == 2
    assert {m.to_setid for m in moves} == {2} and len(moves) == 3


def test_managed_set_without_holder_is_the_larger_then_lower_id():
    # Only sets carrying a known name are candidates.
    names = {"collection:86066": frozenset({"despicable me collection",
                                            "verschrikkelijke ikke collectie"})}
    plans, _ = _two_sets("Despicable Me Collection", names=names)
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    # A holder that is no longer a Kodi set counts as no holder.
    plans, _ = _two_sets("Despicable Me Collection", names=names,
                         holders={"collection:86066": 99})
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    # Equal size: the lower setid is managed.
    plans, _ = _plan(
        sets=[M(5, "Despicable Me Collection"), M(4, "Verschrikkelijke Ikke Collectie")],
        members=[_movie(1, 5, KIDS), _movie(2, 4, KIDS)],
        collections={"1001": "86066", "1002": "86066"},
        names=names)
    assert {p.setid: p.reason for p in plans} == {4: None, 5: LEFT_DUPLICATE}


def test_without_holder_a_set_with_an_unknown_name_is_never_managed():
    # First scan of the collection: Favourites is larger, but only the
    # scraper-named set may be managed, and nothing moves into Favourites.
    names = {"collection:86066": frozenset({"despicable me collection"})}
    scraper = [_movie(i, 1, KIDS) for i in range(1, 3)]
    favourites = [_movie(i, 3, KIDS) for i in range(10, 15)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in scraper + favourites}
    collections["1014"] = "2150"
    plans, moves = _plan(
        sets=[M(1, "Despicable Me Collection"), D(3, "Favourites")],
        members=scraper + favourites, collections=collections, names=names)
    assert [p.reason for p in plans] == [None, LEFT_SHARED]
    assert plans[0].managed_setid is None and plans[1].managed_setid is None
    assert not moves
    # Holding only movies of the collection, it merges into the scraper's
    # set, however many movies it has.
    del collections["1014"]
    plans, moves = _plan(
        sets=[M(1, "Despicable Me Collection"), D(3, "Favourites")],
        members=scraper + favourites[:4], collections=collections, names=names)
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    assert {m.to_setid for m in moves} == {1} and len(moves) == 4


def test_merged_name_marks_a_duplicate_but_never_a_target():
    # "My Mario" was merged once, so its name is known only from the merge:
    # with no holder it must not become the set the scraper's is merged
    # into (that set is renamed to TMDB's name).
    names = {"collection:86066": frozenset({"my mario"})}
    merged = {"collection:86066": frozenset({"my mario"})}
    mine = [_movie(i, 1, KIDS) for i in range(1, 4)]
    scraper = [_movie(i, 2, KIDS) for i in range(10, 12)]
    plans, moves = _plan(sets=[M(1, "My Mario"), D(2, "Favourites")],
                         members=mine + scraper, names=names, merged_names=merged,
                         collections={m["uniqueid"]["tmdb"]: "86066" for m in mine + scraper})
    assert [p.reason for p in plans] == [LEFT_SHARED, LEFT_SHARED]
    assert not moves


def test_merged_name_still_marks_a_duplicate():
    names = {"collection:86066": frozenset({"my mario"})}
    merged = {"collection:86066": frozenset({"my mario"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 3)]
    # Two of three are of the collection, so the set follows it, but the
    # third keeps it from being only of the collection: the name alone
    # makes it a duplicate.
    dup = [_movie(5, 2, KIDS), _movie(6, 2, KIDS), _movie(7, 2, KIDS)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + dup}
    collections[dup[2]["uniqueid"]["tmdb"]] = ""
    plans, moves = _plan(sets=[M(1, "Super Mario"), D(2, "My Mario")],
                         members=managed + dup, collections=collections,
                         holders={"collection:86066": 1}, names=names, merged_names=merged)
    assert [p.reason for p in plans] == [None, LEFT_DUPLICATE]
    assert plans[1].managed_setid == 1
    assert [m.movieid for m in moves] == [5, 6]


def test_name_in_both_tables_is_a_target():
    # get_merged_set_names leaves out a name set_names also holds, so a
    # name TMDB lists stays a target even after a merge learned it.
    names = {"collection:86066": frozenset({"super mario"})}
    one = [_movie(i, 1, KIDS) for i in range(1, 3)]
    two = [_movie(i, 2, KIDS) for i in range(10, 14)]
    plans, _ = _plan(sets=[M(1, "Super Mario"), D(2, "Favourites")],
                     members=one + two, names=names, merged_names={},
                     collections={m["uniqueid"]["tmdb"]: "86066" for m in one + two})
    assert plans[0].reason is None


def test_without_holder_or_known_name_every_set_is_shared():
    plans, moves = _two_sets("Despicable Me Collection")
    assert [p.reason for p in plans] == [LEFT_SHARED, LEFT_SHARED]
    assert not moves
    # A known name of another collection does not count.
    plans, moves = _two_sets("Despicable Me Collection",
                             names={"collection:2150": frozenset({"despicable me collection"})})
    assert [p.reason for p in plans] == [LEFT_SHARED, LEFT_SHARED]
    assert not moves


def test_lone_set_is_managed_without_holder_or_names():
    assert _only().reason is None


def test_sets_of_other_collections_do_not_interact():
    plans, moves = _plan(
        sets=[M(1, "Despicable Me Collection"), M(2, "Shrek Collection")],
        members=[_movie(1, 1, KIDS), _movie(2, 2, KIDS)],
        collections={"1001": "86066", "1002": "2150"},
        names={"collection:86066": frozenset({"shrek collection"})})
    assert [p.reason for p in plans] == [None, None]
    assert not moves


def test_member_in_library_without_movie_sets_not_moved():
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    duplicate = [_movie(7, 2, KIDS), _movie(8, 2, KIDS), _movie(9, 2, SERIES)]
    plans, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Despicable Me Collection")],
        members=managed + duplicate,
        collections={m["uniqueid"]["tmdb"]: "86066" for m in managed + duplicate},
        names=names, holders={"collection:86066": 1},
        libraries=_config(series_toggles=frozenset({"plots"})))
    assert plans[1].reason == LEFT_DUPLICATE
    assert [m.movieid for m in moves] == [7, 8]


def test_member_in_excluded_folder_not_moved():
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    duplicate = [_movie(7, 2, KIDS), _movie(8, 2, EXCLUDED)]
    _, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Despicable Me Collection")],
        members=managed + duplicate,
        collections={m["uniqueid"]["tmdb"]: "86066" for m in managed + duplicate},
        names=names, holders={"collection:86066": 1})
    assert [m.movieid for m in moves] == [7]


def test_member_of_another_collection_not_moved():
    names = {"collection:86066": frozenset({"despicable me collection"})}
    managed = [_movie(i, 1, KIDS) for i in range(1, 4)]
    duplicate = [_movie(7, 2, KIDS), _movie(8, 2, KIDS), _movie(9, 2, KIDS)]
    collections = {m["uniqueid"]["tmdb"]: "86066" for m in managed + duplicate}
    collections["1009"] = "2150"
    _, moves = _plan(
        sets=[M(1, "Verschrikkelijke Ikke Collectie"), D(2, "Despicable Me Collection")],
        members=managed + duplicate, collections=collections,
        names=names, holders={"collection:86066": 1})
    assert [m.movieid for m in moves] == [7, 8]


def test_user_moved_member_not_moved_again():
    names = {"collection:86066": frozenset({"despicable me collection"})}
    move = {"kodi_id": 7, "from_name": "Despicable Me Collection", "to_setid": 1,
            "moved_on": "2026-11-01", "locked": 0}
    _, moves = _two_sets("Despicable Me Collection", names=names,
                         holders={"collection:86066": 1},
                         set_moves={"tmdb:1007": move})
    assert not moves
    # The same record with another movieid: Kodi re-added the movie.
    _, moves = _two_sets("Despicable Me Collection", names=names,
                         holders={"collection:86066": 1},
                         set_moves={"tmdb:1007": dict(move, kodi_id=70)})
    assert [m.movieid for m in moves] == [7]


def test_user_moved_movie_is_not_moved_again():
    assert user_moved({"kodi_id": 7, "to_setid": 1, "locked": 0}, 7, 2) is True
    assert user_moved({"kodi_id": 7, "to_setid": 1, "locked": 0}, 9, 2) is False   # re-added by a refresh
    assert user_moved(None, 7, 2) is False
    # Still where MetaMender put it: not a user move.
    assert user_moved({"kodi_id": 7, "to_setid": 1, "locked": 0}, 7, 1) is False
    # A recorded user move stays one for good.
    assert user_moved({"kodi_id": 7, "to_setid": 1, "locked": 1}, 7, 1) is True
    assert user_moved({"kodi_id": 7, "to_setid": 1, "locked": 1}, 9, 2) is True


# ---------------------------------------------------------------------------
# describe_set: one set's plan from what is stored, for Details
# ---------------------------------------------------------------------------


class _StoredTracker:
    """The tracker reads describe_set makes; any write fails the test."""

    def __init__(self, collections, holders=None, names=None, moves=None):
        self.collections = collections
        self.holders = holders or {}
        self.names = names or {}
        self.moves = moves or {}

    def get_movie_collection(self, tmdb_id):
        return self.collections.get(tmdb_id)

    def get_item(self, media_type, identity):
        setid = self.holders.get(identity)
        return None if setid is None else {"kodi_id": setid}

    def get_set_names(self, identity):
        return self.names.get(identity, frozenset())

    def get_merged_set_names(self, identity):
        return frozenset()

    def get_set_move(self, identity):
        return self.moves.get(identity)


def _describe(monkeypatch, sets, members, tracker, setid):
    from resources.lib.engine import sets as sets_module
    monkeypatch.setattr(sets_module.kodi, "get_all_items", lambda mt, **kw: sets)
    monkeypatch.setattr(sets_module.kodi, "get_movies_for_sets", lambda: members)
    return describe_set(setid, _config(), tracker)


def test_describe_set_uses_stored_collections_only(monkeypatch):
    members = [_movie(i, 1, KIDS) for i in range(1, 4)]
    stored = {"1001": "86066", "1002": "86066"}
    plan = _describe(monkeypatch, [M(1, "Set")], members, _StoredTracker(stored), 1)
    assert plan.reason is None and plan.collection_id == "86066"
    # A movie never asked about counts for no collection.
    plan = _describe(monkeypatch, [M(1, "Set")], members,
                     _StoredTracker({"1001": "86066"}), 1)
    assert plan.reason == LEFT_NO_MAJORITY


def test_describe_set_marks_members_tmdb_was_not_asked_about(monkeypatch):
    members = [_movie(i, 1, KIDS) for i in range(1, 4)]
    plan = _describe(monkeypatch, [M(1, "Set")], members,
                     _StoredTracker({"1001": "86066"}), 1)
    assert plan.reason == LEFT_NO_MAJORITY and plan.unasked is True
    # Every member answered "no collection": nothing is left to ask.
    plan = _describe(monkeypatch, [M(1, "Set")], members,
                     _StoredTracker({"1001": "", "1002": "", "1003": ""}), 1)
    assert plan.reason == LEFT_NO_COLLECTION and plan.unasked is False


def test_describe_set_of_a_set_kodi_lacks_is_none(monkeypatch):
    assert _describe(monkeypatch, [M(1, "Set")], [], _StoredTracker({}), 2) is None


def _duplicate_case(moves):
    members = [_movie(1, 1, KIDS), _movie(2, 1, KIDS), _movie(3, 2, KIDS)]
    stored = {"1001": "86066", "1002": "86066", "1003": "86066"}
    tracker = _StoredTracker(stored, holders={"collection:86066": 1},
                             names={"collection:86066": frozenset({"toy story bros."})},
                             moves=moves)
    return members, tracker


def test_describe_duplicate_whose_movies_all_stay_is_left_alone(monkeypatch):
    # The user put movie 3 back after a merge (a locked move), so nothing
    # moves out of the duplicate and Details must not say "merged".
    members, tracker = _duplicate_case(
        {"tmdb:1003": {"kodi_id": 3, "to_setid": 1, "locked": 1}})
    plan = _describe(monkeypatch, [M(1, "Toy Story"), M(2, "Toy Story Bros.")], members,
                     tracker, 2)
    assert plan.reason == LEFT_SHARED and plan.managed_setid == 1


def test_describe_duplicate_with_a_move_stays_duplicate(monkeypatch):
    members, tracker = _duplicate_case({})
    plan = _describe(monkeypatch, [M(1, "Toy Story"), M(2, "Toy Story Bros.")], members,
                     tracker, 2)
    assert plan.reason == LEFT_DUPLICATE and plan.managed_setid == 1


def test_describe_managed_set_counts_the_movies_a_merge_moves_in(monkeypatch):
    """The set's NFO state reads the files the scan's set pass reads
    (sets.member_files_after): its own counted members and the movies the
    merge moves into it."""
    members, tracker = _duplicate_case({})
    plan = _describe(monkeypatch, [M(1, "Toy Story"), M(2, "Toy Story Bros.")], members,
                     tracker, 1)
    assert plan.reason is None
    assert plan.member_files == tuple(sorted(m["file"] for m in members))
    # Nothing moves while movie 3 is the user's.
    members, tracker = _duplicate_case(
        {"tmdb:1003": {"kodi_id": 3, "to_setid": 1, "locked": 1}})
    plan = _describe(monkeypatch, [M(1, "Toy Story"), M(2, "Toy Story Bros.")], members,
                     tracker, 1)
    assert plan.member_files == (members[0]["file"], members[1]["file"])


def test_member_files_after_adds_the_moved_movies_once():
    from resources.lib.engine.sets import member_files_after
    assert member_files_after(("/b.mkv", "/a.mkv"), [{"file": "/c.mkv"}, {"file": "/a.mkv"}]) \
        == ("/a.mkv", "/b.mkv", "/c.mkv")
    assert member_files_after(("/a.mkv",), []) == ("/a.mkv",)


def test_describe_shared_set_names_the_managed_set(monkeypatch):
    # Favourites holds a movie of another collection, so it is shared.
    members = [_movie(1, 1, KIDS), _movie(2, 2, KIDS), _movie(3, 2, KIDS), _movie(4, 2, KIDS)]
    stored = {"1001": "86066", "1002": "86066", "1003": "86066", "1004": "2150"}
    tracker = _StoredTracker(stored, holders={"collection:86066": 1})
    plan = _describe(monkeypatch, [M(1, "Toy Story"), M(2, "Favourites")], members,
                     tracker, 2)
    assert plan.reason == LEFT_SHARED and plan.managed_setid == 1
    # No set may be managed: the other set of the collection is named.
    plan = _describe(monkeypatch, [M(1, "Mine"), M(2, "Favourites")], members,
                     _StoredTracker(stored), 2)
    assert plan.reason == LEFT_SHARED and plan.managed_setid == 1


def test_none_answer_rechecked_after_180_days():
    assert NONE_RECHECK_DAYS == 180
    today = "2026-11-25"
    assert collection_is_stale({"collection_id": "", "checked_on": "2026-05-29"}, today, "600")
    assert not collection_is_stale({"collection_id": "", "checked_on": "2026-05-30"}, today,
                                   "600")
    assert collection_is_stale(None, today, "600")
    # A "none" without a date counts as stale.
    assert collection_is_stale({"collection_id": "", "checked_on": ""}, today, "600")


def test_none_recheck_is_spread_by_tmdb_id():
    assert NONE_RECHECK_SPREAD_DAYS == 30
    today = "2026-11-25"
    # 607 % 30 = 7: asked again at 187 days.
    assert collection_is_stale({"collection_id": "", "checked_on": "2026-05-22"}, today, "607")
    assert not collection_is_stale({"collection_id": "", "checked_on": "2026-05-23"}, today,
                                   "607")
    # An id that is not all digits gets no offset.
    assert collection_is_stale({"collection_id": "", "checked_on": "2026-05-29"}, today, "tt607")
    assert not collection_is_stale({"collection_id": "", "checked_on": "2026-05-30"}, today,
                                   "tt607")
    assert collection_is_stale(None, today, "607")
    assert collection_is_stale({"collection_id": "", "checked_on": ""}, today, "607")


def test_collection_answer_never_stale():
    row = {"collection_id": "10", "checked_on": "2020-01-01"}
    assert not collection_is_stale(row, "2026-11-25", "600")
    assert not collection_is_stale({"collection_id": "10", "checked_on": ""}, "2026-11-25", "600")


# ---------------------------------------------------------------------------
# Which movies join a set
# ---------------------------------------------------------------------------


def _joins(movies, sets=None, set_members=None, libraries=None, collections=None,
           names=None, set_moves=None):
    """plan_joins the way the pass calls it: plans and with_sets from the same
    Kodi state."""
    libs = libraries or _config()
    sets = sets or []
    set_members = set_members or []
    cols = collections or {}
    plans, _ = plan_sets(sets, set_members, libs, cols, {}, names or {}, {})
    with_sets = collections_with_sets(sets, set_members, cols, names or {})
    return plan_joins(movies + set_members, plans, libs, cols, set_moves or {}, with_sets)


def test_joins_the_managed_set():
    held = [_movie(1, 7, MOVIES, tmdb="11"), _movie(2, 7, MOVIES, tmdb="12")]
    loose = _movie(3, 0, MOVIES, tmdb="13")
    cols = {"11": "5", "12": "5", "13": "5"}
    joins = _joins([loose], sets=[M(7, "Saga")], set_members=held, collections=cols)
    assert len(joins) == 1
    join = joins[0]
    assert (join.movieid, join.collection_id, join.to_setid) == (3, "5", 7)
    assert join.identity == compute_identity(loose, MOVIE)
    assert join.title == "Film 3" and join.file == loose["file"]


def test_creates_the_set_when_the_collection_has_none():
    loose = [_movie(4, 0, MOVIES, tmdb="14"), _movie(3, 0, MOVIES, tmdb="13")]
    joins = _joins(loose, collections={"13": "5", "14": "5"})
    assert [(j.movieid, j.to_setid) for j in joins] == [(3, None), (4, None)]


def test_a_single_owned_movie_still_creates():
    joins = _joins([_movie(3, 0, MOVIES, tmdb="13")], collections={"13": "5"})
    assert [(j.movieid, j.to_setid) for j in joins] == [(3, None)]


def test_shared_sets_only_never_receive_or_duplicate():
    # "Favourites" holds one movie of collection 5 and two of other collections.
    held = [_movie(1, 9, MOVIES, tmdb="11"), _movie(2, 9, MOVIES, tmdb="12"),
            _movie(5, 9, MOVIES, tmdb="15")]
    cols = {"11": "5", "12": "6", "15": "7", "13": "5"}
    loose = _movie(3, 0, MOVIES, tmdb="13")
    plans, _ = plan_sets([M(9, "Favourites")], held, _config(), cols, {}, {}, {})
    assert plans[0].reason is not None
    assert _joins([loose], sets=[M(9, "Favourites")], set_members=held,
                  collections=cols) == []


def test_set_with_a_known_name_counts_through_any_member():
    names = {compute_identity({"collection_id": "5"}, SET): frozenset({"saga"})}
    member = _movie(1, 7, ELSEWHERE, tmdb="11")
    assert collections_with_sets(
        [M(7, " Saga ")], [member], {"99": "5"}, names) == frozenset({"5"})
    assert collections_with_sets([M(7, "Other")], [member], {"99": "5"}, names) == frozenset()


def test_empty_set_with_a_known_name_is_left_to_the_join():
    """_new_set_name decides whether the empty set becomes the collection's
    set or blocks it."""
    names = {compute_identity({"collection_id": "5"}, SET): frozenset({"saga"})}
    assert collections_with_sets([M(7, "Saga")], [], {"99": "5"}, names) == frozenset()


def test_set_counts_for_a_collection_through_a_member_in_any_library():
    member = _movie(1, 7, ELSEWHERE, tmdb="11")
    assert collections_with_sets([M(7, "Mine")], [member], {"11": "5"}, {}) == frozenset({"5"})


def test_movie_in_a_library_without_movie_sets_is_skipped():
    # The managed set is in Series (ticked); the loose movie is in Movies (not).
    libs = _config(movies_toggles=frozenset({"plots"}))
    held = [_movie(1, 7, SERIES, tmdb="11"), _movie(2, 7, SERIES, tmdb="12")]
    loose = _movie(3, 0, MOVIES, tmdb="13")
    cols = {"11": "5", "12": "5", "13": "5"}
    plans, _ = plan_sets([M(7, "Saga")], held, libs, cols, {}, {}, {})
    assert (plans[0].reason, plans[0].collection_id) == (None, "5")
    assert _joins([loose], sets=[M(7, "Saga")], set_members=held, libraries=libs,
                  collections=cols) == []


def test_movie_in_an_excluded_subfolder_is_skipped():
    held = [_movie(1, 7, MOVIES, tmdb="11"), _movie(2, 7, MOVIES, tmdb="12")]
    loose = _movie(3, 0, EXCLUDED, tmdb="13")
    cols = {"11": "5", "12": "5", "13": "5"}
    plans, _ = plan_sets([M(7, "Saga")], held, _config(), cols, {}, {}, {})
    assert (plans[0].reason, plans[0].collection_id) == (None, "5")
    assert _joins([loose], sets=[M(7, "Saga")], set_members=held, collections=cols) == []


def test_a_locked_or_user_moved_movie_is_skipped():
    loose = _movie(3, 0, MOVIES, tmdb="13")
    identity = compute_identity(loose, MOVIE)
    cols = {"13": "5"}
    locked = {identity: {"kodi_id": 99, "to_setid": 7, "locked": True}}
    taken_out = {identity: {"kodi_id": 3, "to_setid": 7, "locked": False}}
    assert _joins([loose], collections=cols, set_moves=locked) == []
    assert _joins([loose], collections=cols, set_moves=taken_out) == []


def test_a_readded_movie_with_an_unlocked_old_move_still_joins():
    loose = _movie(3, 0, MOVIES, tmdb="13")
    stale = {compute_identity(loose, MOVIE): {"kodi_id": 99, "to_setid": 7, "locked": False}}
    assert len(_joins([loose], collections={"13": "5"}, set_moves=stale)) == 1


def test_no_collection_or_no_tmdb_id_is_skipped():
    none_collection = _movie(3, 0, MOVIES, tmdb="13")
    unknown = _movie(4, 0, MOVIES, tmdb="14")
    no_id = {**_movie(5, 0, MOVIES), "uniqueid": {}}
    assert _joins([none_collection, unknown, no_id], collections={"13": ""}) == []


def test_a_movie_already_in_another_set_is_never_a_candidate():
    held = [_movie(1, 7, MOVIES, tmdb="11"), _movie(2, 7, MOVIES, tmdb="12")]
    elsewhere = _movie(3, 8, MOVIES, tmdb="13")
    cols = {"11": "5", "12": "5", "13": "5"}
    assert _joins([], sets=[M(7, "Saga"), M(8, "Mine")],
                  set_members=held + [elsewhere], collections=cols) == []


def test_joins_are_ordered_by_collection_then_movie():
    loose = [_movie(9, 0, MOVIES, tmdb="19"), _movie(4, 0, MOVIES, tmdb="14"),
             _movie(6, 0, MOVIES, tmdb="16")]
    cols = {"19": "2", "14": "9", "16": "2"}
    joins = _joins(loose, collections=cols)
    assert [(j.collection_id, j.movieid) for j in joins] == [("2", 6), ("2", 9), ("9", 4)]


# ---------------------------------------------------------------------------
# Name collisions as Kodi's LIKE sees them
# ---------------------------------------------------------------------------


def test_like_is_case_insensitive_and_wildcards():
    assert like_matches("Alien", "alien")
    assert like_matches("100% Wolf Collection", "100x Wolf Collection")
    assert like_matches("Wolf_", "Wolfs")
    assert not like_matches("Alien", "Aliens")
    assert not like_matches("Wolf_", "Wolf")


def test_like_treats_regex_metacharacters_literally():
    assert like_matches("Saga (1+2).", "saga (1+2).")
    assert not like_matches("a.c", "abc")


def test_name_collides_ignores_the_target_set():
    sets = [M(1, "Alien Collection"), M(2, "Other")]
    assert not name_collides("Alien Collection", sets, 1)
    assert name_collides("Alien Collection", sets, None)
    assert name_collides("alien collection", sets, 2)
    assert not name_collides("Predator", sets, None)
