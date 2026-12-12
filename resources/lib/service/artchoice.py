"""The Choose image picker's write: the image the user chose goes to Kodi
and the slot is hard-locked, so no later scan replaces it.

All of the pick's bookkeeping (lock, kept original, written fingerprint,
written value and source, reason) is one transaction committed before Kodi
is written, so Kodi never holds a pick the tracker does not protect; when
Kodi refuses, every column is put back as it was, so a fingerprint of an
image Kodi never took cannot make MetaMender's own earlier write look
foreign to the next scan. A pick never moves the maturity clock.

Logging:
    Logger: 'details'
    Key events:
        - details.pick (INFO): The chosen image was written and locked
        - details.pick_no_identity (INFO): The item has no tracker key;
          nothing written
        - details.pick_changed (INFO): The slot's image or the item's
          identity changed since the picker opened; nothing written
        - details.pick_not_usable (WARNING): The chosen URL is not on TMDB's
          or fanart.tv's image host; nothing written
        - details.pick_save_failed (WARNING, ERROR when the commit raised):
          The bookkeeping could not be saved; nothing written
        - details.pick_refused (WARNING): Kodi refused the image; the
          bookkeeping is put back
        - details.error (ERROR): Putting the bookkeeping back failed; the
          slot stays locked
"""
from __future__ import annotations

import sqlite3
from typing import Any, NamedTuple, Optional

from resources.lib.data import kodi
from resources.lib.data.localart import MISSING, local_art_state
from resources.lib.data.media_types import SEASON, SET, MediaType
from resources.lib.data.tracker import REASON_LOCKED, SlotState, TrackerDB
from resources.lib.engine.art import (
    LOCAL,
    USER_SOURCE_SUFFIX,
    WEB_FANART,
    WEB_TMDB,
    classify,
    image_key,
    unwrap,
)
from resources.lib.engine.artpick import written_fp_for
from resources.lib.engine.protect import fingerprint
from resources.lib.engine.scanctx import kodi_form
from resources.lib.service import details
from resources.lib.utils import get_logger

log = get_logger('details')

PICKED = "picked"
CANCELLED = "cancelled"
SCAN_RUNNING = "scan_running"
# The slot's image or the item's identity changed since the picker opened.
CHANGED = "changed"
# The item has no tracker key (a season of a show without a TMDB id, a set
# left alone with no history row): a lock would be a row every such item
# shares.
NO_IDENTITY = "no_identity"
# The chosen URL is not on TMDB's or fanart.tv's image host.
NOT_USABLE = "not_usable"
# The bookkeeping could not be saved; Kodi was not written.
SAVE_FAILED = "save_failed"
# Kodi refused the image; the bookkeeping was put back.
KODI_REFUSED = "kodi_refused"


class Opened(NamedTuple):
    """The slot as the picker opened on it. ``identity`` and
    ``scan_identity`` are Details' two keys for the item (_read_identity);
    ``kodi_value`` is Kodi's value for the slot then."""

    media_type: MediaType
    kodi_id: int
    field: str
    identity: str
    scan_identity: str
    kodi_value: str
    title: str


def _image(value: Any) -> str:
    """What identifies the image a slot holds, whatever TMDB size Kodi
    stored it at."""
    return image_key(unwrap(kodi_form(value or "")))


def _reread_keys(
    tracker: TrackerDB, opened: Opened, item: dict[str, Any]
) -> Optional[tuple[str, str]]:
    """The item's two keys found again the way DetailsSession.load finds
    them; None when the set is gone or the item is now a second Kodi entry
    whose rows belong to the other entry (Details offers no pick there)."""
    if opened.media_type is SET:
        return details._enrich_set(tracker, details._load_libraries(), item, opened.kodi_id)
    show_id_map: dict[int, str] = {}
    if opened.media_type is SEASON:
        show_id_map = details._enrich_season(item)
    identity, scan_identity, second_entry = details._read_identity(
        tracker, opened.media_type, item, opened.kodi_id, show_id_map)
    if second_entry:
        return None
    return identity, scan_identity


def _is_ours(opened: Opened, item: dict[str, Any], current: Any, ours: Optional[str]) -> bool:
    """The slot holds MetaMender's own last write, so the original from
    before it stays. A local file that no longer exists never counts:
    MetaMender never writes a local path, so a matching fingerprint is only
    the record of an earlier refill that found nothing (as
    scan._keep_originals)."""
    if fingerprint(current) != ours:
        return False
    path = unwrap(current)
    if classify(path) != LOCAL:
        return True
    media_path = "" if opened.media_type is SET else str(item.get("file") or "")
    return local_art_state(path, media_path) != MISSING


