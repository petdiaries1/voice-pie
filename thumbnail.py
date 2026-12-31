#!/usr/bin/env python3
"""Make a 1280x720 YouTube thumbnail from your artwork and an optional headline.

Headline: *stars* make words red.
Style: "top" (default) puts the headline on one line in a black bar above the
picture, keeping your capitals. "right" or "left" put large capitals on that side
of the picture, where "|" starts a new line, and "gold" gives gold lettering.
"""
import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
FONT = ROOT / "fonts" / "PlayfairDisplay.ttf"
TOP_FONT = ROOT / "fonts" / "Newsreader.ttf"
TOP_RED = (236, 32, 26)
SIZE = (1280, 720)
IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".webp")
WHITE, RED = (250, 248, 242), (226, 42, 36)
GOLD_TOP, GOLD_BOTTOM = (255, 232, 160), (196, 142, 45)


def find_artwork(script):
    """The image saved next to a script with the same name, or None."""
    found = sorted(p for p in script.parent.iterdir()
                   if p.stem == script.stem and p.suffix.lower() in IMAGE_TYPES)
    if len(found) > 1:
        raise SystemExit(f"Keep only one image for {script.name}: {[p.name for p in found]}")
    return found[0] if found else None


def parse_headline(text, capitals=True):
    """[[(word, is_red), ...], ...], one list per line."""
    lines, red = [], False
    for raw in text.split("|"):
        words = []
        for token in raw.split():
            starts, ends = token.startswith("*"), token.rstrip(".,!?").endswith("*")
            red = red or starts
            word = token.replace("*", "")
            if capitals:
                word = word.upper()
            if word:
                words.append((word, red))
            if ends:
                red = False
        if words:
            lines.append(words)
    return lines


def load_font(size):
    font = ImageFont.truetype(str(FONT), size)
    font.set_variation_by_name("Black")
    return font


def fit(lines, max_width, max_height, biggest):
    """The largest font at which every line fits the box."""
    for size in range(biggest, 30, -2):
        font = load_font(size)
        widest = max(font.getlength(" ".join(w for w, _ in line)) for line in lines)
        if widest <= max_width and size * 1.08 * len(lines) <= max_height:
            return font, size
    raise SystemExit("The thumbnail text is too long. Use fewer words or more lines.")


def draw_lines(canvas, lines, font, size, top, anchor_x, align, gold):
    """Draw the headline with a soft shadow. align is "left", "right" or "center"."""
    placed = []
    for i, line in enumerate(lines):
        width = font.getlength(" ".join(w for w, _ in line))
        x = {"left": anchor_x, "right": anchor_x - width, "center": anchor_x - width / 2}[align]
        y = top + i * size * 1.08 + size * 0.54
        for word, red in line:
            placed.append((x, y, word, red))
            x += font.getlength(word + " ")

    shadow = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    pen = ImageDraw.Draw(shadow)
    for x, y, word, _ in placed:
        pen.text((x + 4, y + 6), word, font=font, anchor="lm", fill=(0, 0, 0, 230))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(6)))

    pen = ImageDraw.Draw(canvas)
    for x, y, word, red in placed:
        if gold and not red:
            mask = Image.new("L", SIZE, 0)
            ImageDraw.Draw(mask).text((x, y), word, font=font, anchor="lm", fill=255)
            box = mask.getbbox()
            ramp = Image.linear_gradient("L").resize((SIZE[0], box[3] - box[1]))
            shade = Image.new("L", SIZE, 0)
            shade.paste(ramp, (0, box[1]))
            colour = Image.composite(Image.new("RGBA", SIZE, GOLD_BOTTOM),
                                     Image.new("RGBA", SIZE, GOLD_TOP), shade)
            canvas.paste(colour, (0, 0), mask)
        else:
            pen.text((x, y), word, font=font, anchor="lm", fill=RED if red else WHITE)


