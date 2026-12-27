"""The text on the screen.

The ayah stands on the footage in the letters of the Madinah mushaf, white, and one small line
under it names the passage. Between the letters and the footage there is an even layer of black
and nothing else. Every word is drawn once, at its place in its line, and after that only its
strength changes, so a word can't move when the reciter gets to it.

The Arabic is api.quran.com's text_qpc_hafs, the text that belongs to the King Fahd Complex's
Hafs font, and it's drawn as it came. Raqm (HarfBuzz and FriBiDi) joins the letters while it
draws, so the text is never shaped beforehand.
"""

import os
import re
import unicodedata
from bisect import bisect_right
from collections import namedtuple
from functools import lru_cache
from itertools import pairwise
from math import ceil, inf
from operator import add, attrgetter

from PIL import Image, ImageChops, ImageDraw, ImageFont, features

WIDTH = 1080
HEIGHT = 1920
FPS = 30
FONTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
ARABIC_FONT_PATH = os.path.join(FONTS_DIR, "UthmanicHafs_V22.ttf")
LATIN_FONT_PATH = os.path.join(FONTS_DIR, "GentiumBookPlus-Regular.ttf")

SAFE_TOP = 220
SAFE_BOTTOM = 1560  # the bottom 360px belongs to the platform's caption and buttons
TEXT_BOTTOM = 1410  # leaves room for the last line
TEXT_HEIGHT = TEXT_BOTTOM - SAFE_TOP
LAST_LINE_Y = 1500
LINE_WIDTH = 960

MAX_SIZE = 210
MIN_SIZE = 130
SIZE_STEP = 2
LARGE = 164  # letters above this size stand in one or two lines
LINE_PITCH = 1.83  # the most that a line takes, in parts of the size
LAST_LINE_ARABIC_SIZE = 50
LAST_LINE_LATIN_SIZE = 40
LAST_LINE_GAP = 34
TRANSLATION_SIZE = 46
TRANSLATION_FLOOR = 40
TRANSLATION_STEP = 2
TRANSLATION_GAP = 56
ROOM_ABOVE_TRANSLATION = 870  # what the ayah may take of TEXT_HEIGHT when it's translated

WAITING = 0.45  # how white a word is before it's recited
RISE_S = 0.25
FADE_OUT_S = 0.15
FADE_IN_S = 0.20

CONTRAST = 7.0  # white letters against the brightest spot behind them
SPOT = 8  # the size of such a spot in pixels, about as wide as a thin stroke

_RTL = {"direction": "rtl", "language": "ar"}
# Without the three dots (U+06DB). They come in pairs, and a reciter stops at one of the two at most.
_PAUSE_SIGNS = frozenset("\u06d6\u06d7\u06d8\u06da")
# What needs the next word, by its letters: up to three of them after an "and" or "so", a form of
# "say", "those who", "O you", "so that not", and the words that end like "only" and "whenever".
_UNFINISHED = re.compile("^[\u0648\u0641]?.{0,3}$|\u0642[\u0627\u0648\u064a]?\u0644|\u0644[\u0630\u062a]\u064a"
                         "|\u0623\u064a\u0647\u0627|\u0644\u0626\u0644\u0627|[\u0644\u0646]\u0645\u0627$")
_EXCEPT = "\u0625\u0644\u0627"
# An article at the beginning, or a pronoun or plural at the end: such a word can close a page.
_CLOSED = re.compile("^[\u0648\u0641\u0628\u0643]?(\u0671\u0644|\u0644\u0644)"
                     "|[\u0647\u0643]$|[\u0627\u0648\u064a]\u0646$")
_SHORT_VOWELS = frozenset("\u064e\u064f\u0650")

Footer = namedtuple("Footer", "surah_name_ar surah_name ref")
Mark = namedtuple("Mark", "mask x y start")  # letters in their place; start None means lit from the beginning
Page = namedtuple("Page", "turn marks")  # what is on the screen together, and when it comes on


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


def _arabic_font(size):
    return _font(ARABIC_FONT_PATH, size)


def _latin_font(size):
    return _font(LATIN_FONT_PATH, size)


# ── The ayah's words and lines ───────────────────────────────────────────────

def word_units(text):
    """Split an ayah into words, keeping a sign that stands by itself with its word.

    The sign at the start of a quarter opens the ayah and goes with the word after it.
    Any other goes with the word before. Joining the units with a space returns the
    text exactly.
    """
    units, opening = [], ""
    for token in text.split(" "):
        if any(unicodedata.category(c).startswith("L") for c in token):
            units.append(opening + token)
            opening = ""
        elif units:
            units[-1] += " " + token
        else:
            opening += token + " "
    return units