def _save_pick(
    tracker: TrackerDB, opened: Opened, saved: SlotState, item: dict[str, Any],
    current: Any, fp: str, provider: str,
) -> bool:
    """Lock the slot and record the pick as MetaMender's written value, in
    one commit; False, with nothing kept, when any of it failed.

    The image being replaced is kept as the original by the scan's rule
    (scan._keep_originals): unless it is MetaMender's own last write, whose
    original from before that write stays."""
    mt, ident, field = opened.media_type.name, opened.identity, opened.field
    ours = written_fp_for(saved.keep or {}, saved.status or {})
    try:
        ok = (
            tracker.set_locked(mt, ident, field, True)
            and (_is_ours(opened, item, current, ours)
                 or tracker.keep_original(mt, ident, field, current))
            and tracker.set_written_fp(mt, ident, field, fp)
            and tracker.record_pick(mt, ident, field, fp, provider + USER_SOURCE_SUFFIX)
            and tracker.record_field_reason(mt, ident, field, REASON_LOCKED)
        )
        if ok:
            tracker.commit()
            return True
        # The failing setter logged its own error.
        log.warning("The pick could not be saved, nothing written",
                    event="details.pick_save_failed", identity=ident,
                    media_type=mt, field=field)
    except sqlite3.Error:
        log.exception("The pick could not be saved, nothing written",
                      event="details.pick_save_failed", identity=ident,
                      media_type=mt, field=field)
    tracker.rollback()
    return False


def _put_back(tracker: TrackerDB, opened: Opened, saved: SlotState) -> None:
    """Undo a saved pick Kodi refused. When that fails the slot stays
    locked, so no scan acts on it until the user unlocks it."""
    mt, ident, field = opened.media_type.name, opened.identity, opened.field
    try:
        if tracker.write_back_slot(mt, ident, field, saved):
            tracker.commit()
            return
        log.error("Failed to put the slot back after a refused pick",
                  event="details.error", identity=ident, media_type=mt, field=field)
    except sqlite3.Error:
        log.exception("Failed to put the slot back after a refused pick",
                      event="details.error", identity=ident, media_type=mt, field=field)
    tracker.rollback()


def write_pick(tracker: TrackerDB, opened: Opened, url: str, provider: str) -> str:
    """Write the chosen image to Kodi and hard-lock the slot. The caller
    holds the scan lock.

    Kodi is re-read first: the picker may have been open while a scraper,
    the user or a scan changed the image or the item's identity, and the
    original kept is the image Kodi holds now. Returns PICKED, NOT_USABLE,
    NO_IDENTITY, CHANGED or SAVE_FAILED (each with nothing written), or
    KODI_REFUSED (the bookkeeping put back as before the pick)."""
    mt, field = opened.media_type, opened.field
    if classify(url) not in (WEB_TMDB, WEB_FANART):
        log.warning("The chosen image is not on a known image host",
                    event="details.pick_not_usable", identity=opened.identity,
                    media_type=mt.name, field=field, url=url)
        return NOT_USABLE
    if not opened.identity:
        log.info("Pick refused, the item has no tracker key",
                 event="details.pick_no_identity", media_type=mt.name,
                 item_id=opened.kodi_id, field=field)
        return NO_IDENTITY
    item = kodi.get_item_by_id(mt, opened.kodi_id, art=True) or {}
    keys = _reread_keys(tracker, opened, item) if item else None
    if (keys != (opened.identity, opened.scan_identity)
            or _image(item.get(field)) != _image(opened.kodi_value)):
        log.info("Pick refused, the image or the item changed since the picker opened",
                 event="details.pick_changed", identity=opened.identity,
                 media_type=mt.name, field=field)
        return CHANGED
    saved = tracker.read_slot(mt.name, opened.identity, field)
    current = kodi_form(item.get(field) or "")
    fp = fingerprint(kodi_form(url))
    if not _save_pick(tracker, opened, saved, item, current, fp, provider):
        return SAVE_FAILED
    if kodi.update_item(opened.kodi_id, mt, opened.title, **{field: url}):
        log.info("Chosen image written and locked", event="details.pick",
                 identity=opened.identity, media_type=mt.name, field=field,
                 provider=provider)
        return PICKED
    log.warning("Kodi refused the chosen image", event="details.pick_refused",
                identity=opened.identity, media_type=mt.name, field=field)
    _put_back(tracker, opened, saved)
    return KODI_REFUSED
