"""Tests for the video pipeline with every network and Whisper call mocked.

FFmpeg is mocked too, except where a test is about what it draws. Text fixtures
are placeholder tokens and neutral phrases; no religious text appears in this file.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from math import inf
from unittest import mock

from PIL import Image

import generate_videos as gv

HELLO = "مرحبا"
WORLD = "بالعالم"
PHRASE = f"{HELLO} {WORLD}"
FOUR, FOUR_MORE = "بيت كتاب قلم شمس", "نهر جبل شجر باب"  # nouns that share few letters
EIGHT = f"{FOUR} {FOUR_MORE}"
VERSE = {"surah": 5, "ayah": 1, "ayah_end": 1, "name": "Sample Name",
         "reciter": "ar.husary", "scenery_query": "sea"}


_log_patch = mock.patch.object(gv, "log")


def setUpModule():
    _log_patch.start()


def tearDownModule():
    _log_patch.stop()


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FetchAyahTextsTests(unittest.TestCase):
    VERSES = [{"verse_key": "5:1", "text_qpc_hafs": " aa bb cc\u00a01 "},
              {"verse_key": "5:2", "text_qpc_hafs": "dd ee\u00a02"},
              {"verse_key": "5:3", "text_qpc_hafs": "ff\u00a03"}]
    CHAPTER = {"chapter": {"name_simple": "Sample", "name_arabic": "عينة"}}

    def _fetch(self, surah, start, end, verses=None):
        payloads = {"quran/verses/qpc_hafs": {"verses": self.VERSES if verses is None else verses},
                    f"chapters/{surah}": self.CHAPTER}
        calls = []

        def fake(url, params, timeout):
            calls.append((url, params))
            return _Response(payloads[url.removeprefix(gv.QURAN_API_BASE + "/")])

        with mock.patch.object(gv.requests, "get", side_effect=fake):
            return gv.fetch_ayah_texts(surah, start, end), calls

    def test_returns_the_requested_ayahs_in_order_with_outer_whitespace_trimmed(self):
        (texts, name, name_ar), _ = self._fetch(5, 1, 2)
        self.assertEqual(texts, ["aa bb cc\u00a01", "dd ee\u00a02"])
        self.assertEqual((name, name_ar), ("Sample", "عينة"))

    def test_ayah_one_is_kept_whole_because_the_source_adds_no_basmala(self):
        (texts, _, _), _ = self._fetch(5, 1, 1)
        self.assertEqual(texts, ["aa bb cc\u00a01"])

    def test_a_chapter_costs_two_requests_however_long_the_range(self):
        _, calls = self._fetch(5, 1, 3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], {"chapter_number": 5})

    def test_an_ayah_the_source_does_not_return_aborts_the_reel(self):
        with self.assertRaisesRegex(RuntimeError, "no Arabic text"):
            self._fetch(5, 1, 4)

    def test_a_blank_ayah_aborts_the_reel(self):
        blank = [{"verse_key": "5:1", "text_qpc_hafs": "  "}]
        with self.assertRaisesRegex(RuntimeError, "no Arabic text"):
            self._fetch(5, 1, 1, verses=blank)


class TranslationTests(unittest.TestCase):
    def _get(self, texts, name="Sample Translation"):
        calls = []

        def fake(url, params, timeout):
            calls.append((url, params))
            text = texts[int(params["verse_key"].split(":")[1])]
            entries = [] if text is None else [{"resource_id": 20, "text": text}]
            return _Response({"translations": entries, "meta": {"translation_name": name}})
        return fake, calls

    def _fetch(self, texts, start, end):
        fake, calls = self._get(texts)
        with mock.patch.object(gv.requests, "get", side_effect=fake), \
                mock.patch.object(gv.time, "sleep"):
            return gv.fetch_translations(2, start, end), calls

    def test_returns_the_text_and_the_translation_name_the_api_reports(self):
        (translations, credit), calls = self._fetch({3: " One. ", 4: "Two."}, 3, 4)
        self.assertEqual(translations, {3: "One.", 4: "Two."})
        self.assertEqual(credit, "Sample Translation")
        self.assertEqual([c[1]["verse_key"] for c in calls], ["2:3", "2:4"])
        self.assertTrue(calls[0][0].endswith(f"/quran/translations/{gv.TRANSLATION_ID}"))

    def test_removes_the_inline_footnote_markers_and_nothing_else(self):
        marked = 'The sea<sup foot_note=1234>1</sup> is wide, the sky <sup foot_note=99>12</sup>'
        (translations, _), _ = self._fetch({3: marked}, 3, 3)
        self.assertEqual(translations, {3: "The sea is wide, the sky"})

    def test_other_markup_aborts_the_reel(self):
        with self.assertRaisesRegex(RuntimeError, "markup"):
            self._fetch({3: "One <b>bold</b>"}, 3, 3)

    def test_an_empty_translation_aborts_the_reel(self):
        with self.assertRaisesRegex(RuntimeError, "empty"):
            self._fetch({3: "  "}, 3, 3)

    def test_a_missing_translation_aborts_the_reel(self):
        with self.assertRaisesRegex(RuntimeError, "empty"):
            self._fetch({3: None}, 3, 3)


class AudioFallbackTests(unittest.TestCase):
    def test_reports_the_fallback_reciter_when_the_first_fails(self):
        calls = []

        def fake(surah, start, end, reciter, dest):
            calls.append(reciter)
            if reciter == "ar.husary":
                raise RuntimeError("no audio")
            return [3.0]

        with mock.patch.object(gv, "fetch_audio", side_effect=fake):
            durations, used = gv.fetch_audio_with_fallback(5, 1, 1, "ar.husary", "x.mp3")
        self.assertEqual((durations, used), ([3.0], gv.FALLBACK_RECITER))
        self.assertEqual(calls, ["ar.husary", gv.FALLBACK_RECITER])

    def test_the_fallback_reciter_failing_is_an_error(self):
        with mock.patch.object(gv, "fetch_audio", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                gv.fetch_audio_with_fallback(5, 1, 1, gv.FALLBACK_RECITER, "x.mp3")


class WhisperTests(unittest.TestCase):
    class _Model:
        def __init__(self, *words):
            self._words = [mock.Mock(start=start, end=end, word=word) for start, end, word in words]

        def transcribe(self, *args, **kwargs):
            return iter([mock.Mock(words=self._words), mock.Mock(words=None)]), None

    def test_returns_every_word_it_heard_with_its_times(self):
        words = [(0.4, 0.7, HELLO), (0.8, 1.1, WORLD)]
        with mock.patch.object(gv, "get_whisper_model", return_value=self._Model(*words)):
            self.assertEqual(gv.transcribe_word_timestamps("a.mp3"), words)

    def test_a_model_that_cannot_run_is_an_error_that_says_why(self):
        with mock.patch.object(gv, "get_whisper_model", side_effect=TypeError("metadata_errors")):
            with self.assertRaisesRegex(RuntimeError, "Whisper timing failed: TypeError: metadata_errors"):
                gv.transcribe_word_timestamps("a.mp3")

    def test_hearing_no_words_is_an_error(self):
        with mock.patch.object(gv, "get_whisper_model", return_value=self._Model()):
            with self.assertRaisesRegex(RuntimeError, "no words detected"):
                gv.transcribe_word_timestamps("a.mp3")


# What Quran.com answered for three recordings. The numbers of the first reciter come as text.
SUDAIS = [
    {"verse_key": "94:5", "url": "Sudais/mp3/094005.mp3", "segments": [
        ["0", "1", "120", "1000"], ["1", "2", "1010", "1360"], ["2", "3", "1370", "2140"], ["3", "4", "2150", "2690"]]},
    {"verse_key": "94:6", "url": "Sudais/mp3/094006.mp3", "segments": [
        ["0", "1", "30", "880"], ["1", "2", "890", "1250"], ["2", "3", "1260", "1940"], ["3", "4", "1950", "2890"]]},
]
MINSHAWI = [{"verse_key": "2:181", "url": "Minshawi/Murattal/mp3/002181.mp3", "segments": [
    [0, 1, 1200, 2340], [1, 2, 2350, 3800], [2, 3, 3810, 4950], [3, 4, 4960, 6300], [4, 5, 6310, 9410],
    [5, 6, 9420, 10620], [6, 7, 10630, 11280], [7, 8, 11290, 12350], [8, 9, 12360, 15300], [9, 10, 15750, 16810],
    [10, 11, 16820, 17780], [11, 12, 17790, 19000], [12, 13, 19010, 19940]]}]


class FetchWordTimesTests(unittest.TestCase):
    def _fetch(self, reciter, surah, ayah, counts, answer=(), lengths=(3.0, 3.0), files=mock.DEFAULT):
        """What the tool makes of an answer, for recordings of three seconds and copies as long as lengths says."""
        def get(url, params, timeout):
            self.assertLessEqual(timeout, 10)
            if isinstance(answer, Exception):
                raise answer
            if "/recitations/" in url:
                self.assertEqual(params, {"chapter_number": surah, "fields": "segments"})
                return mock.Mock(json=lambda: {"audio_files": list(answer)})
            return mock.Mock(content=next(copies))

        copies = iter([b"copy"] * len(counts)) if files is mock.DEFAULT else files
        with mock.patch.object(gv.requests, "get", side_effect=get) as asked, mock.patch.object(gv.time, "sleep"), \
                mock.patch.object(gv, "get_duration", side_effect=lengths), mock.patch.object(gv, "log") as log:
            found = gv.fetch_word_times(surah, ayah, counts, [3.0] * len(counts), reciter)
        self.log = " ".join(call.args[0] for call in log.call_args_list)
        self.asked = [call.args[0] for call in asked.call_args_list]
        return found

    def test_times_that_fit_the_words_and_the_recording_are_used(self):
        first, second = self._fetch("ar.abdurrahmaansudais", 94, 5, [4, 4], SUDAIS)
        self.assertEqual(first, [(0.12, 1.0), (1.01, 1.36), (1.37, 2.14), (2.15, 2.69)])
        self.assertEqual(second, [(0.03, 0.88), (0.89, 1.25), (1.26, 1.94), (1.95, 2.89)])
        self.assertEqual(self.asked, [f"{gv.QURAN_API_BASE}/quran/recitations/3",
                                      "https://verses.quran.com/Sudais/mp3/094005.mp3",
                                      "https://verses.quran.com/Sudais/mp3/094006.mp3"])

    def test_a_count_that_is_off_by_one_is_refused(self):
        self.assertEqual(self._fetch("ar.minshawi", 2, 181, [14], MINSHAWI), [None])
        self.assertIn("2:181: 13 word times for 14 words", self.log)

    def test_one_entry_for_two_words_is_refused_even_if_the_count_fits(self):
        entry = dict(SUDAIS[0], segments=[["0", "2", "120", "1360"], *SUDAIS[0]["segments"][1:]])
        self.assertEqual(self._fetch("ar.abdurrahmaansudais", 94, 5, [4], [entry]), [None])
        self.assertIn("out of order", self.log)

    def test_times_that_run_backwards_are_refused(self):
        entry = dict(SUDAIS[0], segments=[*SUDAIS[0]["segments"][:3], ["3", "4", "1300", "2690"]])
        self.assertEqual(self._fetch("ar.abdurrahmaansudais", 94, 5, [4], [entry]), [None])
        self.assertIn("out of order", self.log)

    def test_times_of_another_recording_are_refused(self):
        first, second = self._fetch("ar.abdurrahmaansudais", 94, 5, [4, 4], SUDAIS, lengths=(3.2, 3.07))
        self.assertIsNone(first)
        self.assertEqual(len(second), 4)
        self.assertIn("94:5: the word times belong to a recording of 3.20s, not 3.00s", self.log)

    def test_an_ayah_that_is_not_in_the_answer_has_no_times(self):
        self.assertIsNone(self._fetch("ar.abdurrahmaansudais", 94, 5, [4, 4], SUDAIS[:1])[1])
        self.assertIn("94:6: 0 word times for 4 words", self.log)

    def test_no_answer_is_tried_twice_and_then_given_up(self):
        for error in (gv.requests.ConnectionError("down"), gv.requests.Timeout("slow")):
            with self.subTest(error=error):
                self.assertEqual(self._fetch("ar.minshawi", 2, 181, [14, 9], error), [None, None])
                self.assertEqual(len(self.asked), 2)
                self.assertIn(f"No word times from Quran.com: {type(error).__name__}", self.log)

    def test_an_answer_that_looks_different_is_given_up(self):
        self.assertEqual(self._fetch("ar.minshawi", 2, 181, [14], [{"key": "2:181"}]), [None])
        self.assertIn("No word times from Quran.com: KeyError", self.log)

    def test_what_was_found_before_the_answers_stopped_is_kept(self):
        def files():
            yield b"copy"
            raise gv.requests.Timeout("slow")

        first, second = self._fetch("ar.abdurrahmaansudais", 94, 5, [4, 4], SUDAIS, files=files())
        self.assertEqual(len(first), 4)
        self.assertIsNone(second)

    def test_there_is_nothing_to_ask_for_muhammad_ayyub(self):
        self.assertEqual(self._fetch("ar.muhammadayyoub", 94, 5, [4, 4]), [None, None])
        self.assertEqual(self.asked, [])
        self.assertIn("no word times for ar.muhammadayyoub", self.log)

    def test_every_other_reciter_in_the_list_has_word_times(self):
        reciters = {verse["reciter"] for verse in gv.load_verses()}
        self.assertEqual(reciters - set(gv.TIMED_RECITATIONS), {"ar.muhammadayyoub"})
        self.assertIn(gv.FALLBACK_RECITER, gv.TIMED_RECITATIONS)


def _heard(text, start=0.0, step=1.0):
    """What Whisper would return for words said one after the other."""
    return [(start + i * step, start + (i + 1) * step, f" {word}") for i, word in enumerate(text.split())]


class PairByLettersTests(unittest.TestCase):
    def _starts(self, text, heard):
        return [times and round(times[0], 2) for times in gv.pair_by_letters(text.split(), heard)]

    def test_every_word_gets_the_time_it_was_heard_at(self):
        self.assertEqual(gv.pair_by_letters(EIGHT.split(), _heard(EIGHT)), [(i, i + 1) for i in range(8)])

    def test_a_number_that_whisper_puts_in_moves_nothing(self):
        heard = [*_heard(FOUR), (4.0, 4.5, "193."), *_heard(FOUR_MORE, 5.0)]
        self.assertEqual(self._starts(EIGHT, heard), [0, 1, 2, 3, 5, 6, 7, 8])

    def test_a_word_heard_as_two_starts_with_the_first(self):
        self.assertEqual(self._starts("كتاب بالعالم قلم", _heard("كتاب بال عالم قلم")), [0, 1, 3])

    def test_two_words_heard_as_one_share_its_time(self):
        self.assertEqual(self._starts("بيت قلم نهر", [(0, 2, "بيتقلم"), (2, 3, "نهر")]), [0, 1, 2])

    def test_the_spelling_of_the_mushaf_is_no_obstacle(self):
        self.assertEqual(self._starts("ٱلكتٰبُ أعلىٰ مكتبة", _heard("الكتاب اعلي مكتبه")), [0, 1, 2])

    def test_a_word_it_did_not_hear_has_no_time(self):
        self.assertEqual(self._starts("بيت قلم شمس", _heard("بيت") + _heard("شمس", 2.0)), [0, None, 2])

    def test_one_letter_in_common_is_not_enough(self):
        self.assertEqual(self._starts("بيت قلم شمس", _heard("بيت قرد شمس")), [0, None, 2])


class TimeWordsTests(unittest.TestCase):
    """Two ayahs of four words each, in recordings of four seconds, unless a test says otherwise."""

    PUBLISHED = [(0.1, 1), (1, 2), (2, 3), (3, 3.9)]

    def _time(self, heard=(), published=(None, None), ayahs=(FOUR, FOUR_MORE)):
        whisper = mock.Mock(side_effect=heard) if isinstance(heard, Exception) else mock.Mock(return_value=list(heard))
        units = [ayah.split() for ayah in ayahs]
        with mock.patch.object(gv, "fetch_word_times", return_value=list(published)), \
                mock.patch.object(gv, "transcribe_word_timestamps", whisper), \
                mock.patch.object(gv, "WHISPER_MODEL_SIZE", "small"), mock.patch.object(gv, "log") as log:
            timed, clocks = gv.time_words(units, 5, 1, "ar.husary", "a.mp3", [float(len(words)) for words in units])
        self.log = " ".join(call.args[0] for call in log.call_args_list)
        self.whisper = whisper
        self.assertEqual([[word.text for word in ayah] for ayah in timed], units)
        return timed, clocks

    @staticmethod
    def _starts(ayah):
        return [round(word.start, 2) for word in ayah]

    def test_published_times_come_first_and_whisper_is_not_run(self):
        (first, second), clocks = self._time(published=(self.PUBLISHED, self.PUBLISHED))
        self.assertEqual(clocks, ["Quran.com", "Quran.com"])
        self.assertEqual(self._starts(first), [0.1, 1, 2, 3])
        self.assertEqual(self._starts(second), [4.1, 5, 6, 7])
        self.assertTrue(all(word.lit for word in first + second))
        self.whisper.assert_not_called()

    def test_whisper_times_only_the_ayah_that_has_no_published_times(self):
        ayahs, clocks = self._time(_heard(EIGHT, 0.3, 0.9), published=(self.PUBLISHED, None))
        self.assertEqual(clocks, ["Quran.com", "Whisper (small)"])
        self.assertEqual([self._starts(ayah) for ayah in ayahs], [[0.1, 1, 2, 3], [4, 4.8, 5.7, 6.6]])

    def test_a_word_it_missed_does_not_pull_the_next_ayah_forward(self):
        heard = _heard(EIGHT)
        (first, second), clocks = self._time(heard[:7])
        self.assertEqual(clocks, ["Whisper (small)", None])
        self.assertEqual(self._starts(first), [0, 1, 2, 3])
        self.assertGreaterEqual(second[0].start, 4)

    def test_a_word_it_missed_shares_the_time_between_its_neighbours(self):
        heard = [times for times in _heard(EIGHT) if times[0] not in (0, 3)]
        self.assertEqual(self._time(heard, (None,), (EIGHT,))[1], [None])
        (ayah,), clocks = self._time([(0.2, 1, " بيت"), *heard], (None,), (EIGHT,))
        self.assertEqual(clocks, ["Whisper (small)"])
        self.assertEqual(self._starts(ayah), [0.2, 1, 2, 3, 4, 5, 6, 7])

    def test_a_word_heard_a_little_too_early_starts_with_its_own_ayah(self):
        heard = _heard(EIGHT)
        heard[4] = (3.6, 5.0, heard[4][2])
        (_, second), clocks = self._time(heard)
        self.assertEqual(clocks[1], "Whisper (small)")
        self.assertEqual(self._starts(second), [4, 5, 6, 7])

    def test_a_word_heard_far_from_its_ayah_does_not_count(self):
        heard = _heard(EIGHT)
        self.assertEqual(self._time([*heard[:4], *_heard(FOUR_MORE, 9.1)])[1], ["Whisper (small)", None])

    def test_an_ayah_of_which_too_little_was_heard_is_shown_whole(self):
        (first, second), clocks = self._time(_heard(EIGHT)[:6])
        self.assertEqual(clocks, ["Whisper (small)", None])
        self.assertTrue(all(word.lit for word in first))
        self.assertFalse(any(word.lit for word in second))
        self.assertEqual((second[0].start, second[-1].end), (4, 8))
        self.assertIn("5:2 is shown whole: Whisper heard 2 of its 4 words", self.log)

    def test_nothing_is_lit_word_by_word_when_whisper_cannot_run(self):
        ayahs, clocks = self._time(RuntimeError("Whisper timing failed: no model"))
        self.assertEqual(clocks, [None, None])
        self.assertFalse(any(word.lit for ayah in ayahs for word in ayah))
        self.assertIn("Whisper timing failed: no model", self.log)

    def test_an_ayah_without_a_length_is_an_error_and_shifts_nothing(self):
        with mock.patch.object(gv, "fetch_word_times", return_value=[None, None]), \
                mock.patch.object(gv, "transcribe_word_timestamps", return_value=_heard(EIGHT)):
            with self.assertRaises(ValueError):
                gv.time_words([FOUR.split(), FOUR_MORE.split()], 5, 1, "ar.husary", "a.mp3", [4.0])

    def test_words_never_start_before_the_one_ahead_of_them(self):
        heard = _heard(EIGHT)
        heard[2], heard[6] = (0.5, 0.6, heard[2][2]), (9.0, 9.5, heard[6][2])
        ayahs, _ = self._time(heard)
        starts = [word.start for ayah in ayahs for word in ayah]
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(all(word.end >= word.start for ayah in ayahs for word in ayah))


def _spoken(text, start=0.0, step=1.0, pauses=()):
    """Words recited one after the other, with half a second of silence after those in pauses."""
    words = []
    for i, unit in enumerate(gv.overlay.word_units(text)):
        words.append(gv.Word(unit, start, start + step))
        start += step + (0.5 if i in pauses else 0)
    return words


def _pages(words, most=6):
    """The pages of an ayah when at most that many words fit on one."""
    return [" ".join(word.text for word in page) for page in gv.split_into_pages(words, lambda page: len(page) <= most)]


class PageTests(unittest.TestCase):
    SIGN = "\u06da"

    def test_a_page_ends_where_the_text_has_a_pause_sign(self):
        self.assertEqual(_pages(_spoken(f"a b c{self.SIGN} d e f")), [f"a b c{self.SIGN}", "d e f"])

    def test_a_phrase_that_fits_stays_whole_wherever_the_reciter_breathes(self):
        self.assertEqual(_pages(_spoken("a b c d e f", pauses=(1, 2))), ["a b c d e f"])

    def test_a_page_keeps_a_sign_with_its_word(self):
        self.assertEqual(_pages(_spoken(f"* a b{self.SIGN} * c d")), [f"* a b{self.SIGN} *", "c d"])

    def test_a_phrase_that_is_over_too_quickly_shares_a_page(self):
        text = f"a b c d{self.SIGN} e f"
        self.assertEqual(_pages(_spoken(text, step=0.4)), [text])
        self.assertEqual(_pages(_spoken(text, step=0.4), most=5), [f"a b c d{self.SIGN}", "e f"])
        text = f"a{self.SIGN} b c d e f"
        self.assertEqual(_pages(_spoken(text, step=0.4)), [text])

    def test_a_phrase_that_is_too_long_is_cut_where_the_reciter_breathes(self):
        self.assertEqual(_pages(_spoken("a b c d e f g h", pauses=(2,))), ["a b c", "d e f g h"])

    def test_without_a_breath_the_pages_have_about_the_same_length(self):
        text = " ".join([WORLD] * 16)
        pages = _pages(_spoken(text))
        self.assertEqual(" ".join(pages), text)
        self.assertEqual(sorted(len(page.split()) for page in pages), [5, 5, 6])

    def test_a_breath_does_not_leave_a_page_that_is_too_quick(self):
        pages = _pages(_spoken(" ".join([WORLD] * 8), step=0.6, pauses=(1,)))
        self.assertEqual([len(page.split()) for page in pages], [4, 4])

    def test_words_that_need_each_other_are_not_parted(self):
        little, exception = "من", "إلا"
        for number, word in ((3, little), (4, exception)):
            words = [WORLD] * 8
            words[number] = word
            with self.subTest(word=word):
                first, second = _pages(_spoken(" ".join(words), pauses=(3,)))
                self.assertFalse(first.endswith(little) or second.startswith(exception))

    def test_a_word_that_is_too_wide_for_the_screen_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "too wide"):
            _pages(_spoken("a b"), most=0)

    def test_turns_follow_the_voice_and_the_first_page_is_always_there(self):
        pages = [_spoken("a b", 0.2), _spoken("c d", 2.2)]
        self.assertEqual(gv.page_turns(pages), [-inf, 2.2 - gv.ANTICIPATION_S])

    def test_a_page_comes_on_early_while_the_reciter_breathes(self):
        turn = gv.page_turns([_spoken("a b", 0), _spoken("c d", 4)])[1]
        self.assertAlmostEqual(turn, 4 - gv.LOOK_AHEAD_S)
        turn = gv.page_turns([_spoken("a b", 0), _spoken("c d", 2.4)])[1]
        self.assertAlmostEqual(turn, 2 + gv.overlay.FADE_OUT_S)

    def test_a_page_that_would_never_show_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no time"):
            gv.page_turns([_spoken("a", 0), _spoken("b", 1, step=0), _spoken("c", 1)])


class FootageTests(unittest.TestCase):
    @staticmethod
    def _clip(title, clip_id=1, duration=20):
        return {"id": clip_id, "url": f"https://www.pexels.com/video/{title}-{clip_id}/", "duration": duration,
                "user": {"name": "Sample"}, "video_files": [{"link": "https://example.test/v", "height": 1920}]}

    def _fetch(self, *results):
        response = mock.Mock(iter_content=lambda chunk_size: [b"clip"])
        response.json.side_effect = [{"videos": videos} for videos in results]
        with mock.patch.object(gv.requests, "get", return_value=response) as get, \
                mock.patch.object(gv.time, "sleep"), mock.patch.dict(os.environ, {"PEXELS_API_KEY": "key"}), \
                tempfile.TemporaryDirectory() as tmp:
            credit = gv.fetch_background_video("sea", os.path.join(tmp, "bg.mp4"))
        return credit, [call.kwargs["params"]["query"] for call in get.call_args_list if "params" in call.kwargs]

    def test_a_clip_whose_title_names_something_unsuitable_is_passed_over(self):
        clips = [self._clip(title, i) for i, title in enumerate(
            ("woman-walking-on-the-beach", "a-horse-in-a-meadow", "church-by-a-lake", "hyperlapse-of-clouds",
             "waves-on-a-shore", "old-cemetery-in-fog"))]
        for _ in range(20):
            credit, queries = self._fetch(clips)
            self.assertEqual(credit["id"], 4)
            self.assertEqual(queries, ["sea"])

    def test_a_word_only_counts_as_a_whole(self):
        # "human", "crossing" and "brandy" hold a word from the list without being it
        self.assertTrue(gv._is_suitable(self._clip("superhuman-crossing-brandywine")))

    def test_the_other_search_is_used_when_nothing_suitable_is_left(self):
        credit, queries = self._fetch([self._clip("man-on-a-cliff")], [self._clip("sea-from-above", 7)])
        self.assertEqual(credit["id"], 7)
        self.assertEqual(queries, ["sea", gv.FALLBACK_SCENERY])

    def test_no_suitable_clip_at_all_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "No background videos"):
            self._fetch([self._clip("two-people")], [self._clip("a-dog")])

    def test_the_searches_themselves_name_nothing_unsuitable_but_fish(self):
        words = {word for verse in gv.load_verses() for word in verse["scenery_query"].split()}
        self.assertEqual(words & gv.UNSUITABLE, {"fish"})


class FfmpegTests(unittest.TestCase):
    def test_the_frames_are_written_to_its_standard_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "out")
            script = "import sys; open(sys.argv[1], 'wb').write(sys.stdin.buffer.read())"
            gv._run_ffmpeg([sys.executable, "-c", script, dest], [b"one", b"two"])
            with open(dest, "rb") as f:
                self.assertEqual(f.read(), b"onetwo")

    def test_it_may_stop_reading_once_it_has_enough(self):
        gv._run_ffmpeg([sys.executable, "-c", "pass"], (b"x" * 100_000 for _ in range(50)))

    def test_a_failure_is_raised_even_in_the_middle_of_the_frames(self):
        with self.assertRaises(subprocess.CalledProcessError):
            gv._run_ffmpeg([sys.executable, "-c", "raise SystemExit(3)"], (b"x" * 100_000 for _ in range(50)))

    def test_it_is_stopped_when_a_frame_cannot_be_drawn(self):
        def frames():
            yield b"one"
            raise RuntimeError("no frame")

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "out")
            script = "import sys, time; sys.stdin.buffer.read(); time.sleep(0.5); open(sys.argv[1], 'w')"
            with self.assertRaisesRegex(RuntimeError, "no frame"):
                gv._run_ffmpeg([sys.executable, "-c", script, dest], frames())
            self.assertFalse(os.path.exists(dest))


@unittest.skipUnless(shutil.which("ffmpeg"), "needs FFmpeg")
class DrawnByFfmpegTests(unittest.TestCase):
    """One short video from a flat clip and silence, made for real."""

    SAND = (230, 150, 90)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        clip, audio, video = (os.path.join(cls.tmp.name, name) for name in ("bg.mp4", "a.wav", "out.mp4"))
        colour = "0x{:02x}{:02x}{:02x}".format(*cls.SAND)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:s=540x960:d=0.4",
                        "-f", "lavfi", "-i", "anullsrc=d=0.4", "-map", "0:v", "-pix_fmt", "yuv420p", clip,
                        "-map", "1:a", audio], check=True)
        ayahs = [_spoken(PHRASE, 0.0, 0.01)]
        cls.tracks = gv.build_screen(ayahs, 0.4, gv.overlay.Footer(PHRASE, "Sample", "5:1"))
        cls.spots = gv.brightest_spots(clip, 0.4)
        cls.dark = gv.overlay.darkness(cls.spots, cls.tracks)
        gv.compose_video(clip, cls.tracks, audio, video, 0.4, 0.0)
        raw = subprocess.run(["ffmpeg", "-v", "error", "-sseof", "-0.05", "-i", video, "-frames:v", "1",
                              "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], check=True, capture_output=True).stdout
        cls.frame = Image.frombytes("RGB", (gv.overlay.WIDTH, gv.overlay.HEIGHT), raw)
        gv.verify_video_has_audio(video)

    def _near(self, got, want, delta=6):
        for a, b in zip(got, want):
            self.assertAlmostEqual(a, b, delta=delta)

    def test_the_clip_is_measured_as_it_is(self):
        self._near(self.spots.getpixel((60, 100)), self.SAND)

    def test_the_land_gets_darker_and_keeps_its_colour(self):
        self.assertGreater(self.dark, 0.1)
        self._near(self.frame.getpixel((540, 100)), [channel * (1 - self.dark) for channel in self.SAND])

    def test_a_recited_word_is_white_where_its_letters_are(self):
        mark = self.tracks[0][0].marks[0]
        x, y = next((x, y) for y in range(mark.mask.height) for x in range(mark.mask.width)
                    if mark.mask.crop((x - 4, y - 4, x + 5, y + 5)).getextrema()[0] == 255)
        self._near(self.frame.getpixel((mark.x + x, mark.y + y)), (255, 255, 255), delta=15)


class ComposeTests(unittest.TestCase):
    def _compose(self, seconds=1.0, delay=0.5, brightest=255):
        tracks = gv.build_screen([_spoken(PHRASE)], 2.0, gv.overlay.Footer(PHRASE, "Sample", "5:1"))
        spots = Image.new("RGB", (135, 240), (brightest,) * 3)
        with mock.patch.object(gv, "_run_ffmpeg") as run, \
                mock.patch.object(gv, "brightest_spots", return_value=spots):
            gv.compose_video("bg.mp4", tracks, "a.mp3", "out.mp4", seconds, delay)
        cmd, frames = run.call_args.args
        return cmd, cmd[cmd.index("-filter_complex") + 1], list(frames)

    def test_encode_settings_follow_the_reels_spec(self):
        cmd, graph, _ = self._compose()
        self.assertIn("+faststart", cmd)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "128k")
        self.assertIn("fps=30", graph)

    def test_ffmpeg_gets_one_picture_of_the_text_for_every_frame(self):
        cmd, _, frames = self._compose(seconds=0.5)
        self.assertEqual(cmd[cmd.index("-framerate") + 1], "30")
        self.assertEqual(cmd[cmd.index("-video_size") + 1], "1080x1920")
        self.assertEqual([len(frame) for frame in frames], [1080 * 1920] * 15)

    def test_the_layer_of_black_is_as_strong_as_the_clip_needs(self):
        self.assertIn(gv.darken_filter(0.66), self._compose(brightest=255)[1])
        self.assertIn(gv.darken_filter(0), self._compose(brightest=30)[1])

    def test_the_sound_waits_as_long_as_the_text(self):
        self.assertIn("adelay=500|500", self._compose(delay=0.5)[1])


class BuildScreenTests(unittest.TestCase):
    FOOTER = gv.overlay.Footer(PHRASE, "Sample Surah", "5:10-11")

    def _build(self, ayahs, translation=None):
        with mock.patch.object(gv.overlay, "ayah_marks", wraps=gv.overlay.ayah_marks) as draw:
            tracks = gv.build_screen(ayahs, 10.0, self.FOOTER, translation)
        return tracks, [call.args for call in draw.call_args_list]

    def test_a_word_starts_to_light_up_just_before_it_is_recited(self):
        tracks, _ = self._build([_spoken(PHRASE, 1.0)])
        self.assertEqual([mark.start for mark in tracks[0][0].marks],
                         [1.0 - gv.ANTICIPATION_S, 2.0 - gv.ANTICIPATION_S])

    def test_an_ayah_without_a_clock_is_white_all_the_time(self):
        ayahs = [_spoken("aa bb", 0), [word._replace(lit=False) for word in _spoken("cc dd", 2)]]
        tracks, _ = self._build(ayahs)
        self.assertEqual([mark.start for mark in tracks[0][1].marks], [None, None])
        self.assertEqual(tracks[0][1].turn, 2 - gv.ANTICIPATION_S)
        self.assertIsNotNone(tracks[0][0].marks[0].start)

    def test_a_page_never_joins_two_ayahs(self):
        tracks, drawn = self._build([_spoken("aa bb", 0), _spoken("cc dd", 2)])
        self.assertEqual([[unit for line in args[0] for unit in line] for args in drawn], [["aa", "bb"], ["cc", "dd"]])
        self.assertEqual([page.turn for page in tracks[0]], [-inf, 2 - gv.ANTICIPATION_S])

    def test_every_page_has_the_size_the_spacing_and_the_middle_of_the_video(self):
        tall = f"{HELLO}\u06d6 {' '.join([WORLD] * 5)}"
        _, drawn = self._build([_spoken(PHRASE, 0), _spoken(tall, 3)])
        self.assertGreater(len(drawn), 1)
        self.assertEqual(len({args[2:] for args in drawn}), 1)

    def test_the_translation_turns_with_the_ayah(self):
        ayahs = [_spoken("aa bb", 0), _spoken("cc dd", 4)]
        (ayah_track, translation_track, last_line), _ = self._build(
            ayahs, (["One short line.", "Another short line."], "Sample Edition"))
        self.assertEqual([page.turn for page in translation_track], [page.turn for page in ayah_track])
        self.assertEqual(len(last_line), 1)

    def test_a_long_translation_is_shown_in_parts_that_stay_as_long_as_they_need(self):
        ayahs = [_spoken("aa bb", 0), _spoken("cc dd", 6)]
        short, long = " ".join(["word"] * 40) + ".", " ".join(["Word", *["word"] * 119]) + "."
        (ayah_track, translation_track, _), _ = self._build(
            ayahs, ([f"{short} {long}", "Another short line."], "Sample Edition"))
        turns = [page.turn for page in translation_track]
        self.assertEqual(len(turns), 3)
        self.assertEqual(turns[-1], ayah_track[1].turn)
        self.assertAlmostEqual(turns[1], turns[2] / 4, delta=0.05)

    def test_the_translation_stands_between_the_ayah_and_the_last_line(self):
        tracks, _ = self._build([_spoken(" ".join([WORLD] * 6))], ([" ".join(["word"] * 60)], "Sample Edition"))
        ayah, translation, last = ([m for page in track for m in page.marks] for track in tracks)
        self.assertLess(max(m.y + m.mask.height for m in ayah), min(m.y for m in translation))
        self.assertLess(max(m.y + m.mask.height for m in translation), min(m.y for m in last))
        self.assertGreaterEqual(min(m.y for m in ayah), gv.overlay.SAFE_TOP)


class ProcessVerseTests(unittest.TestCase):
    def _run(self, out_dir, number, whisper=None, ayah_texts=None, durations=None, clip=600.0, **kwargs):
        def fake_audio(surah, start, end, reciter, dest):
            with open(dest, "wb") as f:
                f.write(b"audio")
            return durations or [4.0], gv.FALLBACK_RECITER

        def clip_length(path):
            return clip if path.endswith("bg.mp4") else sum(durations or [4.0])

        compose = mock.Mock(side_effect=lambda bg, tracks, audio, output, *_: open(output, "wb").close())
        background = mock.Mock(return_value={"id": 7, "url": "https://example.test/7", "photographer": "Sample"})
        patches = mock.patch.multiple(
            gv,
            fetch_ayah_texts=mock.Mock(return_value=(ayah_texts or [" ".join([PHRASE] * 3)],
                                                     "Sample Surah", PHRASE)),
            fetch_audio_with_fallback=fake_audio,
            get_duration=clip_length,
            fetch_word_times=lambda surah, ayah, counts, *_: [None] * len(counts),
            transcribe_word_timestamps=whisper or mock.Mock(return_value=_heard(" ".join([PHRASE] * 3), 0.2, 0.5)),
            fetch_background_video=background,
            loop_softly=mock.DEFAULT,
            compose_video=compose,
            verify_video_has_audio=mock.Mock(),
        )
        with patches as patched, mock.patch.object(gv.time, "sleep"):
            path = gv.process_verse(VERSE, number, 1282, output_dir=out_dir, **kwargs)
        self.loop = patched["loop_softly"]
        return path, compose, background

    @staticmethod
    def _pages(compose):
        """When every page comes on and when its words are recited, from what goes into the video."""
        return [(page.turn, [round(mark.start + gv.ANTICIPATION_S, 3) for mark in page.marks])
                for page in compose.call_args.args[1][0]]

    def test_names_the_file_by_position_and_records_what_it_contains(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, compose, _ = self._run(tmp, 3)
            self.assertEqual(os.path.basename(path), "verse_0003_5_1.mp4")
            with open(os.path.join(tmp, "verse_0003_5_1.json"), encoding="utf-8") as f:
                record = json.load(f)
        self.assertEqual((record["surah"], record["ayah"], record["index"]), (5, 1, 2))
        self.assertEqual(record["reciter"], "ar.husary")
        self.assertEqual(record["reciter_used"], gv.FALLBACK_RECITER)
        self.assertIsNone(record["translation"])
        self.assertEqual(record["word_times"], {"5:1": f"Whisper ({gv.WHISPER_MODEL_SIZE})"})
        self.assertEqual(record["background"]["id"], 7)
        self.assertAlmostEqual(compose.call_args.args[-1], 0.25)

    def test_words_are_timed_inside_the_ayah_being_recited(self):
        words = [*_heard(FOUR, 0.1, 0.9), *_heard(FOUR_MORE, 6.0, 0.4)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(tmp, 1, whisper=mock.Mock(return_value=words),
                                      ayah_texts=[FOUR, FOUR_MORE], durations=[4.0, 4.0])
        first, second = self._pages(compose)
        self.assertEqual(first[1], [0.1, 1.0, 1.9, 2.8])
        self.assertEqual(second[1], [6.0, 6.4, 6.8, 7.2])
        self.assertLess(second[0], 6.0)

    def test_a_page_never_joins_two_ayahs(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gv, "build_screen", wraps=gv.build_screen) as build:
            self._run(tmp, 1, ayah_texts=["aa bb cc dd", "ee ff"], durations=[4.0, 8.0])
        self.assertEqual([[word.text for word in ayah] for ayah in build.call_args.args[0]],
                         [["aa", "bb", "cc", "dd"], ["ee", "ff"]])

    def test_a_mark_that_opens_an_ayah_stays_with_that_ayah(self):
        words = [*_heard(FOUR, 0.1, 0.9), *_heard(FOUR_MORE, 6.0, 0.4)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(tmp, 1, whisper=mock.Mock(return_value=words),
                                      ayah_texts=[FOUR, f"* {FOUR_MORE}"], durations=[4.0, 4.0])
        self.assertEqual([starts[0] for _, starts in self._pages(compose)], [0.1, 6.0])

    def test_footage_shorter_than_the_video_repeats_softly(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(tmp, 1, clip=5.0)
            self.loop.assert_called_once()
            self.assertEqual(compose.call_args.args[0], self.loop.call_args.args[1])
            _, compose, _ = self._run(tmp, 1, clip=60.0)
            self.loop.assert_not_called()

    def test_a_planned_reel_is_named_by_passage_and_has_no_rotation_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _, _ = self._run(tmp, None)
            self.assertEqual(os.path.basename(path), "reel_5_1.mp4")
            with open(os.path.join(tmp, "reel_5_1.json"), encoding="utf-8") as f:
                self.assertIsNone(json.load(f)["index"])

    def test_a_video_without_any_clock_shows_its_ayahs_whole_and_says_so(self):
        failing = mock.Mock(side_effect=RuntimeError("Whisper timing failed: boom"))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gv, "log") as log:
            path, compose, _ = self._run(tmp, 1, whisper=failing, ayah_texts=["aa bb", "cc dd"], durations=[4.0, 4.0])
            self.assertEqual(gv.read_record(path)["word_times"], {"5:1": None, "5:2": None})
        ayah_track = compose.call_args.args[1][0]
        self.assertEqual({mark.start for page in ayah_track for mark in page.marks}, {None})
        logged = " ".join(call.args[0] for call in log.call_args_list)
        self.assertIn("Whisper timing failed: boom", logged)
        self.assertIn("Word times: shown whole 5:1, 5:2", logged)

    def test_the_duration_budget_stops_an_over_long_reel_before_whisper_runs(self):
        whisper = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "over the 5s budget"):
                self._run(tmp, None, whisper=whisper, max_total_s=5)
        whisper.assert_not_called()

    def test_a_daily_passage_over_the_shorts_limit_is_refused_before_whisper_runs(self):
        whisper = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(gv.PassageTooLong):
                self._run(tmp, 1, whisper=whisper, durations=[176.0])
            self.assertEqual(os.listdir(tmp), [])
        whisper.assert_not_called()

    def test_a_daily_passage_that_exactly_fits_the_shorts_limit_is_rendered(self):
        limit = gv.SHORTS_MAX_S - gv.AUDIO_DELAY_S - gv.EXTRA_DURATION_S
        with tempfile.TemporaryDirectory() as tmp:
            path, _, _ = self._run(tmp, 1, durations=[limit])
            self.assertTrue(os.path.isfile(path))

    def test_a_planned_reels_own_budget_replaces_the_shorts_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _, _ = self._run(tmp, None, durations=[200.0], max_total_s=300)
            self.assertTrue(os.path.isfile(path))


class RenderPlanTests(unittest.TestCase):
    def test_a_plan_whose_passage_is_not_verified_is_refused(self):
        plan = {"surah": 5, "ayah": 1, "ayah_end": 1, "name": "Sample", "reciter": "ar.husary",
                "scenery_query": "sea"}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "reel_plan.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(plan, f)
            with self.assertRaisesRegex(RuntimeError, "not verified"):
                gv.render_plan(path)


class RunSummaryTests(unittest.TestCase):
    def test_the_end_of_a_run_says_which_clocks_were_used(self):
        def fake(verse, number, total, subtitles):
            path = os.path.join(tmp, f"{number}.mp4")
            gv.write_record(path, {"word_times": {"94:5": "Quran.com", "94:6": None}})
            return path

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gv, "log") as log, \
                mock.patch.multiple(gv, process_verse=fake, save_log=mock.Mock(), OUTPUT_DIR=tmp), \
                mock.patch.object(gv.shutil, "which", return_value="found"), \
                mock.patch.dict(os.environ, {"PEXELS_API_KEY": "key"}), \
                mock.patch.object(sys, "argv", ["generate_videos.py", "--verse", "63"]):
            gv.main()
        logged = [call.args[0] for call in log.call_args_list]
        self.assertIn("Word times: Quran.com for 1 ayah; shown whole 94:6", logged)


if __name__ == "__main__":
    unittest.main()
