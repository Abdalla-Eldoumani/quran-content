"""Tests for the text on the screen: words, lines, places, what is shown when, and legibility.

Arabic fixtures are neutral placeholder phrases (meaning "hello world"); no
religious text appears in this file.
"""

import importlib.util
import random
import unittest
from itertools import accumulate
from math import inf
from unittest import mock

from PIL import Image, ImageChops

import overlay

HELLO = "مرحبا"
WORLD = "بالعالم"
PHRASE = f"{HELLO} {WORLD}"
NUMBERED = f"{HELLO} {WORLD}\u00a0٥"  # the font draws the number after the last word as the ayah's marker
FOOTER = overlay.Footer(PHRASE, "Sample Surah", "1:1")
# a pause sign rises far above ordinary vowels
TALL = f"{HELLO}\u06d6"
SIZE = overlay.LARGE


def _marks(lines, size=SIZE, pitch=300):
    return overlay.ayah_marks(lines, [0] * sum(map(len, lines)), size, pitch, 800)


def _ink(marks):
    """The marks fully lit on an empty frame."""
    return overlay.text_frame([[overlay.Page(-inf, [mark._replace(start=None) for mark in marks])]], 0)


class WordTests(unittest.TestCase):
    def test_text_layout_support_is_present(self):
        overlay.require_text_layout()

    def test_a_sign_by_itself_stays_with_the_word_before_it(self):
        self.assertEqual(overlay.word_units("aa * bb"), ["aa *", "bb"])
        self.assertEqual(overlay.word_units("aa * # bb"), ["aa * #", "bb"])

    def test_a_sign_that_opens_an_ayah_stays_with_the_word_after_it(self):
        self.assertEqual(overlay.word_units("* aa bb"), ["* aa", "bb"])

    def test_words_join_back_to_the_source_exactly(self):
        for text in (NUMBERED, f"* {PHRASE}", f"{PHRASE} * {HELLO}"):
            with self.subTest(text=text):
                self.assertEqual(" ".join(overlay.word_units(text)), text)

    def test_the_number_of_the_ayah_stays_with_its_last_word(self):
        self.assertEqual(overlay.word_units(NUMBERED), [HELLO, f"{WORLD}\u00a0٥"])

    def test_a_pause_sign_is_found_on_its_word(self):
        self.assertTrue(overlay.has_pause_sign(TALL))
        self.assertFalse(overlay.has_pause_sign(HELLO))

    def test_the_three_dots_are_not_a_place_to_stop_by_themselves(self):
        self.assertFalse(overlay.has_pause_sign(f"{HELLO}\u06db"))

    def test_a_word_without_its_signs_is_its_letters(self):
        self.assertEqual(overlay.letters(TALL), HELLO)
        self.assertEqual(overlay.letters(f"{WORLD}\u00a0٥"), WORLD)

    def test_except_stays_with_what_comes_before_it(self):
        self.assertTrue(overlay.leans_on(WORLD, "\u0625\u0650\u0644\u0651\u064e\u0627"))
        self.assertFalse(overlay.leans_on(WORLD, HELLO))

    def test_some_words_need_the_one_after_them(self):
        for word in ("من", "ولم", "قالوا", "يقولون", "ٱلذين", "لئلا", "إنما", "كلما"):
            with self.subTest(word=word):
                self.assertTrue(overlay.leans_on(word, HELLO))

    def test_a_word_that_is_open_at_its_end_runs_on(self):
        self.assertTrue(overlay.runs_on("كتابُ"))
        for word in ("ٱلكتابُ", "كتابٌ", "كتابهُ", HELLO, "aa"):
            with self.subTest(word=word):
                self.assertFalse(overlay.runs_on(word))


