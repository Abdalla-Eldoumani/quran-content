"""Frame overlays for the recitation videos.

Every overlay is a transparent 1080x1920 PNG holding a navy panel framed by a
gold double rule: the Arabic chunk, a footer with the surah and reference, and
(for planned reels) a second panel carrying the English translation and its
credit. Arabic is drawn from the logical source string and shaped by Raqm
(HarfBuzz and FriBiDi), never pre-shaped, so letter joining and bidi order come
from one engine. All text sits above y=1560 so platform controls never cover it.
"""

import os
import unicodedata
from collections import namedtuple
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, features

WIDTH = 1080
HEIGHT = 1920
FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
ARABIC_FONT_PATH = os.path.join(FONTS_DIR, "Amiri-Regular.ttf")
LATIN_FONT_PATH = os.path.join(FONTS_DIR, "OpenSans-Regular.ttf")

NAVY = (10, 15, 28)
GOLD = (212, 168, 67)
IVORY = (245, 241, 232)
PANEL_ALPHA = 209  # about 82%
PANEL_FILL = NAVY + (PANEL_ALPHA,)

ARABIC_SIZE = 72
FOOTER_ARABIC_SIZE = 34
FOOTER_LATIN_SIZE = 26
CREDIT_SIZE = 22
TRANSLATION_SIZE = 44
TRANSLATION_FLOOR = 28
TRANSLATION_STEP = 2

PANEL_X0 = 54
PANEL_X1 = WIDTH - 54
PANEL_PAD_X = 44
TEXT_WIDTH = PANEL_X1 - PANEL_X0 - 2 * PANEL_PAD_X
PANEL_GAP = 28
SAFE_TOP = 220
SAFE_BOTTOM = 1560  # the bottom 360px belongs to the platform's caption and buttons
DAILY_CENTER_Y = 880

_ARABIC_PAD_TOP = 60  # clears the ornament row at the top of the panel
_ARABIC_PAD_BOTTOM = 28
_INK_MARGIN_UP = 4
_INK_MARGIN_DOWN = 6
_FOOTER_GAP = 20
_FOOTER_HEIGHT = 66
_TRANS_PAD_TOP = 30
_TRANS_PAD_BOTTOM = 22
_CREDIT_BLOCK = 61  # gap, rule and the credit line

_RTL = {"direction": "rtl", "language": "ar"}

Frame = namedtuple("Frame", "arabic_box trans_box ink")
Ink = namedtuple("Ink", "up down")
Footer = namedtuple("Footer", "surah_name_ar surah_name ref")


def require_text_layout():
    """Raise unless Pillow has Raqm with FriBiDi and HarfBuzz.

    Without them Pillow falls back to its basic layout with only a warning, and
    Arabic comes out disconnected and in the wrong order.
    """
    missing = [name for name in ("raqm", "fribidi", "harfbuzz") if not features.check(name)]
    if missing:
        raise RuntimeError(
            f"Pillow has no {', '.join(missing)} support, which Arabic text needs. "
            "Run on Linux with libfribidi0 installed (Pillow's wheels bundle the rest), "
            "on macOS with `brew install fribidi`, or under WSL. Native Windows needs a "
            "fribidi.dll on the DLL search path, so use WSL or the CI workflow there."
        )


@lru_cache(maxsize=None)
def _font(path, size):
    return ImageFont.truetype(path, size)


def _arabic_font(size=ARABIC_SIZE):
    return _font(ARABIC_FONT_PATH, size)


def _latin_font(size):
    return _font(LATIN_FONT_PATH, size)


_scratch = ImageDraw.Draw(Image.new("RGBA", (1, 1)))


def drawn_marks(text):
    """The verse with the mushaf's sukoon, for drawing only.

    quran.com writes the sukoon as U+0652, and the font draws that as a circle.
    In the mushaf a circle is on a letter that isn't said.
    """
    return text.replace("\u0652", "\u06e1")


