# Libraries

MetaMender only works in the libraries you include, and each library has its
own settings: its language, what MetaMender fills there, which rating Kodi
shows, and the country for age ratings. So a kids' library can keep its
original titles while your main movie library gets English ones, and a
library of sport recordings can be left alone entirely.

You choose all of this in the library list. It is the second step of
[setup](setup.md), and after setup you open it with **Libraries** in the
MetaMender settings (**Add-ons > My add-ons > Program add-ons > MetaMender >
Configure**, **Backfill** tab).

## What a library is

A library is one of Kodi's video sources: a folder you added to Kodi's video
library, with the name you gave it there. A source with several folders
(a multipath source) is one library.

MetaMender recognises a library by its folder, not its name: renaming a
source in Kodi keeps its settings. A source whose folder path changed appears
as a new library, not included, next to the old entry, unless its new folder
lies inside the folder of a library already in the list: it is then not
listed separately, and its items stay part of that library, with that
library's settings.

A library removed from Kodi stays in MetaMender's list under its last known
name, and MetaMender still looks after it while its items remain in Kodi's
library. Leave it out to stop that.

On a device that shares another device's library database, Kodi often has no
video sources of its own. MetaMender then lists the top folders it finds in
the library instead, and treats each as a library.

## The library list

![The library list](screenshots/setup/setup-libraries.png)

Every library Kodi has is listed. The line under each name sums up what
MetaMender does there: its language and the fields it fills, **Nothing
switched on yet** for an included library with every field off, or **Not
included** for a library MetaMender never touches.

Choose a library to change it:

- **Include** (a library that is left out) includes it and opens its page.
- **Change settings** (an included library) opens its page.
- **Leave out** stops MetaMender working there. See
  [Leaving a library out](#leaving-a-library-out).

![The choices for an included library](screenshots/setup/setup-library-menu.png)

Including a library changes nothing by itself: a library you include for the
first time has every field switched off, so MetaMender does not write to it
until you tick something on its page. Its settings are saved when you choose **Finish** in
setup, or **Save** when you opened the list from the settings.

If you changed something and then choose **Cancel**, or Back on the list,
MetaMender asks whether to save your changes. **Yes** saves them as **Save**
(or, in setup, **Finish**) does; **No** leaves every library as it was. Back
on a library's page only returns to the list.

![The question on Cancel with changed libraries](screenshots/setup/setup-save-question.png)

## A library's page

![The page of a TV shows library with nothing switched on yet](screenshots/setup/setup-library-page-new.png)

The page holds every choice for one library, in groups. The first two groups,
**Language** and **What to fill**, are always there; the others appear only
while a field they are about is ticked, so a library that only fills plots
has a short page. **Done** (or Back) returns to the list.

The heading says whether the library holds movies or TV shows, and the page
offers only the choices for that kind. MetaMender tells the kind from what
Kodi has scanned into the library's folders, because Kodi does not share
the content type you set on a source with add-ons. Two cases show every
choice, with a line saying why:

- **Kodi has nothing from the folder yet**, for example a source you just
  added. Once Kodi has scanned it, the next time you open the page shows only
  the choices for what it holds.
- **The folder holds both movies and TV shows.**

A choice the page hides keeps its tick, but it does nothing in that library,
and the list and the summary leave it out.

### Language

**Language**
:   The language MetaMender writes plots, titles, taglines and genres in for
    this library. A new library starts with Kodi's interface language.

    ![Picking the language of a library](screenshots/setup/setup-language-picker.png)

**Fallback language**
:   Optional. When a plot or episode title does not exist in the library's
    language, MetaMender uses the fallback language instead, but only to fill
    an empty field; it never replaces text that is already there with text in
    the fallback language. Leave it on **None** if you would rather keep a
    field empty than have it in another language. Show and movie titles never
    come from the fallback language.

!!! example
    A Dutch library with English as its fallback gets Dutch plots wherever
    TMDB or TheTVDB has one, and an English plot only where there is no Dutch
    one and the field would otherwise stay empty.

### What to fill

Tick what MetaMender may fill in and keep up to date in this library. Nothing
is ticked in a newly included library. A value that comes from an NFO file is
never changed, whatever you tick here.

| Choice | What it covers |
|---|---|
| Ratings | Audience ratings from TMDB and IMDb, kept up to date |
| Plots | Movie, show and episode plots in the library's language |
| Episode titles | Episode titles in the library's language |
| Show and movie titles | Replaces a show's or movie's title, see [Titles](#titles) |
| Age certifications | Fills and corrects age ratings in one country's system |
| Credits | Directors and writers |
| Trailers | Trailer links from TMDB |
| Taglines | Movie taglines in the library's language |
| Posters | Fills empty posters of movies, shows and seasons, and refreshes posters from TMDB or fanart.tv while a title is new; see [Art and episode thumbs](#art-and-episode-thumbs) |
| Fanart | Fills the main background image (fanart) of movies and shows, and refreshes it from TMDB or fanart.tv while a title is new, preferring one without text; only the main fanart, never the extra fanart (`fanart1`, `fanart2` and so on); see [Art](#art) |
| Other art | Fills and refreshes the other art types: clear logo, key art, landscape, banner, disc art (movies only) and clear art, and character art (shows only); see [Art](#art) |
| Episode thumbs | Replaces an episode thumb Kodi grabbed from the video, and a broken or empty one, with the official episode still |
| Movie sets | Gives movie sets their name and plot in the library's language, and their art together with Posters, Fanart and Other art; adds movies in no set to their collection's set, creating the set when it is missing; merges the duplicate sets a renamed set leaves behind; see [Movie sets](#movie-sets) |
| Details | Genre, studio, country, runtime and first aired date |

A movies library has no **Episode titles** or **Episode thumbs**, and a TV
shows library has no **Trailers**, **Taglines** or **Movie sets**. **Details**
and **Other art** name only what applies: studio, country and disc art for
movies; first aired date and character art for TV shows.

Unticking a field stops MetaMender changing it from then on; the values it
already wrote stay.

### Rating

Shown while **Ratings** is ticked. Kodi shows one audience rating per movie,
show or episode; **Which rating to show** decides which one. MetaMender keeps
the ratings up to date while new votes come in.

| Choice | Kodi shows | Kept up to date |
|---|---|---|
| Follow your scraper (the default) | The rating your scraper chose | TMDB and IMDb |
| Prefer TMDB | TMDB's, or IMDb's when TMDB has none | TMDB and IMDb |
| Prefer IMDb | IMDb's, or TMDB's when IMDb has none | TMDB and IMDb |
| TMDB only | TMDB's | TMDB only |
| IMDb only | IMDb's | IMDb only |

**Follow your scraper** is right for most libraries. An item with an NFO file
keeps the rating its NFO file chose, whatever you pick.

![Further down the page of the Movies library: Which rating to show, the Text sources group with its two choices, and the Age ratings heading](screenshots/setup/setup-library-page-ratings.png)

### Text sources

Shown while **Plots**, **Episode titles** or **Show and movie titles** is
ticked. Both choices only matter for TV shows and episodes: movies always get
their plots and titles from TMDB, so in a library of movies you can leave
them as they are.

**Where plots and titles come from**
:   For shows and episodes MetaMender asks TMDB and TheTVDB, one after the
    other, until one has the text in the library's language.
    **Follow your scraper** (the default) asks the site your scraper used
    first, so the wording matches the rest of the show; when MetaMender
    cannot tell which scraper added a show, it asks TMDB first. **TMDB, then
    TheTVDB** and **TheTVDB, then TMDB** use that order for every show.

**Fallback language order**
:   The order in which the two sites are asked in the fallback language,
    when neither has the text in the library's language. The default is
    **TheTVDB, then TMDB**.

### Titles

![The page of a kids' library that keeps original titles](screenshots/setup/setup-library-page.png)

Shown while **Show and movie titles** is ticked. **Title to show** decides
which title movies and shows in this library get:

**In the library's language** (the default)
:   The title TMDB (or, for shows, TheTVDB) has in the library's language.
    MetaMender only uses a title the site really has in that language; when
    there is none, the title stays as it is.

**Keep the original title**
:   Every movie and show in this library gets its original title, in its own
    language and script, whatever the library's language is.

Keep the original title is for a library where translated titles get in the
way, such as children's films and series you know by their own name. In an
English library the Dutch children's film *Dikkie Dik* stays *Dikkie Dik*
instead of becoming *Tummy Tom*. It applies to every movie and show in the
library, so an English film keeps its English title and a Japanese film gets
its Japanese title, in Japanese script. To keep original titles for only some
of your films, put those in a library of their own.

What keep the original title does not change:

- **Episode titles** and every other text, such as plots, still follow the
  library's language.
- **A title from an NFO file** is kept, as for every field.
- **A movie or show without a TMDB id** keeps its title. Shows scraped with
  TheTVDB usually get their TMDB id through their other ids, and then work
  too.

The original title is TMDB's (its "original title" for movies and "original
name" for shows), the same one the TMDB scrapers' own **Keep original title**
setting uses.

### Art

Shown while **Posters**, **Fanart** or **Other art** is ticked.

![The Art group on the page of the TV Shows library](screenshots/setup/setup-library-page-art.png)

**Art source**
:   The site MetaMender asks first, **TMDB** (the default) or
    **fanart.tv**, for the art both sites have: posters, fanart, clear logos
    and key art. Choose fanart.tv if you prefer its images; with either
    choice, a poster in the library's language comes first, whichever site
    has it. Landscape, banner, disc art, clear art and character art only
    exist on fanart.tv, so the art source does not change them.

For a poster, MetaMender takes the first of these that exists:

1. A poster in the library's language from the art source, then one from
   the other site.
2. The same in the fallback language, if the library has one.
3. A poster without text, art source first.
4. Only when the item has no poster (empty, a frame grab, a broken link or
   a [deleted local file](#if-you-delete-your-local-art-files)): an English
   poster, art source first. This last resort also applies when
   the library has a fallback language, and it adds nothing for an English
   library.

Within one site the best rated poster wins: on TMDB by its votes, weighted so
that a poster with only a few votes counts for less than one with many, and on
fanart.tv by its likes. If neither site has a poster, the current one stays:
an English poster never replaces a poster the item already has.

An English poster MetaMender filled this way counts as its own pick: on a
later check it may be swapped for a better English poster, and it is
replaced as soon as a poster from one of the first three steps appears.

!!! example
    A Dutch library with English as its fallback and TMDB as its art source.
    A movie has no Dutch poster on TMDB, but fanart.tv has one: MetaMender
    picks the Dutch poster from fanart.tv over every English poster on TMDB.

Two rules keep a good poster in place:

- **A current poster stays** unless a better one clearly leads, so posters
  do not swap back and forth between two that are about as good.
- **A poster nobody rated yet** (no votes on TMDB, no likes on fanart.tv)
  never replaces one in the same language that has votes or likes. It can
  still fill an empty poster.

Language comes before votes: a poster in the library's language replaces one
in the fallback language, another language or without text even when nobody
rated it yet, and a poster in the fallback language replaces one without
text. A poster in the fallback language or without text is checked again
every month for about a year, so a poster in the library's language replaces
it once one appears.

The other art types follow the same rules (best rated first, a current
image stays unless a better one clearly leads, an unrated image never
replaces a rated one in the same language), in their own order:

| Art | Order | Sites |
|---|---|---|
| Fanart | Without text first, then the library's language, then the fallback language, then English for an empty fanart only | Art source first, then the other site |
| Clear logo | As posters: library language, fallback language, without text, then English for an empty logo only | Art source first, then the other site |
| Key art | Only a poster without text; key art has no language | Art source first, then the other site |
| Landscape, banner, disc art, clear art, character art | As posters: library language, fallback language, without text, then English for empty art only | fanart.tv only |

A fanart with text is checked again monthly for a while, like a poster in
the fallback language, so a fanart without text replaces it once one
appears. Where fanart.tv has a logo or clear art in HD and in the older,
smaller SD size, an SD image is only used when no HD one exists in the same
language. TMDB stores some logos as SVG files, which Kodi cannot show;
MetaMender skips those.

Disc art exists only for movies and character art only for shows. Fanart
means the item's main background image: the extra fanart (`fanart1`,
`fanart2` and so on) that some skins show as a slideshow is never changed.

fanart.tv finds a movie by its TMDB or IMDb id and a show by its TheTVDB id.
A show without a TheTVDB id only gets art from TMDB, and so none of the
types only fanart.tv has. One fanart.tv request per item serves all its art
types.

### Age ratings

Shown while **Age certifications** is ticked. See [Age ratings](age-ratings.md)
for the countries, where ratings come from and what MetaMender writes.

![The Age ratings group on the page of the Movies library](screenshots/setup/setup-library-page-age-ratings.png)

**Certification country**
:   The country whose rating system the library's age ratings are written in.
    **Automatic** (the default) uses the country of the library's language,
    so a library in Dutch (NL) gets Kijkwijzer for the Netherlands. Only a
    language without a country, such as plain English, makes Automatic use
    the country of Kodi's interface language instead. When that country has
    no rating system in MetaMender, as for a library in Spanish (ES),
    Automatic says so, and the page does not close until you choose a
    country.

**Replace other countries' ratings**
:   Ticked (the default), a rating from another country's system, such as
    "Rated PG-13" in a Dutch library, is replaced with this country's rating.
    Unticked, MetaMender only fills items that have no rating. Ratings already
    in this country's system are kept either way, and ratings from an NFO file
    are never replaced.

**Rating prefix**
:   What is written before the rating. **The country's own** (the default)
    writes the usual prefix, such as `NL:` in `NL:12`. **No prefix** writes
    the rating alone (`12`), and **Custom prefix** writes a prefix you type.
    Change it only if your skin expects something else.

**When no rating is found**
:   **Leave it empty** (the default) keeps an item without a rating empty.
    **Write a value** lets you type a value (`NR` is suggested) that
    MetaMender writes into ratings that are still empty after a year of
    monthly checks, so you can see that the item was checked.

## Art and episode thumbs

**Posters**, **Fanart**, **Other art** and **Episode thumbs** are off until
you tick them, also in a library you set up before MetaMender handled art. MetaMender changes only
which image Kodi points at: it does not download images or save image files.

### What MetaMender changes

| Art | Changed when it is |
|---|---|
| Episode thumb | Empty, a frame grab Kodi took from the video, a broken link, or a local file that no longer exists. It gets TMDB's episode still, or TheTVDB's episode image when TMDB has none. |
| Movie, show or season poster | Empty, a broken link or a local file that no longer exists: filled. A poster from TMDB or fanart.tv: replaced when a better one leads (see [Art](#art)), while the title is new. |
| Fanart and other art of movies and shows | As posters: filled when empty, a broken link or a local file that no longer exists, and an image from TMDB or fanart.tv replaced when a better one leads, while the title is new. |

A frame grab is the picture Kodi takes from the video file when an episode
has no thumb; on HDR and Dolby Vision files it looks washed out. A broken
link points at a site but at no image, so Kodi shows nothing.

Art is checked on the same schedule as other fields: once
when MetaMender first sees an item, then again while the title is new, then
never again (see [how often a field is checked](scans.md#how-often-a-field-is-checked)).
A title that is already old gets one check. For a season, its age is that of its first episode;
for a show, that of its newest episode in your library.

### What MetaMender leaves alone

- **Local image files that exist**, such as the posters, fanart, logos and
  thumbs the Artwork Dump add-on saved next to your videos. MetaMender
  cannot tell one you picked from the rest, so it changes none of them. A
  file you deleted is filled like empty art; see
  [If you delete your local art files](#if-you-delete-your-local-art-files).
- **An episode thumb that is already an image on a website**, such as a TMDB
  still your scraper chose.
- **A poster, fanart or other art from any other website** than TMDB or
  fanart.tv.
- **Art that changed outside MetaMender.** MetaMender remembers the poster
  (or fanart, or logo) an item had when it first looked at it with that art
  ticked. If it is later something other than that one or the one MetaMender
  wrote, you (or another add-on) chose it, and MetaMender locks it for good.
  A refresh in Kodi is not such a change; see
  [After you refresh an item in Kodi](scans.md#after-you-refresh-an-item-in-kodi).
  The [Details window](details.md#art-and-episode-thumbs) says so, and
  **Let MetaMender update this again** unlocks it: MetaMender then treats
  the poster it finds as the one it first saw.
- **Art from an NFO file.** On an item with an NFO file, MetaMender only fills
  art that is empty, a frame grab, a broken link or a local file that no
  longer exists. A season
  follows its show's NFO file.
- **A field you locked** in the Details window, including art you picked
  with [Choose image](details.md#choose-image).
- **In a folder without a language** (only possible by editing MetaMender's
  `sources.json` file), posters, fanart and the other art types are only
  filled when empty or broken. Key art, which has no text, is refreshed as
  usual.

One case MetaMender cannot recognise: a poster (or fanart, or other art)
you picked in Kodi before you ticked **Posters** (or **Fanart**, or **Other
art**) for the library. If it comes from TMDB or fanart.tv, it looks like
your scraper's choice and may be replaced once, at the first scan after
ticking. Ticking accepts that. To get such art back, open the item's
Details window and choose **Restore original**: it puts the art back and
locks it. To protect it before it is replaced, choose **Keep this value** on
it once its tick is on, before the next scan.

A season is left alone while MetaMender does not know its show's TMDB id.

A season poster that is the same TMDB file as one of its show's posters is
skipped, so a season does not simply repeat the show's poster; copies that
were uploaded as separate files are not detected, and a poster you pick
yourself is kept. When several fanart.tv season posters are equally liked,
the one from the same upload batch as posters of the show's other seasons
is preferred, so a show's seasons keep one look.

### If you use Artwork Dump

MetaMender writes no image files. The art it sets is a link to the image on
TMDB, TheTVDB or fanart.tv, which Kodi downloads and caches. If you run
Artwork Dump again, it saves the new art as files next to your videos; from
then on they are local files, which MetaMender leaves alone.

### If you delete your local art files

If you would rather have MetaMender's art than the image files saved next to
your videos (for example by Artwork Dump), delete the files. That is all:
there is no need to refresh the items or update the library in Kodi. Kodi
keeps pointing at the deleted file, and MetaMender treats that slot as empty
and fills it like any other empty art, in the library's language first.

To fill the art straight away, delete the files and then open MetaMender
from **Add-ons > Program add-ons > MetaMender** to run a manual scan.
Otherwise the background scans find the deleted files within about a week:
they check whether a local art file still exists once a week, not at every
scan. As soon as a scan finds one file missing, it checks the other local
art files in the same folder straight away, so files deleted together, such
as all the episode thumbs of a season folder, are usually all filled in one
scan. **Update now** on a movie, movie set, show, season or episode also
checks its files straight away.

Only the art types ticked for the library are checked:

| Tick | Art it covers |
|---|---|
| Posters | Movie, movie set, show and season posters |
| Fanart | The main fanart of movies, movie sets and shows |
| Other art | Clear logo, key art, landscape, banner, disc art (movies), clear art and character art (shows) |
| Episode thumbs | Episode thumbs |

A field you locked is never checked, and the extra fanart (`fanart1` and so
on) is never filled.

**A share that is offline is not a deleted file.** When the drive or network
share holding the art does not answer (a sleeping NAS, the network down),
MetaMender changes nothing and checks again at the next scan. It only
concludes that a file is gone when the item's video still answers and the
art was in the video's folder or in a folder that still holds other files.
A movie set has no video file, so for its art a folder that still holds
other files is enough on its own. An empty folder is not enough, because a
network share that is not mounted can look like an empty folder; for the
same reason a show or season whose show folder is empty counts as offline.
If you deleted a whole art folder that lies outside the video's folder, or
the last file in one, MetaMender cannot tell it from an offline share and
leaves the art as it is; recreate the folder with any file in it and run a
manual scan.

**A movie or episode whose video file is gone is left alone**, its art and
every other field, for example an older release you replaced that Kodi has
not removed from its library yet. This also holds for a movie whose whole
folder was deleted, as long as the folder above it still holds other files
or folders. Clean the library (**Clean library** in
Kodi's video settings or menu) so Kodi drops the old entry.

**When neither site has an image** of that type for the item, the slot stays
as it is: Kodi still points at the deleted file and shows no image. For a
title that is still new, MetaMender looks again at its next checks; for an
older title it looks once, and after that only when you use **Update now**
on it. Landscape, banner, disc art, clear art and character art come from
fanart.tv only, so these stay empty more often than posters and fanart.

The [Details window](details.md#art-and-episode-thumbs) shows such art as
**Replaced:** *was a local file that no longer exists*. **Restore original**
is not offered for it, since the file is gone; **Keep this value** is.

## Movie sets

A movie set is Kodi's group of related movies, such as all the Toy Story
films. Your scraper names it after TMDB's collection, in the scraper's
language, so a Dutch library's set keeps an English name ("Despicable Me
Collection") and plot while its movies are in Dutch. With **Movie sets**
ticked, MetaMender gives the set TMDB's name and plot in the library's
language, and its art with the art ticks. It also puts a movie that is in
no set into its collection's set, and creates that set when the collection
has none (see [Movies in no set](#movies-in-no-set)). **Movie sets** is off
until you tick it, also in a library set up before MetaMender handled sets.

Sets are checked right after the movies.

MetaMender never deletes a set. It takes a movie out of a set only to merge
a duplicate set (see [Duplicate sets](#duplicate-sets)), or to undo an
addition Kodi filed in the wrong set (see
[Movies in no set](#movies-in-no-set)).

MetaMender does not read Kodi's **Show movie sets** or **Include sets
containing a single movie** settings. They only decide whether Kodi's movie
list groups a set's movies under the set; Kodi keeps the sets either way,
and shows them under Sets and on a movie's information screen. To keep
MetaMender away from your sets, leave **Movie sets** unticked for the
library.

### Which library a set follows

A set has no folder of its own, so it follows the library most of its
movies are in, and takes that library's language, fallback language, Art
source and ticks. A subfolder with its own language counts as a library of
its own here. Movies in a library or folder you left out do not count.

MetaMender leaves a set alone, and changes nothing about it, when:

- two libraries hold equally many of its movies;
- none of its movies is in an included library;
- the library it follows does not have **Movie sets** ticked;
- no single TMDB collection holds more than half of its movies. MetaMender
  finds a movie's collection on TMDB, once per movie. A set you made by
  hand from movies of several collections is left alone this way.

A set you made yourself whose movies mostly belong to one TMDB collection,
and that is the only set of that collection, is treated as the
collection's set: its name is replaced once, like a scraper's, and
**Restore original** puts it back.

### Name

The set gets TMDB's name of the collection in the library's language, then
in the fallback language, then the English name. The name is not affected
by **Title to show**.

- **The name the set has when you tick Movie sets** may be replaced once,
  since it is usually the scraper's or an old TMDB name. **Restore
  original** in the set's Details window puts it back and keeps it.
- **A name changed outside MetaMender** after that is yours: it is locked,
  and the Details window can unlock it.
- **While the set is new**, MetaMender follows TMDB when it renames the
  collection. A set's age is that of its newest movie.
- **A name that has a folder** in Kodi's movie set information folder is
  kept; see [Movie set information folder](#movie-set-information-folder).

### Plot

As a movie's plot: an empty plot is filled, and a plot in another language
is replaced by the one in the library's language. The fallback language only
fills an empty plot.

### Art

With **Movie sets** ticked, the set's art follows the art ticks: **Posters**
for its poster, **Fanart** for its fanart, and **Other art** for its clear
logo, key art, landscape, banner, disc art and clear art. Sets have no
character art. The images come from TMDB's collection images and from
fanart.tv's art for the collection, picked by the same rules as a movie's
(see [Art](#art)), and the same things are left alone (see
[What MetaMender leaves alone](#what-metamender-leaves-alone)).

### Sets whose movies have NFO files

A set has no NFO file of its own. When every movie of the set that counts
has an NFO file, the set is treated like an item with one: its name, plot
and art are only filled when empty, never replaced.

### Duplicate sets

Kodi files a movie into a set by the set's name. After MetaMender renames a
set, your scraper still uses the old name, so a new movie of that
collection, a movie you refresh, or one whose NFO file carries the old name
lands in a new set with the old name. MetaMender merges such a duplicate:
it moves its movies into the renamed set. This is the only time MetaMender
moves a movie between sets.

A second set of a collection whose set MetaMender looks after is merged
when either holds:

- **It is named after the collection**: a TMDB name of the collection, the
  name the set had when MetaMender first looked at it, a name MetaMender
  gave it, or the name of a set it merged before.
- **Every one of its movies belongs to the collection**, whatever the set
  is called. This catches a name TMDB no longer lists, such as an older
  English name your scraper still uses. It also merges a set you made
  yourself that holds only movies of the collection. Only movies in an
  included library and folder count here. Once merged, the set's name
  counts as a name of the collection, so a set Kodi makes under it again
  is merged too. Such a name never makes a set the one MetaMender looks
  after: if the set it looks after is gone and the collection has two or
  more sets, a set you made that was merged once is not picked in its
  place and renamed. A collection's only set is always the one MetaMender
  looks after, whatever its name.

Any other set that shares the collection is left alone: no movie is moved
out of it or into it. That is a set such as "Favourites" that also holds a
movie of another collection, or a movie whose collection MetaMender does
not know (TMDB lists it in none, or has not answered yet). A merge never
makes a set you named the one MetaMender looks after; the movies always
move into the set it already manages.

When a set is merged:

- **Only movies of the collection move**, and only from a library with
  **Movie sets** ticked.
- **A movie you moved yourself stays put.** If you take a movie MetaMender
  moved and put it in another set, MetaMender never moves it again. Putting
  it back in the set it came from undoes the merge for that movie. The same
  holds for a movie MetaMender saw in the set it looks after and you then
  put in another set, also one that holds only movies of the collection. A
  movie you refresh in Kodi is a new entry to Kodi, so it may be moved once
  more.
- **The emptied set is not deleted.** Kodi removes sets without movies the
  next time you clean the library (**Clean library** in Kodi's video
  settings or menu).

### Movies in no set

Your scraper puts a movie into its TMDB collection's set, but not always: a
movie scraped with an NFO file that names no set, or scraped before the
collection existed on TMDB, sits in no set. With **Movie sets** ticked,
MetaMender adds such a movie to its collection's set at the next scan.

A movie is added when:

- it is in no set;
- it is in an included library and folder with **Movie sets** ticked;
- TMDB lists it in a collection. MetaMender asks TMDB once per movie and
  keeps the answer. When TMDB said the movie is in no collection,
  MetaMender asks again once that answer is six to seven months old (180
  to 209 days, spread per movie so the questions do not all come in one
  scan), so a movie that gets a collection later, for example when a
  sequel comes out, still joins it.

Where the movie goes:

- **The collection has a set MetaMender looks after**: the movie joins it.
- **The collection has no set yet**: MetaMender creates it by adding the
  movie, named as under [Name](#name) for the movie's library, and gives it
  its plot and art in the same scan. Other movies of that collection join
  the same set. A collection gets a set even when you have only one of its
  movies, as your scraper does. Before it creates a set, MetaMender asks
  TMDB once about every movie in a set that it has no answer for, in any
  library, also one you left out, so it never creates a set beside one you
  keep there. If TMDB does not answer for a movie in a set, no set is
  created in that scan; movies still join sets that already exist, and
  the set is created at a later scan.
- **The collection has a set MetaMender leaves alone**, such as a set you
  called "Favourites" that holds one of its movies, or a set that follows a
  library without **Movie sets** ticked: the movie stays in no set.
  MetaMender never adds a movie to a set it does not look after, and never
  creates a second set beside one you already have.

What stays as it is:

- **A movie in another set** stays there, also when that is a set you made,
  such as "Favourites", unless that set is merged as a duplicate (see
  [Duplicate sets](#duplicate-sets)).
- **A movie in no TMDB collection** stays in no set.
- **A movie you take out of its set stays out.** At every scan MetaMender
  notes which movies are in the sets it looks after. A movie it saw in such
  a set and later finds in no set was taken out by you, so MetaMender never
  adds it to a set again, also after you refresh it in Kodi. This holds
  whoever put the movie in the set, and also when you remove a whole set:
  each of its movies stays in no set. To undo an addition, use Kodi's
  **Remove from set** on the movie, or put it in another set. There is no
  **Restore original** for the set a movie is in.
- **A movie MetaMender never saw in a set it looks after** looks the same
  as one the scraper never put in a set, so MetaMender adds it once. That
  is a movie you took out of its set before this version of MetaMender
  first scanned the set, before you ticked **Movie sets**, or out of a set
  MetaMender leaves alone. Take it out again and it stays out.
- **A movie Kodi drops from its set when you refresh it**, for example
  because its NFO file names no set, is a new entry to Kodi that you did
  not take out, so MetaMender adds it again.

When Kodi could mistake the set's name for the name of another set (Kodi
matches set names without regard to upper and lower case), MetaMender does
not add the movie, and tries again at the next scan. If Kodi still puts the
movie in the wrong set, MetaMender takes it out again straight away.

Kodi keeps a set it created even when that movie is taken out again, empty,
until you run **Clean library**. An empty set named exactly like one of the
collection's names on TMDB (upper and lower case included) becomes the
collection's set at the next scan, instead of blocking it. An empty set with
a similar name, or a set under one of the collection's names with movies in
it, still keeps MetaMender from adding the movie.

**Update now** on a set adds the movies of its collection that MetaMender
already knows belong to it, without asking TMDB about other movies.
**Update now** on a movie does not add it to a set; the next scan does.

The [Details window](details.md#movie-sets) lists the movies MetaMender
added to a set, and a movie's **Ids** entry says when it was added.

### Movie set information folder

Kodi's **Movie set information folder** setting names a folder with one
subfolder per set, named after the set, for the set's own art. Kodi's set
art picker (**Local art**) and **Export library** look the subfolder up by
the set's current name, so a renamed set would lose it. When the setting is
filled in, MetaMender:

- **keeps the name of a set that has a subfolder there.** The plot and art
  are still handled, and duplicate sets are still merged. The Details window
  shows the name with "Named after your movie set information folder". The
  name is not locked: once the subfolder is gone, the set follows TMDB's
  name again.
- **prefers a name that has a subfolder** when it names a set or creates
  one: if a subfolder exists for any of TMDB's names of the collection, in
  any language, the set gets that name instead of the one picked for the
  library's language.

Subfolder names follow Kodi's rules: a character a file name cannot hold,
such as `:`, becomes `_`, so "Star Wars: Saga" is looked up as
"Star Wars_ Saga". A folder MetaMender cannot read, such as a network share
that is not mounted, counts as having no subfolders.

## When your changes apply

A change you save applies from the next scan; nothing is scanned when you
save, except when you choose **Finish** in the first setup, which starts the
first scan straight away. At that scan MetaMender checks the fields your change affects again in
that library's items, even fields it had already settled, so a new language
or a new title choice reaches every item. Other libraries are not affected.
To see the result on one item straight away, use [Update now](update-now.md).

## Leaving a library out

Choose **Leave out** for a library MetaMender should not touch any more. From
the next scan on, it skips every item in that library.

- **What MetaMender already wrote stays.** Leaving a library out does not undo
  anything.
- **Its history stays.** MetaMender keeps its records of the library's items,
  so the [Details window](details.md) still shows where a value came from and
  **Restore original** still puts back what a field held before.
- **Its settings are kept.** Include the library again and its page has the
  choices it had, and MetaMender continues where it stopped.

**Update now** on an item in a library that is left out changes nothing; a
notification says the library is not included in MetaMender and that you can
include it under **Libraries**.

## Libraries added to Kodi later

A video source you add to Kodi after setup stays out: MetaMender never starts
working in a library on its own. The first scan that finds it adds it to the
list as not included and shows one notice.

![The notice for a new library](screenshots/attention/attention-new-library.png)

**Open Libraries** opens the list, where you include it and choose its
settings. **Later** closes the notice; the library stays out until you
include it, and the notice does not come back for it.

## Items in no library

An item whose file lies under none of the libraries in the list, for example
because its path is spelled differently from its source's, has no library
settings, so MetaMender skips it, and **Update now** on it changes
nothing. When a scan finds such items, a
notice says how many there are ("12 items are in no MetaMender library"). It
comes back only when the number grows. To have MetaMender update them, add
their folder to Kodi as a video source and include it in the list.

## Upgrading from 1.1

MetaMender 1.1 had one set of choices for every library, plus a language per
folder. The first time MetaMender 1.2 starts, it converts these once:

- **Every library MetaMender scanned before is included** and gets exactly
  the choices it had: the fields to fill, the rating to show, where plots and
  titles come from, the age rating options, and its folder's language and
  fallback language. A certification country that was **Automatic** is now
  the country it chose, so it cannot change.
- **A source you had switched off by editing MetaMender's `sources.json`
  file** becomes a library that is left out. It gets the same choices anyway,
  so including it later starts from what you had. A folder inside a library
  that you switched off that way stays switched off.
- **A setting for a folder above a library**, such as a language for the
  whole share that holds your Movies and Series sources, gives each library
  inside it that language, or leaves it out if that folder was switched off,
  as it did in 1.1.
- **Title to show** is **In the library's language**, which is what 1.1 did.

Nothing in your library changes and nothing is fetched again because of the
conversion. One notice says that the settings are now per library;
**Open Libraries** shows the result.

![The notice after the conversion](screenshots/attention/attention-converted.png)

Kodi removes settings an add-on no longer has from its settings file, for
example when you open MetaMender's settings, so MetaMender copies your 1.1
choices aside as soon as it starts. If Kodi removed them before that copy
was made, MetaMender cannot know what you had chosen and does not guess:
every library 1.1 scanned is still included with its language, but nothing
is switched on, and the notice says that your earlier choices could not be
read. Open **Libraries** and tick what each library should fill.

![The notice when the 1.1 choices could not be read](screenshots/attention/attention-converted-unread.png)

The conversion needs to know your libraries. If MetaMender finds none when it
starts (Kodi lists no video sources and the library has no items, or Kodi
does not answer), it tries again a few minutes later. Until the conversion
has run, MetaMender does not scan, and **Libraries** in the settings says
that your settings have not been moved yet.