class DrawnTextTests(unittest.TestCase):
    def test_the_text_reaches_the_font_as_it_came(self):
        text = f"* {HELLO}\u06e1 {WORLD}\u0652\u06d6 {NUMBERED}"
        lines = overlay.set_lines(overlay.word_units(text), SIZE)
        with mock.patch.object(overlay, "_mark", wraps=overlay._mark) as draw:
            _marks(lines)
        self.assertEqual(" ".join(call.args[0] for call in draw.call_args_list), text)

    def test_the_sukoon_and_the_sign_of_a_silent_letter_are_two_signs(self):
        # The mushaf puts a circle on a letter that isn't said. A text that writes its sukoon
        # as U+0652 would come out with that circle, so it doesn't belong to this font.
        sukoon, silent = (_ink(_marks([[f"\u0628{sign}"]])) for sign in ("\u06e1", "\u0652"))
        self.assertIsNotNone(ImageChops.difference(sukoon, silent).getbbox())

    @unittest.skipUnless(importlib.util.find_spec("uharfbuzz"), "uharfbuzz is a dev dependency")
    def test_the_width_of_a_line_matches_a_direct_harfbuzz_shaping(self):
        import uharfbuzz as hb

        face = hb.Face(hb.Blob.from_file_path(overlay.ARABIC_FONT_PATH))
        buf = hb.Buffer()
        buf.add_str(NUMBERED)
        buf.guess_segment_properties()
        hb.shape(hb.Font(face), buf)
        self.assertTrue(all(info.codepoint != 0 for info in buf.glyph_infos), "a glyph is missing")
        advance = sum(pos.x_advance for pos in buf.glyph_positions) * SIZE / face.upem
        self.assertAlmostEqual(overlay.line_width(overlay.word_units(NUMBERED), SIZE), advance, delta=2.0)

    def test_words_drawn_alone_stand_where_the_whole_line_has_them(self):
        units = overlay.word_units(NUMBERED)
        alone = _ink(_marks([units])).getbbox()
        whole = _ink(_marks([[NUMBERED]])).getbbox()
        for a, b in zip(alone, whole):
            self.assertAlmostEqual(a, b, delta=1)


class LineTests(unittest.TestCase):
    def test_lines_are_slices_of_the_page_and_fit_the_width(self):
        units = [HELLO, WORLD] * 3
        lines = overlay.set_lines(units, SIZE)
        self.assertEqual(len(lines), 3)
        self.assertEqual([unit for line in lines for unit in line], units)
        for line in lines:
            self.assertLessEqual(overlay.line_width(line, SIZE), overlay.LINE_WIDTH)

    def test_a_page_that_fits_one_line_keeps_it(self):
        self.assertEqual(overlay.set_lines([HELLO, WORLD], 80), [[HELLO, WORLD]])

    def test_the_first_line_is_filled_before_the_next(self):
        units = [HELLO, WORLD, HELLO, WORLD]
        first, _ = overlay.set_lines(units, SIZE)
        self.assertGreater(overlay.line_width(units[:len(first) + 1], SIZE), overlay.LINE_WIDTH)

    def test_no_short_word_is_left_alone_on_the_last_line(self):
        short = "\u0645\u0646"
        units = [WORLD, WORLD, short]
        size = next(s for s in range(100, 400) if overlay.line_width(units, s) > overlay.LINE_WIDTH)
        self.assertLessEqual(overlay.line_width(units[:2], size), overlay.LINE_WIDTH)
        self.assertEqual(overlay.set_lines(units, size), [[WORLD], [WORLD, short]])

    def test_a_word_wider_than_the_line_has_no_lines(self):
        self.assertIsNone(overlay.set_lines([HELLO, WORLD * 6], SIZE))
        self.assertFalse(overlay.fits_a_page([HELLO, WORLD * 6], SIZE))

    def test_a_page_with_too_many_words_does_not_fit(self):
        self.assertFalse(overlay.fits_a_page([WORLD] * 30, SIZE))

    def test_large_letters_stand_in_two_lines_at_most(self):
        units = [HELLO, WORLD] * 2
        while len(overlay.set_lines(units, overlay.LARGE)) < 3:
            units.append(WORLD)
        self.assertTrue(overlay.fits_a_page(units, overlay.LARGE))
        self.assertFalse(overlay.fits_a_page(units, overlay.LARGE + overlay.SIZE_STEP))

    def test_there_are_fewer_lines_above_a_translation(self):
        units = [WORLD] * 10
        self.assertTrue(overlay.fits_a_page(units, overlay.MIN_SIZE))
        self.assertFalse(overlay.fits_a_page(units, overlay.MIN_SIZE, overlay.ROOM_ABOVE_TRANSLATION))

    def test_short_phrases_get_the_largest_size(self):
        self.assertEqual(overlay.choose_size([[HELLO, WORLD]]), overlay.MAX_SIZE)

    def test_the_size_goes_down_until_the_longest_phrase_is_whole(self):
        long = [HELLO, WORLD] * 5
        size = overlay.choose_size([[HELLO, WORLD], long])
        self.assertTrue(overlay.fits_a_page(long, size))
        self.assertFalse(overlay.fits_a_page(long, size + overlay.SIZE_STEP))

    def test_a_phrase_that_is_too_long_at_every_size_gets_the_fewest_pages(self):
        endless = [WORLD] * 60
        size = overlay.choose_size([[HELLO, WORLD], endless])
        fewest = overlay._pages_needed(endless, overlay.MIN_SIZE, overlay.TEXT_HEIGHT)
        self.assertGreater(fewest, 1)
        self.assertEqual(overlay._pages_needed(endless, size, overlay.TEXT_HEIGHT), fewest)
        self.assertGreater(overlay._pages_needed(endless, size + overlay.SIZE_STEP, overlay.TEXT_HEIGHT), fewest)


