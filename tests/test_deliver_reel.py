"""Tests for the reel email: TLS settings, attachment handling and the subject line."""

import os
import ssl
import tempfile
import unittest
from unittest import mock

import deliver_reel
from video_record import write_record


class SendMessageTests(unittest.TestCase):
    def _send(self, port):
        msg = {"Message-ID": "<id@example.test>"}
        with mock.patch.object(deliver_reel.smtplib, "SMTP") as plain, \
                mock.patch.object(deliver_reel.smtplib, "SMTP_SSL") as implicit:
            result = deliver_reel.send_message(msg, "smtp.example.test", port, "user", "secret")
        return result, plain, implicit

    def test_starttls_uses_a_context_that_verifies_the_certificate_and_hostname(self):
        _, plain, implicit = self._send(587)
        server = plain.return_value
        context = server.starttls.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        names = [c[0] for c in server.method_calls if c[0] in ("starttls", "login", "send_message")]
        self.assertEqual(names, ["starttls", "login", "send_message"])
        implicit.assert_not_called()

    def test_port_465_uses_implicit_tls_with_the_same_context(self):
        _, plain, implicit = self._send(465)
        context = implicit.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        plain.assert_not_called()
        implicit.return_value.starttls.assert_not_called()
        implicit.return_value.login.assert_called_once_with("user", "secret")


class ReelDirectoryTests(unittest.TestCase):
    def _reel(self, tmp, size=100):
        mp4 = os.path.join(tmp, "reel_5_1.mp4")
        with open(mp4, "wb") as f:
            f.write(b"x" * size)
        write_record(mp4, {"surah": 5, "ayah": 1, "ayah_end": 2, "name": "Sample Name"})
        with open(os.path.join(tmp, "caption.txt"), "w", encoding="utf-8") as f:
            f.write("Sample caption")
        return mp4

    def test_subject_comes_from_the_record_beside_the_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._reel(tmp)
            msg, attached, _ = deliver_reel.build_message(tmp, "me@example.test", "you@example.test")
        self.assertEqual(msg["Subject"], "Planned reel: Sample Name (5:1-2)")
        self.assertTrue(attached)

    def test_a_video_over_the_limit_is_noted_by_path_not_attached(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._reel(tmp)
            with mock.patch.object(deliver_reel, "SIZE_LIMIT_BYTES", 10):
                msg, attached, _ = deliver_reel.build_message(tmp, "me@example.test", "you@example.test")
        self.assertFalse(attached)
        self.assertIn("reel_5_1.mp4", msg.get_content())

    def test_two_videos_in_one_directory_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a.mp4", "b.mp4"):
                open(os.path.join(tmp, name), "wb").close()
            with self.assertRaisesRegex(ValueError, "more than one mp4"):
                deliver_reel.find_mp4(tmp)

    def test_a_directory_with_no_video_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(deliver_reel.find_mp4(tmp))


if __name__ == "__main__":
    unittest.main()
