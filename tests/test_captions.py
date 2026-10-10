"""Tests for caption, title and description text. Fixtures use placeholder names."""

import json
import os
import unittest

import captions
from video_record import passage_ref

RECORD = {
    "surah": 5, "ayah": 1, "ayah_end": 3, "name": "Sample Name",
    "reciter": "ar.husary", "reciter_used": "ar.husary", "translation": None,
}


class CaptionTests(unittest.TestCase):
    def test_caption_names_the_passage_in_the_record(self):
        self.assertTrue(captions.build_caption(RECORD).startswith("Sample Name | 5:1-3\n"))
        self.assertEqual(captions.build_youtube_title(RECORD),
                         "Sample Name | 5:1-3 | Quran Recitation #Shorts")

    def test_credits_the_reciter_heard_after_a_fallback(self):
        record = {**RECORD, "reciter_used": "ar.alafasy"}
        self.assertIn("Recited by Sheikh Mishary Rashid al-Afasy", captions.build_caption(record))
        self.assertIn("Recited by Sheikh Mishary Rashid al-Afasy", captions.build_youtube_description(record))

    def test_unknown_reciter_id_is_printed_as_is(self):
        record = {**RECORD, "reciter_used": "ar.someone"}
        self.assertIn("Recited by Sheikh ar.someone", captions.build_caption(record))

    def test_translation_credit_appears_only_when_a_translation_was_shown(self):
        self.assertNotIn("Translation:", captions.build_caption(RECORD))
        shown = {**RECORD, "translation": "Sample Edition"}
        self.assertIn("Translation: Sample Edition", captions.build_caption(shown))
        self.assertIn("Translation: Sample Edition", captions.build_youtube_description(shown))

    def test_footage_credit_names_the_photographer_and_links_the_pexels_page(self):
        record = {**RECORD, "background": {"id": 7, "url": "https://example.test/video/7",
                                           "photographer": "Sample Person"}}
        line = "Footage by Sample Person on Pexels: https://example.test/video/7"
        self.assertIn(line, captions.build_caption(record))
        self.assertIn(line, captions.build_youtube_description(record))

    def test_no_footage_line_without_a_complete_background_record(self):
        for background in (None, {}, {"photographer": "Sample Person"}, {"url": "https://example.test/7"}):
            record = {**RECORD, "background": background}
            self.assertNotIn("Footage by", captions.build_caption(record))
        self.assertNotIn("Footage by", captions.build_caption(RECORD))

    def test_quran_foundation_credit_is_on_every_post(self):
        self.assertIn("Quran data provided by Quran Foundation.", captions.build_caption(RECORD))
        self.assertIn("Quran data provided by Quran Foundation.", captions.build_youtube_description(RECORD))

    def test_credits_sit_together_above_the_closing_line(self):
        record = {**RECORD, "translation": "Sample Edition",
                  "background": {"url": "https://example.test/7", "photographer": "Sample Person"}}
        description = captions.build_youtube_description(record)
        self.assertEqual(description.split("\n\n")[1].split("\n"), [
            "Recited by Sheikh Mahmoud Khaleel al-Husary",
            "Translation: Sample Edition",
            "Footage by Sample Person on Pexels: https://example.test/7",
            "Quran data provided by Quran Foundation.",
        ])

    def test_every_rotation_title_fits_the_youtube_limit(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "verses.json")
        with open(path, encoding="utf-8") as f:
            verses = json.load(f)
        for verse in verses:
            record = {**verse, "ayah_end": verse.get("ayah_end", verse["ayah"])}
            title = captions.build_youtube_title(record)
            self.assertLessEqual(len(title), 100, f"{passage_ref(record)}: {title}")


if __name__ == "__main__":
    unittest.main()
