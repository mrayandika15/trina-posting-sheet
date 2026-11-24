from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import traceback
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from automation import notify  # noqa: E402

SECRET = "https://example.invalid/in/tax_in_" + "A" * 43
class Fake:
    def __init__(self, *statuses):
        self.statuses, self.calls = list(statuses), []

    def __call__(self, url, data, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(data), "headers": headers, "timeout": timeout})
        next_status = self.statuses.pop(0) if self.statuses else 200
        if isinstance(next_status, Exception):
            raise next_status
        return next_status

    @property
    def cards(self):
        return [c["body"] for c in self.calls]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = Path(tmp.name) / "env"
        env.write_text(f"{notify.ENV_KEY}={SECRET}\n")
        for patcher in (mock.patch.object(notify, "ENV_FILE", env),
                        mock.patch.object(notify, "RETRY_DELAY", 0), mock.patch.object(notify, "http_sender", self._no_network)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _no_network(*_args):
        raise AssertionError("a test tried to use the network")


class SendCard(Base):
    def test_shape(self):
        fake = Fake()
        self.assertEqual(notify.send_card("T", "Body", "https://x.test/a", "th", sender=fake), 200)
        call = fake.calls[0]
        self.assertEqual(call["body"], {"title": "T", "text": "Body", "link": "https://x.test/a", "thread": "th"})
        self.assertEqual(call["headers"]["Content-Type"], "application/json")
        self.assertEqual(call["timeout"], 15)

    def test_limits_count_utf16(self):
        fake = Fake()
        notify.send_card("t" * 500, "😀" * 3000, sender=fake)
        self.assertLessEqual(len(fake.cards[0]["title"]), 200)
        self.assertLessEqual(len(fake.cards[0]["text"].encode("utf-16-le")) // 2, 4000)

    def test_retry_once_on_5xx_with_same_key(self):
        fake = Fake(503, 200)
        self.assertEqual(notify.send_card("T", "B", sender=fake), 200)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["headers"]["Idempotency-Key"], fake.calls[1]["headers"]["Idempotency-Key"])

    def test_retry_once_on_network_then_gives_up(self):
        fake = Fake(OSError("down"), OSError("down"), 200)
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=fake)
        self.assertEqual(len(fake.calls), 2)

    def test_no_retry_on_4xx(self):
        fake = Fake(429)
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=fake)
        self.assertEqual(len(fake.calls), 1)

    def test_secret_never_in_error(self):
        errors = [urllib.error.URLError(f"failed {SECRET}"), urllib.error.HTTPError(SECRET, 500, f"bad {SECRET}", {}, None)]
        for err in errors:
            fake = Fake(err, err)
            with self.assertRaises(notify.NotifyError) as caught:
                notify.send_card("T", "B", sender=fake)
            shown = "".join(traceback.format_exception(type(caught.exception), caught.exception, caught.exception.__traceback__))
            self.assertNotIn("tax_in_", shown)
            self.assertNotIn("example.invalid", shown)
            self.assertIsNone(caught.exception.__context__)

    def test_secret_scrubbed_from_card(self):
        fake = Fake()
        notify.send_card(f"T {SECRET}", f"B {SECRET}", sender=fake)
        self.assertNotIn("tax_in_", json.dumps(fake.cards[0]))

    def test_missing_key_is_clear(self):
        notify.ENV_FILE.write_text("OTHER=1\n")
        with self.assertRaises(notify.NotifyError):
            notify.send_card("T", "B", sender=Fake())


class Cli(Base):
    def test_error_output_has_no_secret(self):
        err = io.StringIO()
        with mock.patch.object(notify, "http_sender", side_effect=OSError(SECRET)), contextlib.redirect_stderr(err):
            self.assertEqual(notify.main(["test"]), 1)
        self.assertNotIn("tax_in_", err.getvalue())


if __name__ == "__main__":
    unittest.main()