class PlacingTests(unittest.TestCase):
    def test_a_tall_sign_moves_the_lines_apart(self):
        plain = overlay.line_pitch([[[WORLD], [HELLO]]], SIZE)
        self.assertGreater(overlay.line_pitch([[[WORLD], [TALL]]], SIZE), plain)

    def test_the_tallest_line_of_a_video_sets_the_spacing_of_every_page(self):
        plain, tall = [[WORLD], [HELLO]], [[WORLD], [TALL]]
        self.assertEqual(overlay.line_pitch([plain, tall], SIZE), overlay.line_pitch([tall], SIZE))

    def test_no_line_touches_the_next(self):
        lines = [["\u062d\u062c\u0650"], [TALL], ["\u0639\u0650"], [TALL]]
        marks = _marks(lines, pitch=overlay.line_pitch([lines], SIZE))
        for upper, lower in zip(marks, marks[1:]):
            self.assertLess(upper.y + upper.mask.height, lower.y + 2)

    def test_the_fullest_page_stays_inside_the_safe_area(self):
        middle = overlay.SAFE_TOP + overlay.TEXT_HEIGHT / 2
        for size in (overlay.MIN_SIZE, overlay.LARGE, overlay.MAX_SIZE):
            with self.subTest(size=size):
                # a low sign over a tall one needs the most room
                lines = ([["\u062d\u062c\u0650"], [TALL]] * 3)[:overlay._most_lines(size, overlay.TEXT_HEIGHT)]
                pitch = overlay.line_pitch([lines], size)
                self.assertGreater(pitch, 1.5 * size)
                self.assertLessEqual(pitch, overlay.LINE_PITCH * size)
                self.assertLessEqual(overlay.ayah_height([lines], size, pitch), overlay.TEXT_HEIGHT)
                marks = overlay.ayah_marks(lines, [0] * len(lines), size, pitch, middle)
                left, top, right, bottom = _ink(marks).getbbox()
                self.assertGreaterEqual(top, overlay.SAFE_TOP)
                self.assertLessEqual(bottom, overlay.TEXT_BOTTOM)
                self.assertGreater(left, 0)
                self.assertLess(right, overlay.WIDTH)

    def test_the_lines_are_centred(self):
        left, _, right, _ = _ink(_marks([[HELLO, WORLD]])).getbbox()
        self.assertAlmostEqual((left + right) / 2, overlay.WIDTH / 2, delta=12)

    def test_the_last_line_stands_under_the_text_and_above_the_buttons(self):
        left, top, right, bottom = _ink(overlay.last_line_marks(FOOTER)).getbbox()
        self.assertGreater(top, overlay.TEXT_BOTTOM)
        self.assertLessEqual(bottom, overlay.SAFE_BOTTOM)
        self.assertAlmostEqual((left + right) / 2, overlay.WIDTH / 2, delta=6)

    def test_the_last_line_names_the_translation_when_there_is_one(self):
        with mock.patch.object(overlay, "_mark", wraps=overlay._mark) as draw:
            overlay.last_line_marks(FOOTER, "Sample Edition")
        self.assertEqual([call.args[0] for call in draw.call_args_list],
                         ["Sample Surah 1:1, Sample Edition", PHRASE])

    def test_a_last_line_that_is_too_long_is_refused(self):
        with self.assertRaises(ValueError):
            overlay.last_line_marks(FOOTER, "A Name That Goes On For Much Longer Than The Line")


