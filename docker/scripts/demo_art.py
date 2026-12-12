#!/usr/bin/env python3
"""Draw the invented posters and fanart the picker screenshot scenes show.

Development only. The art picker lists images from TMDB and fanart.tv; a
screenshot must neither fetch them nor show anyone's real artwork, so the
helper add-on lists these drawings instead. Writes JPEGs into
screenshot_helper/media/ with ImageMagick (convert); the output is
committed, so run this only to change the drawings.

    demo_art.py
"""
from __future__ import annotations

import subprocess
from pathlib import Path

MEDIA = Path(__file__).resolve().parent / "screenshot_helper" / "media"

# name: (width, height, sky top, sky bottom, sea, title, subtitle)
ART = {
    "poster-nl-1": (340, 500, "#1B2A4A", "#E8925A", "#0E1A2E",
                    "De Vuurtoren-\nwachter", "COLLECTIE"),
    "poster-nl-2": (340, 500, "#0F3B3A", "#9BC9B0", "#0A2423",
                    "De Vuurtoren-\nwachter", "DE COLLECTIE"),
    "poster-none-1": (340, 500, "#2A1B4A", "#F2B36B", "#140E2E", "", ""),
    "poster-none-2": (340, 500, "#3A2E1A", "#D9C27A", "#1E170C", "", ""),
    "poster-en-1": (340, 500, "#232A33", "#7FA3C2", "#11161C",
                    "The Lighthouse\nKeeper", "COLLECTION"),
    "fanart-none-1": (770, 433, "#1B2A4A", "#E8925A", "#0E1A2E", "", ""),
    "fanart-none-2": (770, 433, "#0F3B3A", "#9BC9B0", "#0A2423", "", ""),
    "fanart-nl-1": (770, 433, "#2A1B4A", "#F2B36B", "#140E2E",
                    "De Vuurtorenwachter", ""),
    "fanart-en-1": (770, 433, "#232A33", "#7FA3C2", "#11161C",
                    "The Lighthouse Keeper", ""),
}


def draw(name: str, spec: tuple) -> None:
    width, height, top, bottom, sea, title, subtitle = spec
    horizon = int(height * 0.68)
    # The lighthouse stands on the right third, its lamp just under the
    # title area so the text never covers it.
    x = int(width * 0.68)
    tower = max(10, width // 34)
    base = horizon + 6
    lamp = int(height * 0.42)
    command = [
        "convert", "-size", f"{width}x{height}", f"gradient:{top}-{bottom}",
        "-fill", sea, "-draw", f"rectangle 0,{horizon} {width},{height}",
        "-fill", "#0B0B0F",
        "-draw", (f"polygon {x - tower},{base} {x + tower},{base} "
                  f"{x + tower // 2},{lamp} {x - tower // 2},{lamp}"),
        "-draw", f"rectangle {x - tower},{lamp - tower} {x + tower},{lamp}",
        "-fill", "#FFE9A8",
        "-draw", f"circle {x},{lamp - tower // 2} {x + tower // 2},{lamp - tower // 2}",
    ]
    if title:
        size = width // 9 if height > width else width // 18
        command += ["-font", "Helvetica-Bold", "-pointsize", str(size), "-fill", "#F5F1E8",
                    "-gravity", "north", "-annotate", f"+0+{height // 14}", title]
    if subtitle:
        command += ["-font", "Helvetica", "-pointsize", str(width // 20), "-fill", "#F5F1E8",
                    "-gravity", "south", "-annotate", f"+0+{height // 14}", subtitle]
    command += ["-strip", "-quality", "85", str(MEDIA / f"{name}.jpg")]
    subprocess.run(command, check=True)


def main() -> None:
    MEDIA.mkdir(exist_ok=True)
    for name, spec in ART.items():
        draw(name, spec)


if __name__ == "__main__":
    main()
