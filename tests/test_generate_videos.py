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
    class _Word:
        def __init__(self, start, end):
            self.start, self.end = start, end

    class _Segment:
        def __init__(self, words):
            self.words = words

    class _Model:
        def __init__(self, segments):
            self._segments = segments

        def transcribe(self, *args, **kwargs):
            return iter(self._segments), None

    def test_returns_word_times_and_the_speech_onset(self):
        words = [self._Word(0.4, 0.7), self._Word(0.8, 1.1)]
        model = self._Model([self._Segment(words)])
        with mock.patch.object(gv, "get_whisper_model", return_value=model):
            segments, onset = gv.transcribe_word_timestamps("a.mp3")
        self.assertEqual(segments, [(0.4, 0.7), (0.8, 1.1)])
        self.assertEqual(onset, 0.4)

    def test_a_model_that_cannot_run_is_fatal_and_says_why(self):
        with mock.patch.object(gv, "get_whisper_model", side_effect=TypeError("metadata_errors")):
            with self.assertRaisesRegex(RuntimeError, "Whisper timing failed: TypeError: metadata_errors"):
                gv.transcribe_word_timestamps("a.mp3")

    def test_hearing_no_words_is_fatal(self):
        with mock.patch.object(gv, "get_whisper_model", return_value=self._Model([])):
            with self.assertRaisesRegex(RuntimeError, "no words detected"):
                gv.transcribe_word_timestamps("a.mp3")


class ChunkingTests(unittest.TestCase):
    def test_chunk_to_segment_mapping_covers_every_segment_proportionally(self):
        ranges = gv._map_chunks_to_segments([5, 5], num_segments=8)
        self.assertEqual(ranges, [(0, 4), (4, 8)])

    def test_chunk_timings_run_from_first_to_last_word_of_each_chunk(self):
        segments = [(0.0, 0.4), (0.5, 0.9), (1.0, 1.4), (1.5, 1.9)]
        self.assertEqual(gv.build_whisper_chunk_timings(segments, [2, 2]),
                         [(0.0, 0.9), (1.0, 1.9)])


