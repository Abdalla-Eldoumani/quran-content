"""Tests for the frame overlay: text layout, geometry and legibility.

Arabic fixtures are neutral placeholder phrases written as escapes (meaning
"hello world"); no religious text appears in this file.
"""

import importlib.util
import os
import tempfile
import unittest

from PIL import Image

import overlay

HELLO = "مرحبا"
WORLD = "بالعالم"
PHRASE = f"{HELLO} {WORLD}"
FOOTER = overlay.Footer(PHRASE, "Sample Surah", "1:1")
# a pause sign rises far above ordinary vowels
TALL = f"{HELLO} \u06d6 {WORLD}"


def _is_presentation_form(ch):
    return 0xFB50 <= ord(ch) <= 0xFDFF or 0xFE70 <= ord(ch) <= 0xFEFF


class TextLayoutTests(unittest.TestCase):
    def test_text_layout_support_is_present(self):
        overlay.require_text_layout()

    def test_word_units_keep_a_mark_with_the_word_before_it(self):
        self.assertEqual(overlay.word_units("aa * bb"), ["aa *", "bb"])
        self.assertEqual(overlay.word_units("aa * # bb"), ["aa * #", "bb"])

    def test_word_units_join_back_to_the_source(self):
        text = f"{HELLO}  {WORLD} * {HELLO}"
        self.assertEqual(" ".join(overlay.word_units(text)), " ".join(text.split()))

    def test_the_sukoon_changes_only_where_it_is_drawn(self):
        text = f"{HELLO}\u0652 {WORLD}"
        self.assertEqual(overlay.drawn_marks(text), f"{HELLO}\u06e1 {WORLD}")
        self.assertEqual(" ".join(overlay.wrap_arabic(text)), text)

    def test_wrapped_lines_are_slices_of_the_source_and_fit_the_panel(self):
        text = " ".join([PHRASE] * 20)
        lines = overlay.wrap_arabic(text)
        self.assertGreater(len(lines), 1)
        self.assertEqual(" ".join(lines), text)
        font = overlay._arabic_font()
        for line in lines:
            self.assertLessEqual(overlay.arabic_width(line, font), overlay.TEXT_WIDTH)
            self.assertFalse(any(_is_presentation_form(c) for c in line))

    @unittest.skipUnless(importlib.util.find_spec("uharfbuzz"), "uharfbuzz is a dev dependency")
    def test_pillow_width_matches_a_direct_harfbuzz_shaping(self):
        import uharfbuzz as hb

        face = hb.Face(hb.Blob.from_file_path(overlay.ARABIC_FONT_PATH))
        font = hb.Font(face)
        buf = hb.Buffer()
        buf.add_str(PHRASE)
        buf.guess_segment_properties()
        hb.shape(font, buf, {"kern": True, "liga": True})
        self.assertTrue(all(info.codepoint != 0 for info in buf.glyph_infos), "a glyph is missing")
        advance = sum(pos.x_advance for pos in buf.glyph_positions) * overlay.ARABIC_SIZE / face.upem
        drawn = overlay.arabic_width(PHRASE, overlay._arabic_font())
        self.assertAlmostEqual(drawn, advance, delta=2.0)


class TranslationFitTests(unittest.TestCase):
    def test_short_text_keeps_the_largest_size_on_one_page(self):
        size, pages = overlay.fit_translation_pages("A short sentence.", 400)
        self.assertEqual(size, overlay.TRANSLATION_SIZE)
        self.assertEqual(len(pages), 1)

    def test_long_text_shrinks_until_it_fits_one_page(self):
        text = " ".join(["word"] * 60)
        size, pages = overlay.fit_translation_pages(text, 400)
        self.assertLess(size, overlay.TRANSLATION_SIZE)
        self.assertGreaterEqual(size, overlay.TRANSLATION_FLOOR)
        self.assertLessEqual(len(pages[0]) * overlay._latin_pitch(size), 400)

    def test_text_too_long_for_the_floor_is_paginated_without_losing_words(self):
        text = " ".join(["word"] * 400)
        size, pages = overlay.fit_translation_pages(text, 300)
        self.assertEqual(size, overlay.TRANSLATION_FLOOR)
        self.assertGreater(len(pages), 1)
        for page in pages:
            self.assertLessEqual(len(page) * overlay._latin_pitch(size), 300)
        self.assertEqual(" ".join(" ".join(page) for page in pages), text)


class DrawableTests(unittest.TestCase):
    def test_characters_the_font_draws_as_nothing_are_refused(self):
        for char in ("\u02bf", "\ufdfa"):
            with self.subTest(char=char):
                with self.assertRaises(RuntimeError) as ctx:
                    overlay.fit_translation_pages(f"sample {char} text", 400)
                self.assertIn(f"U+{ord(char):04X}", str(ctx.exception))

    def test_letters_with_a_dot_below_are_composed_and_accepted(self):
        text = "Sample \u1e25 \u1e24 \u1e63 \u1e6d \u1e0d \u1e93 text, [and] \u201cquoted\u201d - done."
        size, pages = overlay.fit_translation_pages(text, 400)
        self.assertEqual(" ".join(" ".join(page) for page in pages), text)

    def test_spaces_and_format_characters_are_not_flagged(self):
        overlay.require_drawable("two  words\u00a0here\u200b\n")


