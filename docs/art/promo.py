"""MetaMender's promotional art: one TV episode as the scraper left it and the
same episode after MetaMender, drawn as two Kodi-style info cards.

build_art.py calls build(); it writes the add-on's fanart.jpg, the docs
banner and the GitHub social preview, and an animation of the repair (a GIF
for the README, an MP4 and its first frame for the landing page).

The episode is Severance, season 1, episode 3. Its still and the show's
backdrop come from TMDB's image server, which needs no API key; they are
other people's artwork, so they are downloaded into _temp/art-tmdb/ (git
ignores it) and never committed. The values on the "after" card are TMDB's
(title, air date, runtime, score and votes, the Dutch rating, the director);
the "before" card's first-week score, the frame grab (the still, blurred and
washed out) and the wording of the plot are made up for the picture.

Needs Pillow, fontconfig's fc-match (for Noto Sans Display, the wordmark's
font) and ffmpeg (for the animation).
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import urllib.request
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

AMBER = (245, 166, 35)
NAVY = (26, 29, 35)
CARD = (36, 40, 49)
WHITE = (244, 245, 247)
GREY = (150, 156, 166)
DIM = (92, 98, 108)
WAS = (120, 126, 138)
PLOT = (214, 217, 222)

TAGLINE_TOP = "No gaps. No stale scores."
TAGLINE_BOTTOM = "Age ratings you can trust."

TMDB_IMAGES = {
    "still.jpg": "https://image.tmdb.org/t/p/w780/yezUFOqLt0U3haSYc5gIBzfsPvo.jpg",
    "backdrop.jpg": "https://image.tmdb.org/t/p/w1280/ixgFmf1X59PUZam2qbAfskx2gQr.jpg",
}

SHOW_LINE = "Severance  ·  Season 1  ·  Episode 3"
BEFORE = {
    "title": "Episode 3",
    "meta": "24 Feb 2022",
    "score": "9.4", "votes": "12 votes",
    "age": "TV-MA", "age_label": "US rating",
    "plot": None,
    "credits": None,
}
AFTER = {
    "title": "In Perpetuity",
    "meta": "24 Feb 2022  ·  60 min",
    "score": "8.0", "votes": "151 votes",
    "age": "16", "age_label": "Kijkwijzer 16",
    "plot": ("On a team field trip Helly keeps fighting back, while a failing Petey "
             "tries to warn Mark about what Lumon is doing."),
    "credits": "Directed by Ben Stiller",
}
# What the "after" card says each repaired field used to be.
WAS_TEXT = {
    "title": "was “Episode 3”",
    "score": "was 9.4 from 12 votes",
    "age": "was TV-MA (US)",
    "thumb": "was a frame grab",
}


class Fonts:
    def __init__(self) -> None:
        self.bold = _font_file("Noto Sans Display:bold")
        self.regular = _font_file("Noto Sans Display:regular")

    def b(self, size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(self.bold, size)

    def r(self, size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(self.regular, size)


def _font_file(pattern: str) -> str:
    path = subprocess.run(["fc-match", "-f", "%{file}", pattern], check=True,
                          capture_output=True, text=True).stdout.strip()
    if "NotoSansDisplay" not in os.path.basename(path):
        raise SystemExit(f"Noto Sans Display not installed (fc-match gave {path})")
    return path


def fetch_images(cache: str) -> dict[str, str]:
    os.makedirs(cache, exist_ok=True)
    paths = {}
    for name, url in TMDB_IMAGES.items():
        path = os.path.join(cache, name)
        if not os.path.exists(path):
            with urllib.request.urlopen(url, timeout=30) as response:
                data = response.read()
            with open(path, "wb") as handle:
                handle.write(data)
        paths[name] = path
    return paths


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, line = [], ""
    for word in text.split():
        trial = (line + " " + word).strip()
        if draw.textlength(trial, font=font) <= width:
            line = trial
        else:
            lines.append(line)
            line = word
    return lines + [line]


def _frame_grab(still: Image.Image) -> Image.Image:
    """What Kodi's own thumbnail of the video file tends to look like: an odd
    corner of a frame, soft and washed out."""
    grab = still.crop((0, 0, still.width // 2, still.height // 2))
    grab = grab.filter(ImageFilter.GaussianBlur(6))
    grab = ImageEnhance.Contrast(grab).enhance(0.35)
    return ImageEnhance.Brightness(grab).enhance(1.25)


def card(images: dict[str, str], fonts: Fonts, scale: float, after: bool, was: bool = True,
         height: Optional[int] = None) -> Image.Image:
    """One episode's info card at 1000 units wide, times scale. The "after"
    card lists the old values under the new ones; with was=False it keeps
    their room but leaves them out, so the animation can fade them in without
    the card's lines moving. height (in units) makes the grey card the same
    size as the "after" card."""
    def s(v: float) -> int:
        return round(v * scale)

    data = AFTER if after else BEFORE
    old = WAS_TEXT if after else None
    was_colour = WAS if was else CARD
    w, h = s(1000), s(height or (500 if old else 430))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=s(26), fill=CARD + (255,),
                        outline=(AMBER if after else (60, 65, 75)) + (255,), width=max(2, s(3)))
    pad = s(36)
    tw, th = s(400), s(225)
    still = Image.open(images["still.jpg"]).convert("RGB")
    thumb = (still if after else _frame_grab(still)).resize((tw, th), Image.Resampling.LANCZOS)
    mask = Image.new("L", (tw, th), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, tw - 1, th - 1), radius=s(14), fill=255)
    img.paste(thumb, (pad, pad + s(16)), mask)
    d.text((pad, pad + s(16) + th + s(22)), SHOW_LINE, font=fonts.r(s(22)), fill=GREY, anchor="lt")
    small = fonts.r(s(20))
    if old:
        d.text((pad, pad + s(16) + th + s(58)), old["thumb"], font=small, fill=was_colour, anchor="lt")

    x = pad + tw + s(40)
    right = w - pad
    y = s(52)
    title_font = fonts.b(s(46))
    for line in _wrap(d, data["title"], title_font, right - x)[:2]:
        d.text((x, y), line, font=title_font, fill=WHITE, anchor="lt")
        y += s(58)
    if old:
        d.text((x, y), old["title"], font=small, fill=was_colour, anchor="lt")
        y += s(30)
    d.text((x, y + s(4)), data["meta"], font=fonts.r(s(24)), fill=GREY, anchor="lt")
    y += s(62)

    score_font = fonts.b(s(40))
    d.text((x, y), data["score"], font=score_font, fill=AMBER if after else WHITE, anchor="lt")
    sw = d.textlength(data["score"], font=score_font)
    d.text((x + sw + s(12), y + s(14)), data["votes"], font=fonts.r(s(22)), fill=GREY, anchor="lt")
    ax = x + s(220)
    short = len(data["age"]) <= 2
    box, bw = s(52), (s(52) if short else s(96))
    age_font = fonts.b(s(32 if short else 26))
    rect = (ax, y - s(4), ax + bw, y - s(4) + box)
    centre = (ax + bw // 2, y - s(4) + box // 2)
    if after:
        d.rounded_rectangle(rect, radius=s(10), fill=AMBER)
        d.text(centre, data["age"], font=age_font, fill=NAVY, anchor="mm")
    else:
        d.rounded_rectangle(rect, radius=s(10), outline=GREY, width=max(2, s(3)))
        d.text(centre, data["age"], font=age_font, fill=GREY, anchor="mm")
    d.text((ax + bw + s(12), y + s(14)), data["age_label"], font=fonts.r(s(22)), fill=GREY, anchor="lt")
    if old:
        d.text((x, y + s(56)), old["score"], font=small, fill=was_colour, anchor="lt")
        d.text((ax, y + s(56)), old["age"], font=small, fill=was_colour, anchor="lt")
        y += s(34)
    y += s(84)

    if data["plot"]:
        plot_font = fonts.r(s(25))
        for line in _wrap(d, data["plot"], plot_font, right - x)[:5]:
            d.text((x, y), line, font=plot_font, fill=PLOT, anchor="lt")
            y += s(36)
    else:
        for frac in (1.0, 0.92, 0.6):
            d.rounded_rectangle((x, y + s(8), x + int((right - x) * frac), y + s(22)), radius=s(7),
                                fill=(52, 57, 67))
            y += s(36)
        d.text((x, y + s(6)), "No plot", font=fonts.r(s(22)), fill=DIM, anchor="lt")
        y += s(36)
    y += s(24)
    if data["credits"]:
        d.text((x, y), data["credits"], font=fonts.r(s(23)), fill=GREY, anchor="lt")

    if not after:
        alpha = img.getchannel("A")
        rgb = ImageEnhance.Brightness(ImageEnhance.Color(img.convert("RGB")).enhance(0.15)).enhance(0.62)
        img = rgb.convert("RGBA")
        img.putalpha(alpha)
    return img


def _shadow(img: Image.Image, blur: int) -> Image.Image:
    layer = Image.new("RGBA", (img.width + blur * 4, img.height + blur * 4), (0, 0, 0, 0))
    layer.paste((0, 0, 0, 255), (blur * 2, blur * 2), img.getchannel("A").point(lambda v: 150 if v else 0))
    return layer.filter(ImageFilter.GaussianBlur(blur))


def _glow(img: Image.Image, blur: int) -> Image.Image:
    layer = Image.new("RGBA", (img.width + blur * 4, img.height + blur * 4), AMBER + (0,))
    layer.paste(AMBER + (255,), (blur * 2, blur * 2), img.getchannel("A").point(lambda v: 120 if v else 0))
    return layer.filter(ImageFilter.GaussianBlur(blur))


def _lift(canvas: Image.Image, img: Image.Image, pos: tuple[int, int], blur: int, glow: bool) -> None:
    """Paste a card with a drop shadow, and the amber glow for the "after" card."""
    canvas.alpha_composite(_shadow(img, blur), (pos[0] - blur * 2, pos[1] - blur * 2 + blur // 2))
    if glow:
        canvas.alpha_composite(_glow(img, blur), (pos[0] - blur * 2, pos[1] - blur * 2))
    canvas.alpha_composite(img, pos)


def _pulse(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int, amp: int, width: int) -> None:
    """A flat line with one heartbeat in the middle, as on the icon, ending in
    an arrow head."""
    mid = (x0 + x1) / 2
    u = (x1 - x0) / 10
    points = [(x0, y), (mid - 1.6 * u, y), (mid - 0.9 * u, y - amp * 0.45), (mid - 0.2 * u, y + amp),
              (mid + 0.6 * u, y - amp), (mid + 1.2 * u, y + amp * 0.3), (mid + 1.7 * u, y), (x1, y)]
    draw.line(points, fill=AMBER, width=width, joint="curve")
    r = width * 1.6
    draw.polygon([(x1 + r * 1.8, y), (x1 - r * 0.2, y - r * 1.4), (x1 - r * 0.2, y + r * 1.4)], fill=AMBER)


def backdrop(images: dict[str, str], size: tuple[int, int], darken: float) -> Image.Image:
    """The show's backdrop, cropped to fill, blurred and sunk into the navy."""
    w, h = size
    bg = Image.open(images["backdrop.jpg"]).convert("RGB")
    k = max(w / bg.width, h / bg.height)
    bg = bg.resize((math.ceil(bg.width * k), math.ceil(bg.height * k)), Image.Resampling.LANCZOS)
    left, top = (bg.width - w) // 2, (bg.height - h) // 2
    bg = bg.crop((left, top, left + w, top + h)).filter(ImageFilter.GaussianBlur(max(w, h) // 80))
    bg = ImageEnhance.Color(bg).enhance(0.6)
    return Image.blend(bg, Image.new("RGB", size, NAVY), darken).convert("RGBA")


def _heading(canvas: Image.Image, fonts: Fonts, mark: Image.Image, x: int, y: int, size: int,
             gap: float) -> None:
    """Wordmark with the tagline under it, the second half in amber."""
    canvas.alpha_composite(mark, (x, y))
    d = ImageDraw.Draw(canvas)
    font = fonts.b(size)
    ty = y + mark.height + int(size * gap)
    d.text((x + 2, ty), TAGLINE_TOP, font=font, fill=WHITE, anchor="lt")
    d.text((x + 2, ty + int(size * 1.2)), TAGLINE_BOTTOM, font=font, fill=AMBER, anchor="lt")


def _rule(canvas: Image.Image) -> None:
    ImageDraw.Draw(canvas).rectangle((0, canvas.height - 6, canvas.width, canvas.height), fill=AMBER)


def _label(canvas: Image.Image, fonts: Fonts, x: int, y: int, text: str, colour, size: int) -> None:
    ImageDraw.Draw(canvas).text((x, y), text.upper(), font=fonts.b(size), fill=colour, anchor="lb")


def side_by_side(images: dict[str, str], fonts: Fonts, wordmark: Callable[[int], Image.Image],
                 size: tuple[int, int], before_scale: float, after_scale: float,
                 before_pos: tuple[int, int], after_pos: tuple[int, int], mark_at: tuple[int, int],
                 mark_width: int, tagline_size: int, label_size: int, darken: float) -> Image.Image:
    """Both cards, the grey one on the left, joined by the pulse."""
    canvas = backdrop(images, size, darken)
    before = card(images, fonts, before_scale, after=False)
    after = card(images, fonts, after_scale, after=True)
    blur = max(8, int(30 * after_scale))
    _lift(canvas, before, before_pos, blur, glow=False)
    _lift(canvas, after, after_pos, blur, glow=True)
    lift = int(label_size * 0.5)
    _label(canvas, fonts, before_pos[0], before_pos[1] - lift, "As the scraper left it", GREY, label_size)
    _label(canvas, fonts, after_pos[0], after_pos[1] - lift, "After MetaMender", AMBER, label_size)
    d = ImageDraw.Draw(canvas)
    x0 = before_pos[0] + before.width + int(14 * after_scale)
    x1 = after_pos[0] - int(26 * after_scale)
    _pulse(d, x0, x1, before_pos[1] + before.height // 2, int(40 * after_scale), max(4, int(8 * after_scale)))
    _heading(canvas, fonts, wordmark(mark_width), mark_at[0], mark_at[1], tagline_size, 0.55)
    _rule(canvas)
    return canvas


def banner(images: dict[str, str], fonts: Fonts, wordmark: Callable[[int], Image.Image]) -> Image.Image:
    """1600x400 is too low for two cards: the "after" card alone, with the old
    values on it, beside the wordmark."""
    canvas = backdrop(images, (1600, 400), 0.74)
    after = card(images, fonts, 0.62, after=True)
    _lift(canvas, after, (1600 - after.width - 50, (400 - after.height) // 2 - 3), 18, glow=True)
    _heading(canvas, fonts, wordmark(560), 60, 70, 40, 1.0)
    _rule(canvas)
    return canvas


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


ANIMATION_SIZE = (1100, 640)


def animation(images: dict[str, str], fonts: Fonts, frames_dir: str, fps: int) -> int:
    """Write the frames of the repair: the grey card alone, an amber seam
    sweeping across it that leaves the mended card behind, the old values
    fading in, then back to the start for the loop. Only the card fills the
    frame: the README and the landing page put it under their own heading,
    and it has to stay readable on a phone. Returns the index of a frame
    showing the mended card, the still for players that do not play the
    video."""
    w, h = ANIMATION_SIZE
    scale = 1.0
    before = card(images, fonts, scale, after=False, height=500)
    plain = card(images, fonts, scale, after=True, was=False, height=500)
    mended = card(images, fonts, scale, after=True)
    cw, ch = mended.size
    pos = ((w - cw) // 2, 96)
    blur = 24
    glow = _glow(mended, blur)

    head = backdrop(images, (w, h), 0.76)
    head.alpha_composite(_shadow(mended, blur), (pos[0] - blur * 2, pos[1] - blur * 2 + blur // 2))

    hold_before, sweep, settle, hold_after, back = 1.0, 1.8, 0.6, 2.6, 0.5
    total = hold_before + sweep + settle + hold_after + back
    count = int(total * fps)
    for i in range(count):
        t = i / fps
        frame = head.copy()
        if t < hold_before:
            phase, p = "before", 0.0
        elif t < hold_before + sweep:
            phase, p = "sweep", _ease((t - hold_before) / sweep)
        elif t < total - back:
            phase, p = "after", _ease((t - hold_before - sweep) / settle)
        else:
            phase, p = "back", _ease((t - total + back) / back)

        if phase in ("after", "back"):
            strength = p if phase == "after" else 1 - p
            g = glow.copy()
            g.putalpha(g.getchannel("A").point(lambda v, k=strength: int(v * k)))
            frame.alpha_composite(g, (pos[0] - blur * 2, pos[1] - blur * 2))

        if phase == "before":
            frame.alpha_composite(before, pos)
        elif phase == "sweep":
            seam = int(cw * p)
            layer = before.copy()
            if seam > 0:
                layer.paste(plain.crop((0, 0, seam, ch)), (0, 0))
            frame.alpha_composite(layer, pos)
            sx = pos[0] + seam
            light = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            ImageDraw.Draw(light).rectangle((sx - 10, pos[1] - 16, sx + 10, pos[1] + ch + 16), fill=AMBER + (160,))
            frame.alpha_composite(light.filter(ImageFilter.GaussianBlur(12)))
            ImageDraw.Draw(frame).rectangle((sx - 2, pos[1] - 16, sx + 2, pos[1] + ch + 16), fill=AMBER)
        elif phase == "after":
            frame.alpha_composite(Image.blend(plain, mended, p), pos)
        else:
            frame.alpha_composite(Image.blend(mended, before, p), pos)

        grey = phase == "before" or (phase == "sweep" and p < 0.5) or (phase == "back" and p > 0.5)
        if grey:
            _label(frame, fonts, pos[0], pos[1] - 18, "As the scraper left it", GREY, 28)
        else:
            _label(frame, fonts, pos[0], pos[1] - 18, "After MetaMender", AMBER, 28)
        frame.convert("RGB").save(os.path.join(frames_dir, "f%04d.png" % i))
    return int((total - back - 0.5) * fps)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


def build(root: str, cache: str, wordmark: Callable[[int], Image.Image]) -> None:
    """Write fanart.jpg, docs/assets/banner.png, social-preview.png and
    before-after.gif, and the landing page's before-after.mp4 and its first
    still with the mended card (site/images/before-after.png). wordmark(width) gives the wordmark
    for dark backgrounds at that width."""
    images = fetch_images(cache)
    fonts = Fonts()
    assets = os.path.join(root, "docs", "assets")
    site = os.path.join(root, "site", "images")

    fanart = side_by_side(images, fonts, wordmark, (1920, 1080), 0.62, 0.9, (110, 470), (930, 400),
                          (110, 90), 760, 50, 26, 0.78)
    fanart.convert("RGB").save(os.path.join(root, "fanart.jpg"), "JPEG", quality=90, optimize=True)
    social = side_by_side(images, fonts, wordmark, (1280, 640), 0.44, 0.6, (60, 300), (640, 250),
                          (60, 50), 470, 33, 18, 0.74)
    social.convert("RGB").save(os.path.join(assets, "social-preview.png"), optimize=True)
    banner(images, fonts, wordmark).convert("RGB").save(os.path.join(assets, "banner.png"), optimize=True)

    fps = 25
    with tempfile.TemporaryDirectory() as frames:
        still = animation(images, fonts, frames, fps)
        pattern = os.path.join(frames, "f%04d.png")
        _ffmpeg("-framerate", str(fps), "-i", pattern, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-crf", "20", "-movflags", "+faststart", os.path.join(site, "before-after.mp4"))
        shutil.copyfile(os.path.join(frames, "f%04d.png" % still), os.path.join(site, "before-after.png"))
        palette = os.path.join(frames, "palette.png")
        scaled = "fps=15,scale=800:-1:flags=lanczos"
        _ffmpeg("-framerate", str(fps), "-i", pattern, "-vf", scaled + ",palettegen=stats_mode=diff", palette)
        _ffmpeg("-framerate", str(fps), "-i", pattern, "-i", palette, "-lavfi",
                scaled + "[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4",
                os.path.join(assets, "before-after.gif"))