class AnchoredTimingTests(unittest.TestCase):
    # two ayahs of four words each; the second is recited from 4.0s
    SPANS = [(4, 0.0, 4.0), (4, 4.0, 8.0)]
    # Whisper heard three of the first ayah's words and two of the second's
    HEARD = [(0.1, 0.9), (1.5, 2.2), (2.8, 3.8), (4.2, 5.2), (6.0, 7.6)]

    def test_proportional_timing_starts_the_second_ayah_too_early(self):
        timings = gv.build_whisper_chunk_timings(self.HEARD, [4, 4])
        self.assertLess(timings[1][0], 4.0)

    def test_a_missed_word_does_not_pull_the_next_ayah_forward(self):
        timings = gv.build_whisper_chunk_timings(self.HEARD, [4, 4], ayah_spans=self.SPANS)
        self.assertEqual(timings, [(0.1, 3.8), (4.2, 7.6)])

    def test_an_ayah_whisper_heard_nothing_in_is_spread_over_its_span(self):
        heard = [(0.1, 0.9), (1.0, 1.8)]
        timings = gv.build_whisper_chunk_timings(
            heard, [3, 3], ayah_spans=[(2, 0.0, 2.0), (4, 2.0, 6.0)])
        self.assertEqual(timings, [(0.1, 3.0), (3.0, 6.0)])

    def test_a_word_that_runs_past_the_last_span_still_belongs_to_the_last_ayah(self):
        heard = [(0.1, 0.9), (7.9, 8.5)]
        timings = gv.build_whisper_chunk_timings(
            heard, [1, 1], ayah_spans=[(1, 0.0, 4.0), (1, 4.0, 8.0)])
        self.assertEqual(timings, [(0.1, 0.9), (7.9, 8.5)])

    def test_chunk_starts_never_run_backwards(self):
        heard = [(0.1, 3.9), (3.5, 4.4), (4.5, 6.0)]
        timings = gv.build_whisper_chunk_timings(
            heard, [1, 1, 1], ayah_spans=[(2, 0.0, 4.0), (1, 4.0, 8.0)])
        starts = [t[0] for t in timings]
        self.assertEqual(starts, sorted(starts))

    def test_chunks_that_share_one_heard_word_still_get_time_each(self):
        # six words in the ayah, and Whisper heard only one long one
        timings = gv.build_whisper_chunk_timings([(0.0, 6.0)], [5, 1], ayah_spans=[(6, 0.0, 6.0)])
        self.assertEqual(timings, [(0.0, 5.0), (5.0, 6.0)])

    def test_spans_that_do_not_cover_the_text_are_an_error(self):
        with self.assertRaises(ValueError):
            gv.build_whisper_chunk_timings(self.HEARD, [5, 4], ayah_spans=self.SPANS)

    def test_spans_pair_each_ayah_with_its_slice_of_the_audio(self):
        self.assertEqual(gv._ayah_spans(["aa bb", "cc"], [1.0, 2.0]), [(2, 0.0, 1.0), (1, 1.0, 3.0)])

    def test_spans_are_dropped_when_a_duration_is_missing(self):
        self.assertIsNone(gv._ayah_spans(["aa bb", "cc"], [1.0]))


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

    def test_a_long_translation_is_shown_in_equal_parts_while_its_ayah_is_recited(self):
        ayahs = [_spoken("aa bb", 0), _spoken("cc dd", 6)]
        (ayah_track, translation_track, _), _ = self._build(
            ayahs, ([" ".join(["word"] * 200), "Another short line."], "Sample Edition"))
        turns = [page.turn for page in translation_track]
        self.assertGreater(len(turns), 2)
        self.assertEqual(turns[-1], ayah_track[1].turn)
        parts = [0.0, *turns[1:]]
        for a, b, c in zip(parts, parts[1:], parts[2:]):
            self.assertAlmostEqual(b - a, c - b)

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
            transcribe_word_timestamps=whisper or mock.Mock(return_value=([(0.2, 0.5)] * 6, 0.2)),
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
        self.assertEqual(record["background"]["id"], 7)
        self.assertAlmostEqual(compose.call_args.args[-1], 0.25)

    def test_words_are_timed_inside_the_ayah_being_recited(self):
        words = [(0.1, 0.9), (1.0, 1.8), (2.0, 2.8), (3.0, 3.8), (6.0, 7.8)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(
                tmp, 1, whisper=mock.Mock(return_value=(words, 0.1)),
                ayah_texts=["aa bb cc dd", "ee ff gg hh"], durations=[4.0, 4.0])
        first, second = self._pages(compose)
        self.assertEqual(first[1], [0.1, 1.0, 2.0, 3.0])
        self.assertEqual(second[1][0], 6.0)
        self.assertLess(second[0], 6.0)

    def test_a_page_never_joins_two_ayahs(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gv, "build_screen", wraps=gv.build_screen) as build:
            _, compose, _ = self._run(tmp, 1, ayah_texts=["aa bb cc dd", "ee ff"], durations=[4.0, 8.0])
        self.assertEqual([[word.text for word in ayah] for ayah in build.call_args.args[0]],
                         [["aa", "bb", "cc", "dd"], ["ee", "ff"]])
        self.assertEqual([len(starts) for _, starts in self._pages(compose)], [4, 2])

    def test_a_mark_that_opens_an_ayah_stays_with_that_ayah(self):
        words = [(0.1, 0.9), (1.0, 1.8), (2.0, 2.8), (3.0, 3.8), (6.0, 7.8)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(
                tmp, 1, whisper=mock.Mock(return_value=(words, 0.1)),
                ayah_texts=["aa bb cc dd", "* ee ff gg hh"], durations=[4.0, 4.0])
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

    def test_whisper_failure_stops_the_video_before_any_footage_is_fetched(self):
        failing = mock.Mock(side_effect=RuntimeError("Whisper timing failed: boom"))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(RuntimeError, "Whisper timing failed"):
                self._run(tmp, 1, whisper=failing)
            self.assertEqual(os.listdir(tmp), [])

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


if __name__ == "__main__":
    unittest.main()