def top_bar(source, words):
    """One line of headline in a black bar, with the picture filling the rest."""
    def font_at(size):
        font = ImageFont.truetype(str(TOP_FONT), size)
        font.set_variation_by_axes([700, 72])  # bold, display cut
        return font

    def width_of(font, line):
        return font.getlength(" ".join(w for w, _ in line))

    widest, narrowest, natural = 1244, 0.82, 0.92
    lines = [words]
    for size in range(146, 30, -2):
        font = font_at(size)
        if len(lines) == 1 and size < 92 and len(words) > 1:
            # Too long for one readable line: break it where the two halves are most even.
            cut = min(range(1, len(words)),
                      key=lambda i: max(width_of(font, words[:i]), width_of(font, words[i:])))
            lines = [words[:cut], words[cut:]]
        if max(width_of(font, line) for line in lines) * narrowest <= widest:
            break
    else:
        raise SystemExit("The thumbnail text is too long. Use fewer words.")

    step = round(size * 0.98)
    bar = step * len(lines) + round(size * 0.14)
    canvas = Image.new("RGB", SIZE, (0, 0, 0))
    canvas.paste(ImageOps.fit(source.convert("RGB"), (SIZE[0], SIZE[1] - bar), Image.LANCZOS,
                              centering=(0.5, 0.25)), (0, bar))
    for i, line in enumerate(lines):
        layer = Image.new("RGBA", (int(width_of(font, line)) + 20, bar), (0, 0, 0, 0))
        pen, x = ImageDraw.Draw(layer), 10
        for word, red in line:
            pen.text((x, round(size * 0.8) + i * step), word, font=font, anchor="ls",
                     fill=TOP_RED if red else WHITE)
            x += font.getlength(word + " ")
        squeeze = min(natural, widest / width_of(font, line))
        layer = layer.resize((round(layer.width * squeeze), bar), Image.LANCZOS)
        canvas.paste(layer, ((SIZE[0] - layer.width) // 2, 0), layer)
    return canvas.convert("RGBA")


def make_thumbnail(artwork, out_path, text="", style=""):
    """Write a JPEG under YouTube's 2 MB limit. Without text the artwork is only resized."""
    source = ImageOps.exif_transpose(Image.open(artwork))
    if source.width < SIZE[0] or source.height < SIZE[1]:
        print(f"::warning::{artwork.name} is {source.width}x{source.height}; "
              "1280x720 or larger will look sharper.")
    canvas = ImageOps.fit(source.convert("RGBA"), SIZE, Image.LANCZOS)

    words = style.lower().split()
    unknown = set(words) - {"top", "banner", "left", "right", "gold"}
    if unknown:
        raise SystemExit(f"Unknown thumbnail_style: {' '.join(sorted(unknown))}")
    on_side = bool({"left", "right", "gold"} & set(words))
    lines = parse_headline(text, capitals=on_side)
    if lines and not on_side:
        canvas = top_bar(source, [(word.replace("'", "\u2019"), red) for line in lines for word, red in line])
    elif lines:
        gold = "gold" in words
        left = "left" in words
        fade = Image.linear_gradient("L").rotate(90 if not left else -90).resize((820, SIZE[1]))
        dark = Image.new("RGBA", (820, SIZE[1]), (0, 0, 0, 0))
        dark.putalpha(fade.point(lambda v: min(200, int(v * 1.2))))
        canvas.alpha_composite(dark, (0 if left else SIZE[0] - 820, 0))
        font, size = fit(lines, 640, 620, 170)
        top = (SIZE[1] - size * 1.08 * len(lines)) / 2
        draw_lines(canvas, lines, font, size, top, 60 if left else SIZE[0] - 60,
                   "left" if left else "right", gold)

    for quality in (92, 85, 75, 65):
        canvas.convert("RGB").save(out_path, "JPEG", quality=quality, optimize=True)
        if out_path.stat().st_size < 2_000_000:
            return
    raise SystemExit("Could not make the thumbnail smaller than 2 MB.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artwork", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--text", default="")
    parser.add_argument("--style", default="")
    args = parser.parse_args()
    make_thumbnail(args.artwork, args.out, args.text, args.style)


if __name__ == "__main__":
    main()
