"""Tests for the per-video identity record. Fixtures are numeric references only."""

import os
import tempfile
import unittest

from video_record import describe_word_times, passage_ref, read_record, record_path, write_record


class PassageRefTests(unittest.TestCase):
    def test_single_ayah(self):
        self.assertEqual(passage_ref({"surah": 5, "ayah": 7, "ayah_end": 7}), "5:7")

    def test_range(self):
        self.assertEqual(passage_ref({"surah": 5, "ayah": 7, "ayah_end": 9}), "5:7-9")


class WordTimesTests(unittest.TestCase):
    def test_counts_the_ayahs_of_every_clock_and_names_the_ones_shown_whole(self):
        word_times = {"5:1": "Quran.com", "5:2": "Quran.com", "5:3": "Whisper (small)", "5:4": None}
        self.assertEqual(describe_word_times(word_times),
                         "Quran.com for 2 ayahs; Whisper (small) for 1 ayah; shown whole 5:4")

    def test_a_video_without_words_has_nothing_to_time(self):
        self.assertEqual(describe_word_times({}), "no words on the screen")


class RecordTests(unittest.TestCase):
    def test_record_sits_beside_the_video_with_the_same_stem(self):
        self.assertEqual(record_path("/x/verse_0003_5_1.mp4"), "/x/verse_0003_5_1.json")

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = os.path.join(tmp, "reel_5_1.mp4")
            write_record(video, {"surah": 5, "ayah": 1, "name": "Sample Name"})
            self.assertEqual(read_record(video), {"surah": 5, "ayah": 1, "name": "Sample Name"})

    def test_missing_record_says_how_to_fix_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FileNotFoundError, "Regenerate the video"):
                read_record(os.path.join(tmp, "verse_0001_1_1.mp4"))


if __name__ == "__main__":
    unittest.main()
