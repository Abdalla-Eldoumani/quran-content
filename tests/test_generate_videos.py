"""Tests for the video pipeline with every network, Whisper and ffmpeg boundary mocked.

Text fixtures are placeholder tokens and neutral phrases written as escapes; no
religious text appears in this file.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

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
    VERSES = [{"verse_key": "5:1", "text_uthmani": " aa bb cc "},
              {"verse_key": "5:2", "text_uthmani": "dd ee"},
              {"verse_key": "5:3", "text_uthmani": "ff"}]
    CHAPTER = {"chapter": {"name_simple": "Sample", "name_arabic": "عينة"}}

    def _fetch(self, surah, start, end, verses=None):
        payloads = {"quran/verses/uthmani": {"verses": self.VERSES if verses is None else verses},
                    f"chapters/{surah}": self.CHAPTER}
        calls = []

        def fake(url, params, timeout):
            calls.append((url, params))
            return _Response(payloads[url.removeprefix(gv.QURAN_API_BASE + "/")])

        with mock.patch.object(gv.requests, "get", side_effect=fake):
            return gv.fetch_ayah_texts(surah, start, end), calls

    def test_returns_the_requested_ayahs_in_order_with_outer_whitespace_trimmed(self):
        (texts, name, name_ar), _ = self._fetch(5, 1, 2)
        self.assertEqual(texts, ["aa bb cc", "dd ee"])
        self.assertEqual((name, name_ar), ("Sample", "عينة"))

    def test_ayah_one_is_kept_whole_because_the_source_adds_no_basmala(self):
        (texts, _, _), _ = self._fetch(5, 1, 1)
        self.assertEqual(texts, ["aa bb cc"])

    def test_a_chapter_costs_two_requests_however_long_the_range(self):
        _, calls = self._fetch(5, 1, 3)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], {"chapter_number": 5})

    def test_an_ayah_the_source_does_not_return_aborts_the_reel(self):
        with self.assertRaisesRegex(RuntimeError, "no Arabic text"):
            self._fetch(5, 1, 4)

    def test_a_blank_ayah_aborts_the_reel(self):
        blank = [{"verse_key": "5:1", "text_uthmani": "  "}]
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
    def test_chunks_keep_marks_with_their_word(self):
        self.assertEqual(gv.split_into_chunks("a b c d e * f g h"), ["a b c d e *", "f g h"])

    def test_a_last_chunk_of_one_or_two_words_joins_the_one_before(self):
        self.assertEqual(gv.split_into_chunks("a b c d e f g h i j k l"), ["a b c d e", "f g h i j k l"])
        self.assertEqual(gv.split_into_chunks("a b c d e f"), ["a b c d e f"])
        self.assertEqual(gv.split_into_chunks("a b"), ["a b"])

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


class ComposeTests(unittest.TestCase):
    def _compose(self, timings, delay=0.5):
        captured = []
        with mock.patch.object(gv, "_run_ffmpeg", side_effect=captured.append):
            gv.compose_video("bg.mp4", [f"ov{i}.png" for i in range(len(timings))], timings,
                             "a.mp3", "out.mp4", 10.0, delay)
        return captured[0]

    def test_an_overlay_turns_off_when_the_next_one_turns_on(self):
        cmd = self._compose([(0.0, 5.0), (2.0, 6.0)])
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("gte(t,0.350)*lt(t,2.350)", graph)
        self.assertIn("gte(t,2.350)*lt(t,6.500)", graph)

    def test_encode_settings_follow_the_reels_spec(self):
        cmd = self._compose([(0.0, 1.0)])
        self.assertIn("+faststart", cmd)
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "128k")
        self.assertIn("fps=30", cmd[cmd.index("-filter_complex") + 1])

    def test_an_overlay_that_would_never_show_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no time"):
            self._compose([(2.0, 1.0)])


class BuildOverlaysTests(unittest.TestCase):
    FOOTER = gv.overlay.Footer(PHRASE, "Sample Surah", "5:10-11")

    def test_daily_overlays_follow_the_chunk_timings(self):
        timings = [(0.2, 2.0), (2.2, 4.0)]
        with tempfile.TemporaryDirectory() as tmp:
            paths, out = gv.build_overlays([PHRASE, PHRASE], timings, 4.0, self.FOOTER, tmp)
            self.assertEqual(out, timings)
            self.assertTrue(all(os.path.getsize(p) > 0 for p in paths))

    def test_the_panel_is_sized_for_the_tallest_line_of_the_whole_video(self):
        tall = f"{HELLO} \u06d6 {WORLD}"
        timings = [(0.2, 2.0), (2.2, 4.0)]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gv.overlay, "make_frame", wraps=gv.overlay.make_frame) as make_frame:
            gv.build_overlays([PHRASE, tall], timings, 4.0, self.FOOTER, tmp)
        self.assertEqual(make_frame.call_args.kwargs["ink"], gv.overlay.measure_ink([tall]))

    def test_translation_switches_exactly_on_the_ayah_boundary(self):
        timings = [(0.1, 2.0), (2.2, 4.5)]
        translation = ([2.0, 3.0], 10, {10: "One short line.", 11: "Another short line."}, "Sample Edition")
        with tempfile.TemporaryDirectory() as tmp:
            paths, out = gv.build_overlays([PHRASE, PHRASE], timings, 5.0, self.FOOTER, tmp,
                                           translation=translation)
            self.assertEqual(len(paths), len(out))
        self.assertEqual(out[0][0], 0.1)
        self.assertEqual(out[-1][1], 5.0)
        for (start, end), (next_start, _) in zip(out, out[1:]):
            self.assertLess(start, end)
            self.assertLessEqual(end, next_start)
        self.assertIn((2.0, 2.2), out)


class ProcessVerseTests(unittest.TestCase):
    def _run(self, out_dir, number, whisper=None, ayah_texts=None, durations=None, **kwargs):
        def fake_audio(surah, start, end, reciter, dest):
            with open(dest, "wb") as f:
                f.write(b"audio")
            return durations or [4.0], gv.FALLBACK_RECITER

        compose = mock.Mock(side_effect=lambda *a, **k: open(a[4], "wb").close())
        background = mock.Mock(return_value={"id": 7, "url": "https://example.test/7", "photographer": "Sample"})
        patches = mock.patch.multiple(
            gv,
            fetch_ayah_texts=mock.Mock(return_value=(ayah_texts or [" ".join([PHRASE] * 3)],
                                                     "Sample Surah", PHRASE)),
            fetch_audio_with_fallback=fake_audio,
            get_audio_duration=mock.Mock(return_value=sum(durations or [4.0])),
            transcribe_word_timestamps=whisper or mock.Mock(return_value=([(0.2, 0.5)] * 6, 0.2)),
            fetch_background_video=background,
            compose_video=compose,
            verify_video_has_audio=mock.Mock(),
        )
        with patches, mock.patch.object(gv.time, "sleep"):
            path = gv.process_verse(VERSE, number, 1282, output_dir=out_dir, **kwargs)
        return path, compose, background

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

    def test_chunks_are_timed_inside_the_ayah_being_recited(self):
        words = [(0.1, 0.9), (1.0, 1.8), (2.0, 2.8), (3.0, 3.8), (6.0, 7.8)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(
                tmp, 1, whisper=mock.Mock(return_value=(words, 0.1)),
                ayah_texts=["aa bb cc dd", "ee ff gg hh"], durations=[4.0, 4.0])
        timings = compose.call_args.args[2]
        self.assertEqual(timings[1][0], 6.0)

    def test_a_chunk_never_joins_two_ayahs(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gv, "build_overlays", wraps=gv.build_overlays) as build:
            self._run(tmp, 1, ayah_texts=["aa bb cc dd", "ee ff gg hh ii jj kk ll"], durations=[4.0, 8.0])
        self.assertEqual(build.call_args.args[0], ["aa bb cc dd", "ee ff gg hh ii", "jj kk ll"])

    def test_a_mark_that_opens_an_ayah_stays_with_that_ayah(self):
        words = [(0.1, 0.9), (1.0, 1.8), (2.0, 2.8), (3.0, 3.8), (6.0, 7.8)]
        with tempfile.TemporaryDirectory() as tmp:
            _, compose, _ = self._run(
                tmp, 1, whisper=mock.Mock(return_value=(words, 0.1)),
                ayah_texts=["aa bb cc dd", "* ee ff gg hh"], durations=[4.0, 4.0])
        self.assertEqual([start for start, _ in compose.call_args.args[2]], [0.1, 6.0])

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