def arabic_width(text, font):
    return _scratch.textlength(drawn_marks(text), font=font, **_RTL)


# ── Arabic text ──────────────────────────────────────────────────────────────

def word_units(text):
    """Split into words, keeping each pause or ayah mark with the word before it.

    A waqf or ayah-end mark is a token of its own in the source text but has no
    meaning apart from its word, so it must never start a chunk or a line. The
    spaces in the source are kept, so joining the units with a space returns the
    source text exactly.
    """
    units = []
    for token in text.split():
        has_letter = any(unicodedata.category(c).startswith("L") for c in token)
        if has_letter or not units:
            units.append(token)
        else:
            units[-1] += " " + token
    return units


def wrap_arabic(text, font=None, max_width=TEXT_WIDTH):
    """Greedy line wrap on word units; each line is a slice of the logical text."""
    font = font or _arabic_font()
    lines, current = [], []
    for unit in word_units(text):
        trial = " ".join(current + [unit])
        if current and arabic_width(trial, font) > max_width:
            lines.append(" ".join(current))
            current = [unit]
        else:
            current.append(unit)
    if current:
        lines.append(" ".join(current))
    return lines


def default_ink():
    """Room above and below the baseline for an ordinary line of vowelled text."""
    ascent, descent = _arabic_font().getmetrics()
    return Ink(ascent + 13, descent - 1)


def measure_ink(lines):
    """Room one line needs above and below its baseline so no mark is clipped or collides.

    Pause signs and small high letters rise well above ordinary vowels (about
    128px against 88px at the 72px size), so the lines of a video are measured
    and the panel is sized for the tallest of them. The result is never smaller
    than default_ink(), which keeps videos without tall marks on the standard
    geometry.
    """
    font = _arabic_font()
    boxes = [font.getbbox(drawn_marks(line), anchor="ms", **_RTL) for line in lines]
    base = default_ink()
    return Ink(max(base.up, max(-box[1] for box in boxes) + _INK_MARGIN_UP),
               max(base.down, max(box[3] for box in boxes) + _INK_MARGIN_DOWN))


def _arabic_pitch(ink=None):
    ink = ink or default_ink()
    return ink.up + ink.down


def arabic_panel_height(line_count, ink=None):
    return (_ARABIC_PAD_TOP + line_count * _arabic_pitch(ink) + _FOOTER_GAP
            + _FOOTER_HEIGHT + _ARABIC_PAD_BOTTOM)


# ── English translation ──────────────────────────────────────────────────────

def _latin_pitch(size):
    return round(size * 1.4)


@lru_cache(maxsize=None)
def _draws_nothing(font_path, char):
    img = Image.new("L", (160, 160), 0)
    ImageDraw.Draw(img).text((20, 20), char, font=_font(font_path, 44), fill=255)
    return img.getbbox() is None


def require_drawable(text, font_path=LATIN_FONT_PATH):
    """Raise if the font would draw part of the text as nothing.

    Open Sans has no glyph for a few characters the Saheeh International text
    uses (the ayn sign and the salla Allahu alayhi wa sallam ligature), and
    Pillow draws them as blank space, so a word would silently lose a letter.
    Letters with a dot below are fine: HarfBuzz composes them from a base letter
    and a combining mark, which the font does have.
    """
    missing = sorted({c for c in text
                      if unicodedata.category(c)[0] not in "CZ" and _draws_nothing(font_path, c)})
    if missing:
        listed = ", ".join(f"U+{ord(c):04X}" for c in missing)
        raise RuntimeError(
            f"{os.path.basename(font_path)} cannot draw {listed}; the translation would lose "
            "those characters. Pick another passage, or add a font that covers them."
        )


def wrap_latin(text, font, max_width=TEXT_WIDTH):
    lines, current = [], []
    for word in text.split():
        trial = " ".join(current + [word])
        if current and font.getlength(trial) > max_width:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return lines