class InkTests(unittest.TestCase):
    def test_a_line_without_tall_marks_keeps_the_standard_extent(self):
        self.assertEqual(overlay.measure_ink([PHRASE]), overlay.default_ink())

    def test_a_pause_sign_raises_the_extent_above_the_standard(self):
        self.assertGreater(overlay.measure_ink([TALL]).up, overlay.default_ink().up)

    def test_the_tallest_line_of_a_video_sets_the_extent(self):
        self.assertEqual(overlay.measure_ink([PHRASE, TALL]), overlay.measure_ink([TALL]))

    def test_a_taller_extent_makes_a_taller_panel_and_leaves_less_for_the_translation(self):
        ink = overlay.measure_ink([TALL])
        self.assertGreater(overlay.arabic_panel_height(1, ink), overlay.arabic_panel_height(1))
        self.assertLess(overlay.translation_text_budget(1, ink), overlay.translation_text_budget(1))

    def test_a_default_frame_carries_the_default_extent(self):
        self.assertEqual(overlay.make_frame(1).ink, overlay.default_ink())


class FrameGeometryTests(unittest.TestCase):
    def test_daily_frame_sits_inside_the_safe_band(self):
        frame = overlay.make_frame(3)
        _, y0, _, y1 = frame.arabic_box
        self.assertGreaterEqual(y0, overlay.SAFE_TOP)
        self.assertLessEqual(y1, overlay.SAFE_BOTTOM)
        self.assertIsNone(frame.trans_box)

    def test_reel_frame_stacks_both_panels_inside_the_safe_band(self):
        budget = overlay.translation_text_budget(3)
        size, pages = overlay.fit_translation_pages(" ".join(["word"] * 80), budget)
        height = overlay.translation_panel_height(len(pages[0]), size)
        frame = overlay.make_frame(3, height)
        self.assertGreaterEqual(frame.arabic_box[1], overlay.SAFE_TOP)
        self.assertLessEqual(frame.trans_box[3], overlay.SAFE_BOTTOM)
        self.assertEqual(frame.trans_box[1] - frame.arabic_box[3], overlay.PANEL_GAP)

    def test_panels_that_cannot_fit_are_refused(self):
        with self.assertRaises(ValueError):
            overlay.make_frame(4, 1200)


class RenderTests(unittest.TestCase):
    def _render(self, with_translation):
        lines = overlay.wrap_arabic(" ".join([PHRASE] * 3))
        count = len(lines)
        if with_translation:
            budget = overlay.translation_text_budget(count)
            size, pages = overlay.fit_translation_pages("A sample translation line.", budget)
            frame = overlay.make_frame(count, overlay.translation_panel_height(len(pages[0]), size))
            translation = (pages[0], size, "Translation: Sample Edition")
        else:
            frame, translation = overlay.make_frame(count), None
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "ov.png")
            overlay.render_overlay(dest, frame, count, lines, FOOTER, translation=translation)
            img = Image.open(dest).convert("RGBA")
            img.load()
        return frame, img

    def test_overlay_is_a_transparent_full_frame_png(self):
        _, img = self._render(False)
        self.assertEqual(img.size, (overlay.WIDTH, overlay.HEIGHT))
        self.assertEqual(img.getpixel((0, 0))[3], 0)

    def test_ink_stays_inside_the_safe_band_and_the_panel_columns(self):
        for with_translation in (False, True):
            frame, img = self._render(with_translation)
            left, top, right, bottom = img.getchannel("A").getbbox()
            self.assertGreaterEqual(top, overlay.SAFE_TOP)
            self.assertLessEqual(bottom, overlay.SAFE_BOTTOM)
            self.assertEqual((left, right), (overlay.PANEL_X0, overlay.PANEL_X1))

    def _ivory_rows(self, frame, img, first, last):
        y0 = frame.arabic_box[1]
        cx = (frame.arabic_box[0] + frame.arabic_box[2]) // 2
        rows = []
        for y in range(y0 + first, y0 + last):
            for x in range(cx - 300, cx + 300):
                r, g, b, a = img.getpixel((x, y))
                if a == 255 and min(r, g, b) > 190:
                    rows.append(y - y0)
                    break
        return rows

    def _render_tall(self, ink):
        frame = overlay.make_frame(1, ink=ink)
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "ov.png")
            overlay.render_overlay(dest, frame, 1, [TALL], FOOTER)
            img = Image.open(dest).convert("RGBA")
            img.load()
        return frame, img

    def test_a_pause_sign_stays_out_of_the_ornament_row(self):
        frame, img = self._render_tall(overlay.measure_ink([TALL]))
        self.assertEqual(self._ivory_rows(frame, img, 8, overlay._ARABIC_PAD_TOP), [])

    def test_the_standard_extent_would_let_the_pause_sign_reach_the_ornament(self):
        frame, img = self._render_tall(None)
        self.assertNotEqual(self._ivory_rows(frame, img, 8, overlay._ARABIC_PAD_TOP), [])

    def test_panel_body_is_the_navy_fill_at_the_set_opacity(self):
        frame, img = self._render(False)
        x0, y0, _, _ = frame.arabic_box
        self.assertEqual(img.getpixel((x0 + 20, y0 + 20)), overlay.NAVY + (overlay.PANEL_ALPHA,))


def _linear(channel):
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _luminance(rgb):
    r, g, b = (_linear(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class ContrastTests(unittest.TestCase):
    """Worst case is pure white footage behind the panel."""

    def setUp(self):
        a = overlay.PANEL_ALPHA / 255
        self.panel_over_white = tuple(round(n * a + 255 * (1 - a)) for n in overlay.NAVY)

    def test_ivory_text_meets_aaa_on_the_panel(self):
        self.assertGreaterEqual(_contrast(overlay.IVORY, self.panel_over_white), 7.0)

    def test_gold_rules_meet_the_non_text_minimum_on_the_panel(self):
        self.assertGreaterEqual(_contrast(overlay.GOLD, self.panel_over_white), 3.0)


if __name__ == "__main__":
    unittest.main()