class TranslationFitTests(unittest.TestCase):
    def test_short_text_keeps_the_largest_size_on_one_page(self):
        size, pages = overlay.fit_translation_pages("A short sentence.", 400)
        self.assertEqual(size, overlay.TRANSLATION_SIZE)
        self.assertEqual(len(pages), 1)

    def test_long_text_shrinks_until_it_fits_one_page(self):
        text = " ".join(["word"] * 50)
        size, pages = overlay.fit_translation_pages(text, 300)
        self.assertLess(size, overlay.TRANSLATION_SIZE)
        self.assertGreaterEqual(size, overlay.TRANSLATION_FLOOR)
        self.assertEqual(len(pages), 1)
        self.assertLessEqual(overlay.translation_height(len(pages[0]), size), 300)

    def test_text_too_long_for_the_floor_is_paginated_without_losing_words(self):
        text = " ".join(["word"] * 400)
        size, pages = overlay.fit_translation_pages(text, 300)
        self.assertEqual(size, overlay.TRANSLATION_FLOOR)
        self.assertGreater(len(pages), 1)
        for page in pages:
            self.assertLessEqual(overlay.translation_height(len(page), size), 300)
        self.assertEqual(" ".join(" ".join(page) for page in pages), text)

    def test_the_parts_of_a_long_text_are_about_the_same_length(self):
        for words in (100, 155):
            _, pages = overlay.fit_translation_pages(" ".join(["word"] * words), 300)
            lengths = [len(page) for page in pages]
            self.assertLessEqual(max(lengths) - min(lengths), 1)

    def test_no_word_is_left_alone_on_the_last_line(self):
        lines = overlay.wrap_translation(" ".join(["word"] * 19), overlay.TRANSLATION_SIZE)
        self.assertGreater(len(lines), 1)
        self.assertGreater(len(lines[-1].split()), 1)


def _sentence(count, end=".", **marks):
    """A sentence of that many words. marks puts a sign after a word, like w5=","."""
    words = ["Word", *["word"] * (count - 1)]
    for place, mark in marks.items():
        words[int(place[1:]) - 1] += mark
    words[-1] += end
    return " ".join(words)