def translation_text_budget(max_arabic_lines, ink=None):
    """Height left for translation text once the Arabic panel and chrome are placed."""
    band = SAFE_BOTTOM - SAFE_TOP
    chrome = _TRANS_PAD_TOP + _CREDIT_BLOCK + _TRANS_PAD_BOTTOM
    return band - arabic_panel_height(max_arabic_lines, ink) - PANEL_GAP - chrome


def fit_translation_pages(text, budget):
    """Choose a font size and page the text so every page fits the budget.

    Returns (size, pages) where each page is a list of lines. The largest size
    from 44px down to the 28px floor whose wrapped text fits one page wins. If
    even the floor overflows, whole lines are split across pages.
    """
    require_drawable(text)
    size = TRANSLATION_SIZE
    while size >= TRANSLATION_FLOOR:
        lines = wrap_latin(text, _latin_font(size))
        if len(lines) * _latin_pitch(size) <= budget:
            return size, [lines]
        size -= TRANSLATION_STEP
    lines = wrap_latin(text, _latin_font(TRANSLATION_FLOOR))
    per_page = max(1, budget // _latin_pitch(TRANSLATION_FLOOR))
    return TRANSLATION_FLOOR, [lines[i:i + per_page] for i in range(0, len(lines), per_page)]


def translation_panel_height(line_count, size):
    return _TRANS_PAD_TOP + line_count * _latin_pitch(size) + _CREDIT_BLOCK + _TRANS_PAD_BOTTOM


# ── Layout ───────────────────────────────────────────────────────────────────

def make_frame(max_arabic_lines, translation_height=None, ink=None):
    """Place the panels once for a whole video so the frame never moves.

    Without a translation the Arabic panel is centered a little above the middle.
    With one, the Arabic panel and translation panel are centered together in the
    safe band. ink is the video's measured line extent (see measure_ink).
    """
    ink = ink or default_ink()
    arabic_h = arabic_panel_height(max_arabic_lines, ink)
    if translation_height is None:
        y0 = round(DAILY_CENTER_Y - arabic_h / 2)
        return Frame((PANEL_X0, y0, PANEL_X1, y0 + arabic_h), None, ink)
    group = arabic_h + PANEL_GAP + translation_height
    band = SAFE_BOTTOM - SAFE_TOP
    if group > band:
        raise ValueError(f"panels need {group}px but the safe band is {band}px")
    y0 = SAFE_TOP + (band - group) // 2
    arabic_box = (PANEL_X0, y0, PANEL_X1, y0 + arabic_h)
    trans_y0 = arabic_box[3] + PANEL_GAP
    return Frame(arabic_box, (PANEL_X0, trans_y0, PANEL_X1, trans_y0 + translation_height), ink)


# ── Drawing ──────────────────────────────────────────────────────────────────

def _double_rule(draw, box):
    x0, y0, x1, y1 = box
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=GOLD + (255,), width=3)
    draw.rectangle((x0 + 9, y0 + 9, x1 - 10, y1 - 10), outline=GOLD + (255,), width=1)


def _khatam(draw, cx, cy, r):
    """Eight-pointed star made of two overlapping squares, in gold outline."""
    square = [(-r, -r), (r, -r), (r, r), (-r, r)]
    diamond = [(0, -round(r * 1.41)), (round(r * 1.41), 0), (0, round(r * 1.41)), (-round(r * 1.41), 0)]
    for shape in (square, diamond):
        draw.polygon([(cx + x, cy + y) for x, y in shape], outline=GOLD + (255,), width=2)


def _diamond(draw, cx, cy, r=5):
    draw.polygon([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)], fill=GOLD + (255,))


def _text(draw, x, baseline, text, font, **extra):
    draw.text((x, baseline), text, font=font, fill=IVORY + (255,), anchor="ms", **extra)