def has_pause_sign(unit):
    """Whether the mushaf marks a place to stop on this word."""
    return not _PAUSE_SIGNS.isdisjoint(unit)


def letters(unit):
    """A word without its signs."""
    return "".join(c for c in unit if unicodedata.category(c) == "Lo")


def leans_on(unit, after):
    """Whether a page that ended between these two words could say something the ayah doesn't.

    "There is no god" without "except Allah" is the worst of them. So "except" stays with what
    comes before it, and a little word or a form of "say" with what comes after it.
    """
    return letters(after) == _EXCEPT or bool(_UNFINISHED.search(letters(unit)))


def runs_on(unit):
    """Whether a word looks like the first half of something like "the way of Allah".

    Without the article and with a short vowel at its end, it mostly belongs to the next word.
    """
    own = letters(unit)
    return bool(own) and not _CLOSED.search(own) and not _SHORT_VOWELS.isdisjoint(unit[unit.rindex(own[-1]):])


@lru_cache(maxsize=None)
def _advance(text, size):
    return _arabic_font(size).getlength(text, **_RTL)


def line_width(units, size):
    # the font sets a word the same way alone and in a line, so widths add up
    return sum(_advance(unit, size) for unit in units) + (len(units) - 1) * _advance(" ", size)


def set_lines(units, size):
    """Break a page into as few lines as the width allows, or None if a word is wider than that.

    Lines are filled from the top like in a mushaf, as long as that doesn't leave
    a short word alone on the last one.
    """
    best = {0: ((0, 0, 0), ())}  # for the first 0, 1, 2 ... words: how good the best lines are, and where they start
    space = _advance(" ", size)
    for end in range(1, len(units) + 1):
        width = -space
        for start in range(end - 1, -1, -1):
            width += space + _advance(units[start], size)
            if width > LINE_WIDTH or start not in best:
                break
            (count, short, slack), starts = best[start]
            if end < len(units):
                slack += (LINE_WIDTH - width) ** 2
            elif start:
                short = width < LINE_WIDTH / 3
            rank = (count + 1, short, slack)
            if end not in best or rank < best[end][0]:
                best[end] = (rank, (*starts, start))
    if len(units) not in best:
        return None
    return [units[i:j] for i, j in pairwise((*best[len(units)][1], len(units)))]


def _most_lines(size, room):
    return 2 if size > LARGE else int((room - 1.8 * size) / (LINE_PITCH * size)) + 1


def fits_a_page(units, size, room=TEXT_HEIGHT):
    """Whether these words can be on the screen together, in a place that is room pixels high."""
    lines = set_lines(units, size)
    return lines is not None and len(lines) <= _most_lines(size, room)


def _pages_needed(units, size, room):
    count, first = 1, 0
    for i in range(1, len(units) + 1):
        if not fits_a_page(units[first:i], size, room):
            if first == i - 1:
                return inf
            count, first = count + 1, i - 1
    return count


def choose_size(phrases, room=TEXT_HEIGHT):
    """The largest size at which a video needs the fewest pages.

    A phrase is what the mushaf writes between two pause signs. Only one that is
    too long at every size has to be cut.
    """
    return min(range(MAX_SIZE, MIN_SIZE - 1, -SIZE_STEP),
               key=lambda size: sum(_pages_needed(phrase, size, room) for phrase in phrases))


# ── Drawing letters in their place ───────────────────────────────────────────

def _mark(text, font, x, baseline, start=None, anchor="ls", **layout):
    """Draw a piece of text once, cut to its ink, with its corner in the frame."""
    left, top, right, bottom = (round(v) for v in font.getbbox(text, anchor=anchor, **layout))
    mask = Image.new("L", (right - left + 2, bottom - top + 2), 0)
    ImageDraw.Draw(mask).text((1 - left, 1 - top), text, font=font, fill=255, anchor=anchor, **layout)
    return Mark(mask, round(x) + left - 1, round(baseline) + top - 1, start)


def line_pitch(pages, size):
    """The distance between baselines that keeps every sign of a video clear of the next line."""
    font = _arabic_font(size)
    pitch = 1.5 * size
    for lines in pages:
        boxes = [font.getbbox(" ".join(line), anchor="rs", **_RTL) for line in lines]
        for upper, lower in pairwise(boxes):
            pitch = max(pitch, upper[3] - lower[1] + 0.06 * size)
    return round(pitch)


def ayah_height(pages, size, pitch):
    """The height the longest page of a video takes, signs included."""
    return round((max(map(len, pages)) - 1) * pitch + 1.8 * size)