class TranslationPagesTests(unittest.TestCase):
    """Pages of three lines at most, which is about thirty words."""

    LINES = 3

    def _pages(self, text):
        pages = [" ".join(lines) for lines in overlay._cut_translation(text, self.LINES)]
        self.assertEqual(" ".join(pages), text)
        return pages

    def _fits(self, text):
        return len(overlay.wrap_translation(text, overlay.TRANSLATION_FLOOR)) <= self.LINES

    def _lengths(self, text):
        return [len(page.split()) for page in self._pages(text)]

    def test_a_page_begins_with_a_sentence_even_if_the_one_before_it_is_short(self):
        self.assertEqual(self._lengths(f"{_sentence(8)} {_sentence(27)}"), [8, 27])
        self.assertEqual(self._lengths(f"{_sentence(27)} {_sentence(8, '?')} {_sentence(9, '!')}"), [27, 17])

    def test_only_a_sentence_longer_than_a_page_is_ever_cut(self):
        rng = random.Random(1)
        cut = 0
        for _ in range(150):
            sentences = [_sentence(rng.randint(3, 60), rng.choice(('.', '?', '!', '."', '.]')),
                                   **{f"w{rng.randint(1, 3)}": rng.choice((",", ";", ":", " -"))})
                         for _ in range(rng.randint(2, 6))]
            text = " ".join(sentences)
            starts = [0, *accumulate(len(sentence) + 1 for sentence in sentences)]
            place = 0
            for page in self._pages(text):
                self.assertTrue(self._fits(page))
                if place not in starts:
                    cut += 1
                    first = max(start for start in starts if start < place)
                    sentence = text[first:starts[starts.index(first) + 1] - 1]
                    self.assertFalse(self._fits(sentence))
                    before, after = text[first:place].split(), text[place:first + len(sentence)].split()
                    self.assertGreaterEqual(min(len(before), len(after)), 3)
                place += len(page) + 1
        self.assertGreater(cut, 50)

    def test_a_long_sentence_is_cut_after_a_semicolon_before_a_comma_before_anything_else(self):
        self.assertEqual(self._lengths(_sentence(40, w14=";", w20=",")), [14, 26])
        self.assertEqual(self._lengths(_sentence(40, w14=":", w20=",")), [14, 26])
        self.assertEqual(self._lengths(_sentence(40, w16=",")), [16, 24])
        self.assertEqual(self._lengths(_sentence(40, w16=" -")), [17, 24])
        first, second = self._lengths(_sentence(40))
        self.assertLessEqual(abs(first - second), 10)

    def test_one_or_two_words_of_a_sentence_are_never_left_alone(self):
        for marks in ({"w1": ",", "w38": ","}, {"w2": ";", "w39": ";"}):
            with self.subTest(marks=marks):
                self.assertGreaterEqual(min(self._lengths(_sentence(40, **marks))), 3)

    def test_a_full_stop_is_not_always_the_end_of_a_sentence(self):
        for word, following, pause in (("word.", "Word", 0), ('word?"', "[Word", 0), ("word.]", '"Word', 0),
                                       ('word?"', "they", 3), ("word...", "and", 3), ("[i.e.,", "word", 3),
                                       ("word;", "word", 1), ("word:", '"Word', 1), ("word,", "word", 2),
                                       ("-", "word", 2), ("word", "Word", 3)):
            with self.subTest(word=word, following=following):
                self.assertEqual(overlay._pause_after(word, following), pause)

    def test_not_even_an_odd_space_is_lost(self):
        self._pages(f"{_sentence(20)}  {_sentence(20)} \u00a0 {_sentence(20)}")


class DrawableTests(unittest.TestCase):
    def test_characters_the_font_has_no_letter_for_are_refused(self):
        for char in ("\ufdfa", "\u3042"):
            with self.subTest(char=char):
                with self.assertRaises(RuntimeError) as ctx:
                    overlay.fit_translation_pages(f"sample {char} text", 400)
                self.assertIn(f"U+{ord(char):04X}", str(ctx.exception))

    def test_the_signs_of_a_transliteration_are_accepted(self):
        text = "Sample \u02bf \u1e25 \u1e24 \u1e63 \u1e6d \u1e0d \u1e93 text, [and] \u201cquoted\u201d - done."
        _, pages = overlay.fit_translation_pages(text, 400)
        self.assertEqual(" ".join(" ".join(page) for page in pages), text)

    def test_spaces_and_format_characters_are_not_flagged(self):
        overlay.require_drawable("two  words\u00a0here\u200b\n")


