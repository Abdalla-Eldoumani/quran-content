"""Tests for the posting pipeline. Every platform boundary is mocked; nothing is sent."""

import json
import os
import tempfile
import unittest
from unittest import mock

import auto_post
import generate_videos as gv
from video_record import write_record

TOKEN = "tok_0123456789abcdef"
CREDENTIALS = {
    "META_ACCESS_TOKEN": TOKEN, "IG_USER_ID": "17841", "FB_PAGE_ID": "1055",
    "YOUTUBE_CLIENT_ID": "client-id", "YOUTUBE_CLIENT_SECRET": "client-secret-value",
    "YOUTUBE_REFRESH_TOKEN": "refresh-token-value",
}


def _record(index, name, surah, ayah, **extra):
    return {"surah": surah, "ayah": ayah, "ayah_end": ayah, "name": name, "index": index,
            "reciter": "ar.husary", "reciter_used": "ar.husary", "translation": None, **extra}


class _Resp:
    def __init__(self, payload=None, status=200):
        self.status_code, self._payload, self.text = status, payload or {}, json.dumps(payload or {})

    def json(self):
        return self._payload


class PostingCase(unittest.TestCase):
    """Run against a scratch output directory and state file, with logging stubbed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = os.path.join(self.tmp.name, "output")
        self.state = os.path.join(self.tmp.name, "state.json")
        self.write_state({"next_index": 4, "next_post_index": 4, "history": []})
        for patcher in (
            mock.patch.object(gv, "STATE_FILE", self.state),
            mock.patch.object(gv, "OUTPUT_DIR", self.out),
            mock.patch.object(auto_post, "OUTPUT_DIR", self.out),
            mock.patch.object(auto_post, "setup_logging"),
            mock.patch.dict(os.environ, CREDENTIALS),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_state(self, state):
        with open(self.state, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def raw_state(self):
        with open(self.state, "rb") as f:
            return f.read()

    def read_state(self):
        with open(self.state, encoding="utf-8") as f:
            return json.load(f)

    def add_video(self, filename, record=None):
        os.makedirs(self.out, exist_ok=True)
        path = os.path.join(self.out, filename)
        with open(path, "wb") as f:
            f.write(b"video")
        if record is not None:
            write_record(path, record)
        return path

    def stub_platforms(self):
        sent = []
        stubs = {}
        for name in ("post_to_instagram", "post_to_facebook"):
            stubs[name] = lambda video, caption, dry_run=False, _n=name: sent.append((_n, video, caption)) or True
        stubs["post_to_youtube"] = (
            lambda video, title, desc, dry_run=False: sent.append(("post_to_youtube", video, title)) or True)
        patcher = mock.patch.multiple(auto_post, **stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return sent


class DryRunTests(PostingCase):
    def test_a_dry_run_writes_nothing_and_calls_no_api(self):
        before = self.raw_state()
        with mock.patch.object(auto_post, "requests") as net, self.assertLogs("auto_post", "INFO") as logs:
            code = auto_post.main(["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.raw_state(), before)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(net.method_calls, [])
        name = gv.load_verses()[4]["name"]
        self.assertTrue(any(name in line for line in logs.output))

    def test_a_dry_run_of_post_all_leaves_history_alone(self):
        self.add_video("verse_0005_2_1.mp4", _record(4, "Sample One", 2, 1))
        before = self.raw_state()
        self.assertEqual(auto_post.main(["--dry-run", "--post-all"]), 0)
        self.assertEqual(self.raw_state(), before)


class YouTubeUploadTests(PostingCase):
    def _upload(self, status):
        response = {"id": "abc123"}
        if status:
            response["status"] = {"privacyStatus": status}
        service = mock.Mock()
        service.videos.return_value.insert.return_value.execute.return_value = response
        with mock.patch("googleapiclient.discovery.build", return_value=service), \
                mock.patch("googleapiclient.http.MediaFileUpload"), \
                mock.patch("google.oauth2.credentials.Credentials"), \
                self.assertLogs("auto_post", "INFO") as logs:
            ok = auto_post.post_to_youtube("clip.mp4", "Title", "Description")
        return ok, [line for line in logs.output if line.startswith("WARNING")]

    def test_a_private_upload_is_reported_loudly_and_still_counts_as_posted(self):
        ok, warnings = self._upload("private")
        self.assertTrue(ok)
        self.assertEqual(len(warnings), 1)
        self.assertIn("private", warnings[0])

    def test_a_public_upload_raises_no_warning(self):
        ok, warnings = self._upload("public")
        self.assertTrue(ok)
        self.assertEqual(warnings, [])

    def test_a_response_without_a_status_raises_no_warning(self):
        self.assertEqual(self._upload(None)[1], [])


class IdentityTests(PostingCase):
    def test_each_video_is_posted_under_its_own_record(self):
        self.add_video("verse_0005_2_1.mp4", _record(4, "Sample One", 2, 1))
        self.add_video("verse_0010_3_9.mp4", _record(9, "Sample Two", 3, 9, reciter_used="ar.alafasy"))
        sent = self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-all"]), 0)

        captions = [caption for name, _, caption in sent if name == "post_to_instagram"]
        self.assertTrue(captions[0].startswith("Sample One | 2:1"))
        self.assertTrue(captions[1].startswith("Sample Two | 3:9"))
        self.assertIn("Mishary Rashid al-Afasy", captions[1])

        state = self.read_state()
        self.assertEqual([h["index"] for h in state["history"]], [4, 9])
        self.assertEqual([h["passage"] for h in state["history"]], ["2:1", "3:9"])
        self.assertEqual(state["next_post_index"], 10)

    def test_the_summary_names_the_clock_the_words_follow(self):
        times = {"3:9": "Quran.com", "3:10": None}
        self.add_video("verse_0010_3_9.mp4", _record(9, "Sample Two", 3, 9, word_times=times))
        self.stub_platforms()
        with self.assertLogs("auto_post", "INFO") as logs:
            self.assertEqual(auto_post.main(["--post-only"]), 0)
        results = next(i for i, line in enumerate(logs.output) if "Results:" in line)
        self.assertIn("Word times: Quran.com for 1 ayah; shown whole 3:10", logs.output[results + 1])

    def test_a_video_with_no_record_is_skipped_not_guessed_at(self):
        self.add_video("verse_0005_2_1.mp4")
        sent = self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-all"]), 1)
        self.assertEqual(sent, [])
        self.assertEqual(self.read_state()["history"], [])

    def test_a_planned_reel_never_moves_the_rotation_cursor(self):
        self.add_video("reel_2_1.mp4", _record(None, "Sample Reel", 2, 1))
        self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-all"]), 0)
        state = self.read_state()
        self.assertEqual(state["next_post_index"], 4)
        self.assertEqual(state["next_index"], 4)
        self.assertIsNone(state["history"][0]["index"])

    def test_post_only_uses_the_record_of_the_latest_video(self):
        self.add_video("verse_0010_3_9.mp4", _record(9, "Sample Two", 3, 9))
        sent = self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-only"]), 0)
        self.assertIn("Sample Two | 3:9", sent[0][2])
        self.assertEqual(self.read_state()["next_index"], 4)


class ShortsLimitTests(PostingCase):
    """The rotation moves past passages whose video cannot be posted as a Short."""

    def _render(self, too_long):
        def fake(verse, number, total):
            if number in too_long:
                raise gv.PassageTooLong("audio too long")
            return self.add_video(f"verse_{number:04d}_{verse['surah']}_{verse['ayah']}.mp4",
                                  _record(number - 1, verse["name"], verse["surah"], verse["ayah"]))
        return mock.patch.object(auto_post, "process_verse", side_effect=fake)

    def test_a_too_long_passage_is_skipped_and_the_next_one_that_fits_is_posted(self):
        sent = self.stub_platforms()
        with self._render({5, 6}) as render, self.assertLogs("auto_post", "WARNING") as logs:
            self.assertEqual(auto_post.main([]), 0)
        self.assertEqual([c.args[1] for c in render.call_args_list], [5, 6, 7])
        self.assertEqual(len(logs.output), 2)
        name = gv.load_verses()[6]["name"]
        self.assertTrue(any(caption.startswith(name) for _, _, caption in sent))
        state = self.read_state()
        self.assertEqual([h["index"] for h in state["history"]], [6])
        self.assertEqual((state["next_index"], state["next_post_index"]), (7, 7))

    def test_the_daily_job_starts_after_the_passages_post_all_sent(self):
        self.write_state({"next_index": 0, "next_post_index": 0, "history": []})
        for i, verse in enumerate(gv.load_verses()[:3]):
            self.add_video(f"verse_{i + 1:04d}.mp4", _record(i, verse["name"], verse["surah"], verse["ayah"]))
        self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-all"]), 0)
        with self._render(set()) as render:
            self.assertEqual(auto_post.main([]), 0)
        self.assertEqual([c.args[1] for c in render.call_args_list], [4])

    def test_the_daily_job_passes_over_a_passage_posted_out_of_turn(self):
        verse = gv.load_verses()[5]
        self.add_video("verse_0006.mp4", {**_record(5, verse["name"], verse["surah"], verse["ayah"]),
                                          "ayah_end": verse["ayah_end"]})
        self.stub_platforms()
        self.assertEqual(auto_post.main(["--post-only"]), 0)
        with self._render(set()) as render:
            auto_post.main([])
            auto_post.main([])
        self.assertEqual([c.args[1] for c in render.call_args_list], [5, 7])

    def test_generate_only_moves_the_cursor_past_the_skipped_passages(self):
        with self._render({5}), self.assertLogs("auto_post", "WARNING"):
            self.assertEqual(auto_post.main(["--generate-only"]), 0)
        self.assertEqual(self.read_state()["next_index"], 6)

    def test_the_cursor_wraps_to_the_start_of_the_rotation(self):
        total = len(gv.load_verses())
        self.write_state({"next_index": total - 1, "next_post_index": total - 1, "history": []})
        with self._render({total}), self.assertLogs("auto_post", "WARNING"):
            self.assertEqual(auto_post.main(["--generate-only"]), 0)
        self.assertEqual(self.read_state()["next_index"], 1)

    def test_no_passage_fitting_posts_nothing_and_leaves_the_state_alone(self):
        sent = self.stub_platforms()
        before = self.raw_state()
        with mock.patch.object(auto_post, "process_verse", side_effect=gv.PassageTooLong("too long")), \
                self.assertLogs("auto_post", "ERROR"):
            self.assertEqual(auto_post.main([]), 2)
        self.assertEqual(sent, [])
        self.assertEqual(self.raw_state(), before)

    def test_a_dry_run_still_writes_nothing(self):
        before = self.raw_state()
        with mock.patch.object(auto_post, "process_verse") as render:
            self.assertEqual(auto_post.main(["--dry-run"]), 0)
        render.assert_not_called()
        self.assertEqual(self.raw_state(), before)


class CredentialHandlingTests(PostingCase):
    def test_instagram_sends_the_token_in_a_header_only(self):
        video = self.add_video("verse_0005_2_1.mp4")
        calls = []

        def respond(method, url, **kwargs):
            calls.append((method, url, kwargs))
            if url.endswith("/media"):
                return _Resp({"id": "c1", "uri": "https://rupload.example.test/c1"})
            if url.endswith("/c1") and method == "get":
                return _Resp({"status_code": "FINISHED"})
            if url.endswith("/media_publish"):
                return _Resp({"id": "p1"})
            return _Resp()

        net = mock.Mock()
        net.get.side_effect = lambda url, **kw: respond("get", url, **kw)
        net.post.side_effect = lambda url, **kw: respond("post", url, **kw)
        with mock.patch.object(auto_post, "requests", net), mock.patch.object(auto_post.time, "sleep"):
            self.assertTrue(auto_post.post_to_instagram(video, "caption text"))

        self.assertEqual(len(calls), 5)
        for method, url, kwargs in calls:
            self.assertNotIn(TOKEN, url)
            self.assertNotIn("access_token", json.dumps(kwargs.get("params") or {}))
            if isinstance(kwargs.get("data"), dict):
                self.assertNotIn("access_token", kwargs["data"])
            self.assertEqual(kwargs["headers"]["Authorization"], f"OAuth {TOKEN}")

    def test_facebook_sends_the_token_in_a_header_only(self):
        video = self.add_video("verse_0005_2_1.mp4")
        net = mock.Mock()
        net.post.return_value = _Resp({"id": "v1"})
        with mock.patch.object(auto_post, "requests", net):
            self.assertTrue(auto_post.post_to_facebook(video, "caption text"))
        kwargs = net.post.call_args.kwargs
        self.assertNotIn("access_token", kwargs["data"])
        self.assertEqual(kwargs["headers"]["Authorization"], f"OAuth {TOKEN}")

    def test_redact_masks_credential_values_and_query_parameters(self):
        line = f"GET /me?access_token=abc123&x=1 failed for {TOKEN} and refresh-token-value"
        masked = auto_post.redact(line)
        self.assertNotIn("abc123", masked)
        self.assertNotIn(TOKEN, masked)
        self.assertNotIn("refresh-token-value", masked)
        self.assertIn("x=1", masked)


if __name__ == "__main__":
    unittest.main()