def ayah_marks(lines, starts, size, pitch, center_y):
    """Place the words of a page. starts holds the moment each word is recited."""
    font = _arabic_font(size)
    starts = iter(starts)
    # the letters themselves sit about 0.3 of the size above their baseline
    baseline = center_y + 0.3 * size - (len(lines) - 1) / 2 * pitch
    marks = []
    for line in lines:
        right = (WIDTH + line_width(line, size)) / 2
        for unit in line:
            marks.append(_mark(unit, font, right, baseline, next(starts), anchor="rs", **_RTL))
            right -= _advance(unit, size) + _advance(" ", size)
        baseline += pitch
    return marks


def last_line_marks(footer, credit=None):
    """The one small line: the passage in Latin letters, then the surah's name in Arabic."""
    arabic, latin = _arabic_font(LAST_LINE_ARABIC_SIZE), _latin_font(LAST_LINE_LATIN_SIZE)
    passage = f"{footer.surah_name} {footer.ref}" + (f", {credit}" if credit else "")
    latin_width = latin.getlength(passage)
    total = latin_width + LAST_LINE_GAP + _advance(footer.surah_name_ar, LAST_LINE_ARABIC_SIZE)
    if total > LINE_WIDTH:
        raise ValueError(f"the last line is {total:.0f}px wide, over {LINE_WIDTH}px")
    left = (WIDTH - total) / 2
    return [_mark(passage, latin, left, LAST_LINE_Y),
            _mark(footer.surah_name_ar, arabic, left + total, LAST_LINE_Y, anchor="rs", **_RTL)]


# ── English translation (planned reels) ──────────────────────────────────────

def _latin_pitch(size):
    return round(size * 1.4)


def _latin_ink(text):
    img = Image.new("L", (200, 200), 0)
    ImageDraw.Draw(img).text((50, 50), text, font=_latin_font(44), fill=255)
    return img.tobytes()


@lru_cache(maxsize=None)
def _has_no_letter_for(char):
    # a missing letter comes out blank or as the font's empty box, which U+FFFF always gets
    ink = _latin_ink(char)
    return not any(ink) or ink == _latin_ink("\uffff")


def require_drawable(text):
    """Raise if the font has no letter for part of the text, so a word never loses one silently.

    The Saheeh International text has the sallallahu alayhi wa sallam ligature in
    34 ayahs, and Gentium doesn't.
    """
    missing = sorted({c for c in text
                      if unicodedata.category(c)[0] not in "CZ" and _has_no_letter_for(c)})
    if missing:
        listed = ", ".join(f"U+{ord(c):04X}" for c in missing)
        raise RuntimeError(
            f"{os.path.basename(LATIN_FONT_PATH)} cannot draw {listed}; the translation would lose "
            "those characters. Pick another passage, or add a font that covers them."
        )


@lru_cache(maxsize=None)
def _latin_advance(text, size):
    return _latin_font(size).getlength(text)


def _wrap_latin(words, size, width):
    space = _latin_advance(" ", size)
    lines, used = [[]], 0
    for word in words:
        if lines[-1] and used + _latin_advance(word, size) > width:
            lines.append([])
            used = 0
        lines[-1].append(word)
        used += _latin_advance(word, size) + space
    return [" ".join(line) for line in lines]


def wrap_translation(text, size):
    """Wrap into as few lines as possible, all of about the same length."""
    words = text.split(" ")
    lines = _wrap_latin(words, size, LINE_WIDTH)
    for width in range(LINE_WIDTH, 0, -20):
        narrower = _wrap_latin(words, size, width)
        if len(narrower) > len(lines):
            break
        lines = narrower
    return lines


def _pause_after(word, following):
    """What's between two words: 0 the end of a sentence, 1 a semicolon or colon, 2 a comma or dash, 3 nothing."""
    mark = word.rstrip("\"'\u2019\u201d)]")[-1:] or " "
    # a question inside a sentence is followed by a small letter: "...?" they will say
    if mark in ".?!" and not next(filter(str.isalpha, following), "").islower():
        return 0
    if mark in ";:":
        return 1
    return 2 if mark in ",-" and "i.e." not in word else 3