class ScreenTests(unittest.TestCase):
    """Two pages of two words. The words are recited at 1, 2, 5 and 6 seconds, and the page turns at 4."""

    def setUp(self):
        def page(turn, starts):
            return overlay.Page(turn, overlay.ayah_marks([[HELLO, WORLD]], starts, SIZE, 300, 800))
        self.tracks = [[page(-inf, [1, 2]), page(4, [5, 6])],
                       [overlay.Page(-inf, overlay.last_line_marks(FOOTER))]]

    def _words(self, t):
        return overlay._state(self.tracks, t)[0]

    def test_the_first_page_is_there_from_the_first_frame_and_waits(self):
        waiting = round(255 * overlay.WAITING)
        self.assertLess(overlay.WAITING, 0.5)
        self.assertEqual(self._words(0), (0, (waiting, waiting)))

    def test_a_word_is_white_once_it_is_recited_and_stays_white(self):
        waiting = round(255 * overlay.WAITING)
        self.assertEqual(self._words(1 + overlay.RISE_S), (0, (255, waiting)))
        self.assertEqual(self._words(2 + overlay.RISE_S), (0, (255, 255)))
        self.assertEqual(self._words(3.8), (0, (255, 255)))

    def test_a_word_only_gets_brighter(self):
        strengths = [self._words(1 + i * overlay.RISE_S / 10)[1][0] for i in range(11)]
        self.assertEqual(strengths, sorted(strengths))

    def test_a_page_is_gone_when_the_next_one_comes_on(self):
        self.assertEqual(self._words(4 - 1e-9), (0, (0, 0)))
        self.assertEqual(self._words(4), (1, (0, 0)))
        self.assertGreater(self._words(4 - overlay.FADE_OUT_S / 2)[1][0], 0)
        self.assertGreater(self._words(4 + overlay.FADE_IN_S / 2)[1][0], 0)

    def test_the_last_page_stays_until_the_end(self):
        self.assertEqual(self._words(60), (1, (255, 255)))

    def test_the_last_line_never_changes(self):
        for t in (0, 1.1, 4, 5, 60):
            self.assertEqual(overlay._state(self.tracks, t)[1], (0, (255, 255)))

    def test_nothing_moves_when_a_word_lights_up(self):
        before, after = (overlay.text_frame(self.tracks[:1], t).point(lambda v: 255 if v > 60 else 0) for t in (0, 3))
        # the soft edge of a letter crosses the limit a little earlier once it's brighter
        for a, b in zip(before.getbbox(), after.getbbox()):
            self.assertAlmostEqual(a, b, delta=1)

    def test_there_is_one_full_picture_for_every_frame(self):
        frames = list(overlay.text_frames(self.tracks, 0.5, 0.0))
        self.assertEqual(len(frames), 15)
        self.assertEqual({len(frame) for frame in frames}, {overlay.WIDTH * overlay.HEIGHT})

    def test_frames_start_before_the_recitation_by_the_delay(self):
        first = next(overlay.text_frames(self.tracks, 0.1, -1.5))
        self.assertEqual(first, overlay.text_frame(self.tracks, 1.5).tobytes())


def _contrast(a, b):
    """Contrast between two grey values from 0 to 255."""
    hi, lo = sorted((overlay._luminance(a / 255), overlay._luminance(b / 255)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class DarknessTests(unittest.TestCase):
    SPOTS = (overlay.WIDTH // overlay.SPOT, overlay.HEIGHT // overlay.SPOT)

    def setUp(self):
        self.tracks = [[overlay.Page(-inf, _marks([[HELLO, WORLD]]))]]

    def _darkness(self, grey):
        return overlay.darkness(Image.new("RGB", self.SPOTS, (grey,) * 3), self.tracks)

    def test_white_letters_reach_the_contrast_on_any_footage(self):
        for grey in (255, 200, 140):
            with self.subTest(grey=grey):
                behind = grey * (1 - self._darkness(grey))
                self.assertGreaterEqual(_contrast(255, behind), overlay.CONTRAST)
                self.assertLess(_contrast(255, behind), overlay.CONTRAST * 1.1)

    def test_dark_footage_is_left_as_it_is(self):
        self.assertEqual(self._darkness(60), 0)

    def test_only_what_is_behind_the_letters_counts(self):
        footage = Image.new("RGB", self.SPOTS, (40, 40, 40))
        footage.paste((255, 255, 255), (0, 0, self.SPOTS[0], 40))  # a bright sky above them
        self.assertEqual(overlay.darkness(footage, self.tracks), 0)
        mark = self.tracks[0][0].marks[0]
        footage.putpixel((mark.x // overlay.SPOT + 1, mark.y // overlay.SPOT + 1), (255, 255, 255))
        self.assertEqual(overlay.darkness(footage, self.tracks), self._darkness(255))

    def test_a_waiting_word_can_be_read_and_told_from_a_recited_one(self):
        behind = 255 * (1 - self._darkness(255))
        waiting = 255 * overlay.WAITING + behind * (1 - overlay.WAITING)
        self.assertGreater(_contrast(waiting, behind), 2.5)
        self.assertGreater(_contrast(255, waiting), 2.5)


if __name__ == "__main__":
    unittest.main()
