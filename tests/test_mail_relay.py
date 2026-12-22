"""The mail relay: mailer.py -> deploy/mail_relay.py over HTTP, with the SMTP step replaced. No email is sent."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from email.message import EmailMessage
from http.server import ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, ".."), os.path.join(HERE, "..", "deploy")]
import mail_relay as R  # noqa: E402
import mailer  # noqa: E402

KEY = "k" * 40


class Relay(unittest.TestCase):
    def setUp(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), R.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/mail-relay"
        e = {k: v for k, v in os.environ.items() if not k.startswith("LABELTOOL_SMTP")}
        e.update(LABELTOOL_SMTP_RELAY_URL=self.url, LABELTOOL_SMTP_RELAY_KEY=KEY, LABELTOOL_SMTP_USER="tool@example.org",
                 LABELTOOL_ADMIN_EMAIL="boss@example.org", LABELTOOL_PUBLIC_URL="https://t.example.org")
        for p in (mock.patch.dict(os.environ, e, clear=True), mock.patch.object(R, "deliver")):
            m = p.start()
            self.addCleanup(p.stop)
        self.deliver = m
        R._seen.clear()

    def post(self, body, stamp=None, sig=None):
        stamp = stamp or str(int(time.time()))
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "X-Relay-Time": stamp, "X-Relay-Signature": R.signature(KEY, stamp, body) if sig is None else sig})
        try:
            return urllib.request.urlopen(req, timeout=10).status
        except urllib.error.HTTPError as e:
            return e.code

    def test_mail_goes_through(self):
        self.assertTrue(mailer.configured())
        msg = EmailMessage()
        msg["To"], msg["Subject"], msg["Reply-To"] = "a@example.org", "Erişiminiz onaylandı", "boss@example.org"
        msg.set_content("Merhaba Şule\n")
        mailer._relay(msg)
        got = self.deliver.call_args[0][0]
        self.assertEqual((got["To"], got["Subject"], got["Reply-To"]),
                         ("a@example.org", "Erişiminiz onaylandı", "boss@example.org"))
        self.assertIn("tool@example.org", got["From"])
        self.assertEqual(got.get_content(), "Merhaba Şule\n")

    def test_failure_is_reported(self):
        self.deliver.side_effect = OSError("down")
        msg = EmailMessage()
        msg["To"], msg["Subject"] = "a@example.org", "x"
        msg.set_content("x")
        with self.assertRaises(urllib.error.HTTPError):
            mailer._relay(msg)

    def test_refusals(self):
        body = json.dumps(dict(to="a@example.org", subject="s", text="t")).encode()
        self.assertEqual(self.post(body, sig="0" * 64), 403)
        self.assertEqual(self.post(body, sig=""), 403)
        self.assertEqual(self.post(body, stamp=str(int(time.time()) - 900)), 403)
        self.assertEqual(self.post(b"x" * (R.MAX_BODY + 1)), 413)
        self.assertEqual(self.post(json.dumps(dict(to="a@example.org, b@example.org", subject="s", text="t")).encode()), 400)
        self.assertEqual(self.post(json.dumps(dict(to="a@example.org", subject="s\nBcc: c@example.org", text="t")).encode()), 400)
        self.deliver.assert_not_called()
        stamp = str(int(time.time()))
        self.assertEqual(self.post(body, stamp=stamp), 200)
        self.assertEqual(self.post(body, stamp=stamp), 403)       # the same message again
        self.assertEqual(self.deliver.call_count, 1)
        with mock.patch.object(R, "MAX_PER_HOUR", 1):
            self.assertEqual(self.post(body + b" "), 429)
        with mock.patch.dict(os.environ, LABELTOOL_SMTP_RELAY_KEY=""):
            self.assertEqual(self.post(body + b"  "), 403)


if __name__ == "__main__":
    unittest.main()