def _cut_translation(text, most):
    """Cut a text into pages of at most that many lines at the smallest size, without changing it.

    Every page begins with a sentence, even if that leaves the one before it half empty. Only a
    sentence that's longer than a page by itself is cut: after a semicolon or colon if possible,
    then after a comma or dash, then anywhere, and never so that one or two words are left alone.
    """
    words = text.split(" ")
    pauses = [_pause_after(*pair) for pair in pairwise(words)] + [0]

    def lines_of(start, end):
        return len(_wrap_latin(words[start:end], TRANSLATION_FLOOR, LINE_WIDTH))

    places, first = {0: 0}, 0  # where a page may begin, and what is right before it
    for end, pause in enumerate(pauses, start=1):
        if pause == 0:
            if lines_of(first, end) > most:
                places.update((i, pauses[i - 1]) for i in range(first + 3, end - 2))
            places[end] = 0
            first = end
    best = {0: ((0, 0, 0, 0, 0), ())}  # for every place: how good the best way there is, and where its pages begin
    for end in sorted(places)[1:]:
        for start in sorted((place for place in best if place < end), reverse=True):
            lines = lines_of(start, end)
            if lines > most:
                break
            cost = (places[end] == 3, places[end] == 2, places[end] == 1, 1, lines ** 2)
            rank = tuple(map(add, best[start][0], cost))
            if end not in best or rank < best[end][0]:
                best[end] = (rank, (*best[start][1], start))
    return [wrap_translation(" ".join(words[i:j]), TRANSLATION_FLOOR)
            for i, j in pairwise((*best[len(words)][1], len(words)))]


def fit_translation_pages(text, budget):
    """Choose a font size and page the text so every page fits the height in budget.

    Returns (size, pages) where each page is a list of lines. The largest size
    whose wrapped text fits one page wins. If even the smallest overflows, the
    text is cut into pages that each begin with a sentence.
    """
    require_drawable(text)
    for size in range(TRANSLATION_SIZE, TRANSLATION_FLOOR - 1, -TRANSLATION_STEP):
        lines = wrap_translation(text, size)
        if translation_height(len(lines), size) <= budget:
            return size, [lines]
    return TRANSLATION_FLOOR, _cut_translation(text, max(1, budget // _latin_pitch(TRANSLATION_FLOOR)))


def translation_height(line_count, size):
    return line_count * _latin_pitch(size)


def translation_marks(lines, size, top):
    font, pitch = _latin_font(size), _latin_pitch(size)
    return [_mark(line, font, WIDTH / 2, top + i * pitch + size, anchor="ms")
            for i, line in enumerate(lines)]


# ── What is on the screen when ───────────────────────────────────────────────

def _smooth(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


def _state(tracks, t):
    """The page of every track at time t, and how white each of its marks is (0 to 255).

    A page goes out before the next one comes in, so two are never on together.
    """
    state = []
    for pages in tracks:
        index = max(bisect_right(pages, t, key=attrgetter("turn")) - 1, 0)
        page = pages[index]
        shown = _smooth((t - page.turn) / FADE_IN_S)
        if index + 1 < len(pages):
            shown *= _smooth((pages[index + 1].turn - t) / FADE_OUT_S)
        state.append((index, tuple(
            round(255 * shown * (1 if mark.start is None else
                                 WAITING + (1 - WAITING) * _smooth((t - mark.start) / RISE_S)))
            for mark in page.marks)))
    return state


def _draw(tracks, state):
    frame = Image.new("L", (WIDTH, HEIGHT), 0)
    for pages, (index, strengths) in zip(tracks, state):
        for mark, strength in zip(pages[index].marks, strengths):
            corner = (mark.x, mark.y, mark.x + mark.mask.width, mark.y + mark.mask.height)
            frame.paste(strength, corner, mark.mask)
    return frame


def text_frame(tracks, t):
    """The text at one moment: an 8-bit picture of how strongly white covers the footage."""
    return _draw(tracks, _state(tracks, t))


def text_frames(tracks, duration, delay):
    """The text for every frame of the video as raw bytes. Frames that don't differ are drawn once.

    The tracks run on the recitation's clock, which starts delay seconds into the video.
    """
    shown, data = None, b""
    for n in range(round(duration * FPS)):
        state = _state(tracks, n / FPS - delay)
        if state != shown:
            shown, data = state, _draw(tracks, state).tobytes()
        yield data


# ── The even layer of black ──────────────────────────────────────────────────

def _luminance(channel):
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def darkness(brightest, tracks):
    """How much black to lay over the footage so that white reads at CONTRAST behind every letter.

    brightest is a small picture with one pixel per SPOT, each as bright as that
    spot ever gets while the clip plays. Returns the layer's opacity from 0 to 1.
    """
    behind = Image.new("L", brightest.size, 0)
    draw = ImageDraw.Draw(behind)
    for pages in tracks:
        for mark in (mark for page in pages for mark in page.marks):
            draw.rectangle((mark.x // SPOT, mark.y // SPOT, (mark.x + mark.mask.width) // SPOT,
                            (mark.y + mark.mask.height) // SPOT), fill=255)
    for percent in range(100):
        light = [ceil(255 * _luminance(v / 255 * (1 - percent / 100))) for v in range(256)]
        spots = brightest.point(light * 3).convert("L", (0.2126, 0.7152, 0.0722, 0))
        if 1.05 / (ImageChops.darker(spots, behind).getextrema()[1] / 255 + 0.05) >= CONTRAST:
            break
    return percent / 100
