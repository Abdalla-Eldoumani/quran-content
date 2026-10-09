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