def _draw_arabic_panel(draw, box, line_count, lines, footer, ink):
    x0, y0, x1, y1 = box
    cx = (x0 + x1) // 2
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=PANEL_FILL)
    _double_rule(draw, box)

    star_y = y0 + 34
    _khatam(draw, cx, star_y, 14)
    for sign in (-1, 1):
        draw.line((cx + sign * 36, star_y, cx + sign * 150, star_y), fill=GOLD + (255,), width=1)

    font = _arabic_font()
    pitch = _arabic_pitch(ink)
    block_h = len(lines) * pitch
    top = y0 + _ARABIC_PAD_TOP + (line_count * pitch - block_h) // 2
    for i, line in enumerate(lines):
        _text(draw, cx, top + i * pitch + ink.up, drawn_marks(line), font, **_RTL)

    rule_y = y0 + _ARABIC_PAD_TOP + line_count * pitch + _FOOTER_GAP
    draw.line((x0 + 90, rule_y, x1 - 91, rule_y), fill=GOLD + (255,), width=1)
    _draw_footer(draw, cx, rule_y + 46, footer)


def _draw_footer(draw, cx, baseline, footer):
    ar_font = _arabic_font(FOOTER_ARABIC_SIZE)
    lat_font = _latin_font(FOOTER_LATIN_SIZE)
    runs = [(footer.surah_name_ar, ar_font, _RTL),
            (footer.surah_name, lat_font, {}),
            (footer.ref, lat_font, {})]
    widths = [arabic_width(t, f) if kw else lat_font.getlength(t) for t, f, kw in runs]
    gap = 44
    total = sum(widths) + gap * (len(runs) - 1)
    if total > TEXT_WIDTH:
        raise ValueError(f"footer is {total:.0f}px wide, over the {TEXT_WIDTH}px panel text width")
    x = cx - total / 2
    for i, ((text, font, kw), width) in enumerate(zip(runs, widths)):
        _text(draw, x + width / 2, baseline, text, font, **kw)
        x += width
        if i < len(runs) - 1:
            _diamond(draw, round(x + gap / 2), baseline - 9)
            x += gap


def _draw_translation_panel(draw, box, lines, size, credit):
    x0, y0, x1, y1 = box
    cx = (x0 + x1) // 2
    draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=PANEL_FILL)
    draw.rectangle((x0 + 4, y0 + 4, x1 - 5, y1 - 5), outline=GOLD + (255,), width=1)

    font = _latin_font(size)
    ascent, descent = font.getmetrics()
    pitch = _latin_pitch(size)
    # The panel is as tall as the video's tallest page, so a shorter page is
    # centred in the space above the credit instead of hugging the top edge.
    region = (y1 - _TRANS_PAD_BOTTOM - _CREDIT_BLOCK) - (y0 + _TRANS_PAD_TOP)
    top = y0 + _TRANS_PAD_TOP + (region - len(lines) * pitch) // 2
    for i, line in enumerate(lines):
        baseline = top + i * pitch + (pitch - ascent - descent) // 2 + ascent
        _text(draw, cx, baseline, line, font)

    rule_y = y1 - _TRANS_PAD_BOTTOM - 30 - 12
    draw.line((x0 + 90, rule_y, x1 - 91, rule_y), fill=GOLD + (255,), width=1)
    credit_font = _latin_font(CREDIT_SIZE)
    _text(draw, cx, rule_y + 12 + 22, credit, credit_font)


def render_overlay(dest, frame, line_count, lines, footer, translation=None):
    """Write one overlay PNG.

    line_count is the video's maximum line count (it sets the panel height);
    lines are this chunk's wrapped Arabic lines. translation, for planned reels,
    is (lines, font_size, credit).
    """
    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    _draw_arabic_panel(draw, frame.arabic_box, line_count, lines, footer, frame.ink)
    if translation is not None:
        trans_lines, size, credit = translation
        _draw_translation_panel(draw, frame.trans_box, trans_lines, size, credit)
    img.save(dest, "PNG")
