# The Details window

The Details window answers "why does this field look like this?" for one movie,
TV show, season, episode or movie set: where each value came from, what it replaced, when
MetaMender last checked it and when it checks again, and why it left a field
alone. Opening it changes nothing.

## Opening it

Open the context menu of a movie, show, season, episode or movie set in your
library and choose **MetaMender > Details**. A season has one field, its
poster, so its window is short; the season's **Ids** are its show's. For a
movie set, see [Movie sets](#movie-sets).

![The Details window for an episode](screenshots/details/details-plot-updated.png)

At the top is the item and one short line: the language of its library and
when MetaMender last looked at it. On the left is a list of the fields; the
right side tells the story of the one you have selected. Move up and down the
list with the remote, and right to reach the buttons.

## The list

The first entry is **Ids**; below it the fields are grouped by what happened:

- **Updated by MetaMender**: MetaMender wrote this value. The hint on the
  right says where it came from (TMDB, TheTVDB, IMDb, fanart.tv, or a
  country's age rating site).
- **Left as it is**: MetaMender looked and left the value alone. The hint says
  why in one word, for example *scraper* (the value your scraper set),
  *NFO*, *settled* or *locked* (with a padlock).
- **Waiting**: there is nothing to show yet: the field is empty, has not been
  checked, or will be filled at the next scan. The hint gives the date of the
  next check, or *not checked* or *next scan*.

## A field's story

Select a field to see on the right:

- **The whole current value**, or *Empty*.
- **From**: where the value came from, and in which language, for example
  "TMDB, in English". "In the fallback language" means it came from the
  [fallback language](libraries.md#language) because the library's
  language had none.
- **Replaced**: what the field held before MetaMender first wrote it: *your
  scraper's value* or *empty*. Items MetaMender updated before it started
  keeping old values say so.
- **Last checked** and **Next check**: the dates, or *settled, not checked
  again* once the field is settled (see [Scans](scans.md#how-often-a-field-is-checked)).
- **Why**, for a field left alone or waiting.

### Why a field was left alone

| The window says | What it means |
|---|---|
| Kodi already has this value, so nothing needed to change. | The sites agree with what is there. |
| Your NFO file sets this field, so MetaMender only fills it when it is empty. | The item has an NFO file, so its values are yours: MetaMender only fills fields that are empty, and never overwrites a value it did not write. |
| This folder has no language set, so MetaMender only fills empty fields and keeps this value. | Without a folder language MetaMender cannot tell whether existing text is in the right language, so it keeps it. Give the folder a language in MetaMender's `sources.json` file, or remove its entry there so it uses the [library's language](libraries.md#language). |
| The sites MetaMender asks have nothing for this field yet. | TMDB and TheTVDB have no value; MetaMender checks again later. For an old item that is settled: "had nothing for this field". |
| The sites could not be reached at the last check, so MetaMender tries again. | A temporary problem; the next scan tries again. |
| You locked this field, so MetaMender leaves it alone. | See [Restore original and the lock](#restore-original-and-the-lock). |
| Kodi shows the length of the video file itself, so MetaMender leaves the runtime alone. | Once Kodi has read a file's own length, it shows that as the runtime, whatever the library says. A runtime written there would never be seen, so MetaMender writes none. The hint says *video file*. |
| Changed since MetaMender's update (your edit or a re-scrape). | Someone or something changed the value after MetaMender wrote it. |
| Kodi lost MetaMender's value (a refresh or a re-scrape), so the next scan fills it again. | The field was emptied, for example by refreshing the item in Kodi. |
| Local image file, left as it is | Art that is an image file, for example one Artwork Dump saved. MetaMender never replaces one that exists; a deleted one is filled (see [If you delete your local art files](libraries.md#if-you-delete-your-local-art-files)). |
| Image from another source, left as it is | An episode thumb that is already an image on a website, or other art from a website other than TMDB or fanart.tv. |
| Changed outside MetaMender, left as it is | The art changed after MetaMender first saw it, so you or something else chose it. It is locked; see [Art and episode thumbs](#art-and-episode-thumbs). |

A field that is switched off for the item's library (for example Credits) says so
instead of promising a next check.

![A field left alone because an NFO file sets it](screenshots/details/details-plot-protected.png)

## Art and episode thumbs

Art shows as fields like any other: **Poster**, **Fanart**, **Clear logo**,
**Key art**, **Landscape**, **Banner**, **Disc art**, **Clear art**,
**Character art** and **Episode thumb**, each while its tick is on for the
item's library (disc art only on a movie, character art only on a show).
Its value is a description instead of a link: **Image from TMDB**, **Image
from fanart.tv**, **Image from another website**, **Local image file**,
**Frame grab from the video**, **Broken link** or **No image**.

- **From** names the site and, for art that can carry text, its language,
  for example "fanart.tv, in Dutch", "TMDB, without text" for a poster with
  no text on it, or "TMDB, in English as a last resort" for an English
  poster that filled an empty one. Fanart with text names only the site,
  since fanart without text comes first whatever the language; key art,
  which never has text, and an episode thumb name only the site too. A
  poster, clear logo, landscape, banner, disc art, clear art or character
  art in the fallback language, without text or in English as a last resort,
  and fanart with text, is checked again monthly for a while, so better art
  can replace it.
- **Replaced** says what was there before: *empty*, *was a frame grab*, *was
  a broken link*, *was a local file that no longer exists*, or *your
  scraper's value* for earlier art.

**Restore original** puts the earlier art back and locks the
field, as for text. It is not offered when the earlier art was a local file
that no longer exists, except after a pick (see [Choose image](#choose-image)).

Art that changed outside MetaMender, by your hand or another add-on, is
locked with a padlock and the reason **Changed outside MetaMender, left as
it is**. A refresh in Kodi does not lock art; see
[After you refresh an item in Kodi](scans.md#after-you-refresh-an-item-in-kodi).
**Let MetaMender update this again** unlocks it: at the next scan
MetaMender treats the art Kodi holds as the one it first saw, and may then
replace it with a better one. See
[Art and episode thumbs](libraries.md#art-and-episode-thumbs) for
what MetaMender changes and what it leaves alone.

## Choose image

**Choose image** lets you pick an art image yourself from the ones TMDB and
fanart.tv have for the item. It is on every art row (**Poster**,
**Fanart**, **Clear logo** and the others), of a movie, show, season or
movie set; an **Episode thumb** has none, since the sites have at most one
still per episode. Select the row and move right to the buttons.

![A fanart you chose earlier, with Restore original, the unlock button and Choose image](screenshots/details/details-art-row.png)

Pressing it shows "Looking up images..." while MetaMender asks both sites;
Back stops the lookup. While a scan is running it says "A scan is already
running" and does nothing; try again when the scan is done.

![The Choose image window for the poster of a movie set in a German library: the German poster is MetaMender's pick](screenshots/details/details-choose-image.png)

The window lists the images on the left, grouped by language in the order
MetaMender tries them for the item's library: for a poster, the library's
(or folder's) language first, then its fallback language, then images
without text; for fanart, images without text come first. **English** is
listed too, even where MetaMender itself uses English only to fill empty
art: as the last group, or in its own place when English is the library's,
the folder's or the fallback language. Key art never has text, so it has
only the group without text. Each row names the site and its score: TMDB's
rating and number of votes, or the number of likes on fanart.tv. The right
side shows the selected image large, with its language and, for fanart.tv,
whether it is HD or SD.

Two markers help you choose:

- **Now** is the image Kodi has for this slot now.
- **MetaMender's pick** is the image MetaMender would choose itself at the
  next scan. When it would leave the image alone there is no pick, and a
  line under the heading says why: the image is locked, it was changed
  outside MetaMender, it is a local file or from another website, MetaMender
  only fills it when it is empty, MetaMender does not manage this image
  (for example because its tick is off for the library), or the media folder
  could not be read. There is no pick either when TMDB or fanart.tv could
  not be reached: the list is then incomplete, and the line says which site
  is missing.

For wide art (fanart, landscape, banners and clear logos), the image fills the
top of the right side, with its details under it:

![The Choose image window for fanart you chose and locked: no MetaMender's pick, and the line under the heading says why](screenshots/details/details-choose-image-wide.png)

Select an image and choose **Use this image**. MetaMender writes it to
Kodi and locks the slot, so no scan replaces it. The row then shows the
padlock, and **From** says "TMDB (chosen by you)" or "fanart.tv (chosen by
you)". **Close** or Back changes nothing. This works on an item
MetaMender has not checked yet too: its first scan then handles the other
fields as for any new item and leaves your image alone.

After a pick:

- **Restore original** puts back the image from before MetaMender changed
  the slot, and keeps the slot locked. Picking again does not change which
  image that is: it is never one of your earlier picks. When that image was
  a local file, such as a `poster.jpg` beside the video, MetaMender checks
  the file is still there when you press the button. If it is gone, nothing
  changes and a notification says "The original image file is gone, so
  there is nothing to restore."; the slot keeps your pick and stays locked.
- **Let MetaMender update this again** unlocks the slot: the next scan
  (or **Update now**) may replace your image with MetaMender's own pick.
- **Choose image** again replaces your pick with another one.

### When the window does not open

Instead of the window, a notification says:

| Message | What it means |
|---|---|
| The images could not be fetched. Try again later. | TMDB or fanart.tv could not be reached, and the other had no images. |
| No images were found for this item. | The sites answered, but have no image of this type for the item. |
| TMDB rejected the API key. Check the TMDB API key setting. | Check the key under [TMDB](settings.md#tmdb) on the **Providers** tab of the settings. |
| No TMDB API key configured | No TMDB API key is set, so TMDB was not asked, and fanart.tv had no images. Enter your key under [TMDB](settings.md#tmdb) on the **Providers** tab of the settings. |
| This item has no TMDB or fanart.tv id to look images up with. | MetaMender knows none of the ids the sites are asked with: TMDB's id, for a show or season TheTVDB's, for a movie set its TMDB collection. Scans look ids up, so this can change after the next one. |
| MetaMender does not track this item, so it cannot keep a chosen image. | For example a season of a show without a TMDB id, or a movie set MetaMender has never managed. |
| Item not found | The item or movie set is no longer in Kodi's library, for example because it was removed while the Details window was open. |
| Kodi lists this file twice. MetaMender manages its other entry, so nothing can be changed here. | Use Details on the other entry of the same video file. |
| Kodi could not tell whether MetaMender's record belongs to this entry, so nothing can be changed here now. | Kodi did not answer about the entry MetaMender's record names. Try again later. |

When only one site answered, the window still opens with that site's
images, and a line under the heading says which site could not be reached
(or that TMDB rejected the key, or that no TMDB key is set).

After **Use this image**, nothing is changed and a notification says why
when a scan started while the window was open ("A scan is already
running"), when the image or the item changed while the window was open
("the image changed since this window opened"), when Kodi did not accept
the image, when the choice could not be saved, or when something else went
wrong.

## Ids

![The Ids entry](screenshots/details/details-ids.png)

The **Ids** entry lists the item's TMDB, TheTVDB and IMDb ids and how each was
found (for a season, its show's TMDB and TheTVDB ids):

- **from Kodi**: your scraper stored it.
- **found by MetaMender** or **from TMDB's id list**: MetaMender looked it up.
- **matched by season and episode number**: for an episode your scraper gave no
  id for (common with TVmaze), MetaMender found it by its season and episode
  number, and only because the air date or the title agreed. "The dates
  agreed" or "the titles agreed" says which.

Ids MetaMender found stay in its own records; it does not add them to Kodi.

When Kodi lists the item's video file twice, Details on the entry MetaMender
does not update says "Kodi lists this file twice. MetaMender manages its
other entry, so nothing can be changed here." The fields show what
MetaMender knows of the item, without **Restore original**, **Keep this
value** or **Let MetaMender update this again**: those belong to the other
entry's Details.

When Kodi does not answer about the entry MetaMender's record names (for
example the same show in a second library whose show Kodi cannot read
right now), Details says "Kodi could not tell whether MetaMender's record
belongs to this entry, so nothing can be changed here now." It shows the
record without any buttons, and a scan leaves the item alone too. Open
Details again later.

When MetaMender moved a movie out of a duplicate set (see
[Duplicate sets](libraries.md#duplicate-sets)), the movie's **Ids** entry says
so: "Moved by MetaMender from the set *old name* on *date*", or, once you have
put the movie in another set yourself, "Left in the set *name*: you moved it
there". MetaMender then never moves it again. When Kodi has re-added the
movie since (a library refresh does that), after you had taken it out of the
set MetaMender put it in, the entry names the set Kodi left it in: "Left in
the set *name*: MetaMender no longer moves this movie". For a movie
MetaMender added to its collection's set while it was in no set (see
[Movies in no set](libraries.md#movies-in-no-set)), the entry says "Added to
this set by MetaMender on *date*"; once you take it out of the set, the line
goes and MetaMender never adds it again.

When an episode's number points at a different episode on TMDB or TheTVDB (the
title and the date both disagree), MetaMender uses nothing from that site and
shows both versions side by side, so you can see why:

![An episode whose number match was rejected](screenshots/details/details-episode-not-matched.png)

A wrong match is worse than none: an episode with the wrong plot is harder to
notice than one with no plot.

## Restore original and the lock

A field can be **locked**: MetaMender then leaves it alone, in scans, in
Update now and after a settings change. There are two ways to lock one, and
the buttons under the field show the ones that apply. Art you pick with
[Choose image](#choose-image) is locked as well.

### Keep this value

**Keep this value** locks the field exactly as it is now. Use it for a value
you corrected by hand in Kodi, or a value from your scraper you prefer to
what the sites say. Nothing in Kodi changes; MetaMender just stops checking
the field.

![Keep this value on an episode title](screenshots/details/details-keep.png)

### Restore original

When MetaMender replaced a value and kept the old one, the field has a
**Restore original** button instead.

![Restore original on an age rating](screenshots/details/details-restore.png)

**Restore original** writes the old value back to Kodi and locks the field.
If the old value was empty (MetaMender filled an empty
field), restoring empties the field again and locks it, for example for a
trailer or tagline you do not want.

### Unlocking

A locked field has a padlock beside it in the list, and shows **Let
MetaMender update this again**. That removes the lock; MetaMender checks the
field at the next scan and may update it again. A locked field that still
holds the value MetaMender wrote also keeps **Restore original**, which puts
the old value back and leaves the field locked.

![A locked field, with the way to unlock it](screenshots/details/details-unlock.png)

Restore is only offered while the field still holds the value MetaMender wrote,
so it never overwrites a newer value of your own or from a re-scrape. Ratings
cannot be locked or restored: MetaMender adds its own rating entries beside
your scraper's, which stay. A field switched off for the item's library is
listed only while it is locked (or just unlocked), so the lock stays in
reach; it has no **Keep this value**, since MetaMender does not touch it
anyway. An art row keeps **Choose image** in every state; for art
MetaMender does not manage, the window simply shows no **MetaMender's
pick**.

When MetaMender's record of the item has moved to a different key since the
window opened (a scan followed a replaced video file, or moved an episode's
record to its show's key), **Keep this value** and **Let MetaMender update
this again** save nothing: a notification says "Nothing was saved: the item
changed since this window opened." and the window reloads. Press the button
again to save.

Each of these buttons, and **Restore original**, also asks Kodi again whose
MetaMender's record is, and saves nothing when it may not be this entry's.
The window then reloads and a notification says:

| Message | What it means |
|---|---|
| Kodi lists this file twice. MetaMender manages its other entry, so nothing can be changed here. | Since the window opened, MetaMender's record has come to name the other entry of the same video file. Use Details on that entry. |
| Kodi could not tell whether MetaMender's record belongs to this entry, so nothing can be changed here now. | Kodi did not answer about this item or about the entry the record names. Try again later. |

After the notification the window reads the item again. It shows the item
read-only, with the reason in the [Ids](#ids) entry, for as long as Kodi
still cannot answer or the other entry still holds the record; once Kodi
answers, the buttons are back. If Kodi cannot return the item at all, the
window closes with "Item not found".

## Movie sets

A movie set's window shows the fields MetaMender manages for the set while
**Movie sets** is ticked for the library the set follows (see
[Movie sets](libraries.md#movie-sets)): **Title** (the set's name),
**Plot**, and the art the library's art ticks cover. Each tells its story
like any other field: where it came from, what it replaced, when it is
checked again, and the lock.

![The Details window for a movie set, its Ids entry showing the TMDB collection and a movie moved in from a duplicate set](screenshots/details/details-movie-set.png)

- **Restore original** on the **Title** puts back the name the set had when
  you ticked **Movie sets** (usually your scraper's) and locks it, so
  MetaMender keeps it from then on. Restore works the same way for the plot
  and the art.
- **Keep this value** locks the name, plot or art as it is now.
- A name changed outside MetaMender is locked with the reason **Changed
  outside MetaMender, left as it is**; **Let MetaMender update this again**
  unlocks it, and the next scan may give the set TMDB's name again. After
  that, **Restore original** gives back your name, not TMDB's.

The set's **Ids** entry shows its **TMDB collection** and, one line per
movie, each movie MetaMender moved into the set from a duplicate: "*movie*:
moved here from *old set name* on *date*", and each movie it added while the
movie was in no set: "*movie*: added here on *date*". A move or addition has
no Restore; to undo one, move the movie back in Kodi or use Kodi's **Remove
from set**, and MetaMender leaves it there.

When the set's name has a folder in Kodi's movie set information folder,
its **Title** says "Named after your movie set information folder" and its
hint says *set folder*: the name is kept so Kodi still finds the folder (see
[Movie set information folder](libraries.md#movie-set-information-folder)).

### A set MetaMender leaves alone

For a set MetaMender does not manage, the **Ids** entry says why, and no
fields are listed (except one you locked while the set was managed, so you
can still unlock it). Nothing in the set changes.

| The Ids entry says | What it means |
|---|---|
| Left alone: its movies are split evenly between libraries | Two libraries (or folders with their own language) hold equally many of its movies, so MetaMender cannot tell which language to use. |
| Left alone: none of its movies is in an included library | Every movie of the set is in a library or folder you left out, or in none. |
| Left alone: Movie sets is not ticked for *library* | The set follows that library, and **Movie sets** is off there. |
| Left alone: TMDB has no collection for its movies | None of its movies belongs to a TMDB collection, as far as MetaMender knows. |
| Left alone for now: MetaMender has not yet asked TMDB about all of its movies | The set has a movie MetaMender has not asked TMDB about yet, so it cannot say which collection the set follows. The next scan or **Update now** asks; the line then changes to the real reason or the set is managed. It is shown instead of "TMDB has no collection" and "no collection holds more than half" while a question is open. |
| Left alone: no TMDB collection holds more than half of its movies | The movies come from several collections, as in a set you made by hand. |
| Merged into *set*: Kodi removes this set at its next library clean | A duplicate of the set MetaMender manages: its movies are moved into *set*. Kodi deletes the empty set when you clean the library. A duplicate whose movies all stay (you put them there, or their library does not have **Movie sets** ticked) shows "Left alone" instead. |
| Left alone: the set *set* already follows this TMDB collection | The set has a name of its own (such as "Favourites"), shares a collection with *set*, and holds a movie of another collection or one whose collection MetaMender does not know. MetaMender moves nothing into or out of it. |

See [A movie set was left alone](troubleshooting.md#a-movie-set-was-left-alone)
for what to do about each.

## Update now and Close

**Update now** refreshes the item as [Update now](update-now.md) in the
context menu does, and the window shows the result in place. **Close** (or
Back) closes the window.

## Colours

The window, like MetaMender's other windows, comes in four colour schemes:
Golden Hour, Ultraviolet, Ember and Nightfall. Choose one with **Window
colours** under **Appearance** on the **General** tab of the settings. The
add-on's icon and notifications stay amber.

![Golden Hour](screenshots/details/details-theme-golden-hour.png){ width="49%" }
![Ultraviolet](screenshots/details/details-theme-ultraviolet.png){ width="49%" }
![Ember](screenshots/details/details-theme-ember.png){ width="49%" }
![Nightfall](screenshots/details/details-theme-nightfall.png){ width="49%" }
