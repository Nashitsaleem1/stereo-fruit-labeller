"""Send the tool's email from a second machine, for a server whose host blocks the mail ports (DigitalOcean does).

Runs on the old server, behind its HTTPS address, and does two things:
  - GET: forwards the old link to the tool's new address;
  - POST /mail-relay: sends one email through the SMTP account in this machine's environment.
Only the labelling server can send: each message is signed with a shared key (LABELTOOL_SMTP_RELAY_KEY, the same on
both machines), is valid for 5 minutes and works once. The sender address is always this machine's own account.
Standard library only. Environment: LABELTOOL_SMTP_USER, LABELTOOL_SMTP_PASSWORD, LABELTOOL_SMTP_RELAY_KEY,
LABELTOOL_PUBLIC_URL; optional LABELTOOL_SMTP_HOST, LABELTOOL_SMTP_PORT.
"""
import hashlib
import hmac
import json
import os
import smtplib
import sys
import threading
import time
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 20_000
MAX_AGE_S = 300
MAX_PER_HOUR = 60
_lock = threading.Lock()
_seen = {}          # signature -> time it was used


def env(name, default=""):
    return os.environ.get(name, default).strip()


def signature(key, stamp, body):
    return hmac.new(key.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def check(stamp, sig, body):
    """None when the message may be sent, otherwise the HTTP status to refuse it with."""
    key, now = env("LABELTOOL_SMTP_RELAY_KEY"), time.time()
    if len(key) < 32 or not (stamp.isascii() and stamp.isdigit()) or abs(now - int(stamp)) > MAX_AGE_S:
        return 403
    if not hmac.compare_digest(signature(key, stamp, body).encode(), sig.encode("utf-8", "replace")):
        return 403
    with _lock:
        for s in [s for s, t in _seen.items() if now - t > 3600]:
            del _seen[s]
        if sig in _seen:
            return 403
        if len(_seen) >= MAX_PER_HOUR:
            return 429
        _seen[sig] = now
    return None


def build(body):
    d = json.loads(body)
    msg = EmailMessage()
    msg["From"] = f"Tomato labelling tool <{env('LABELTOOL_SMTP_USER')}>"
    msg["To"] = d["to"]
    msg["Subject"] = d["subject"]
    if d.get("reply_to"):
        msg["Reply-To"] = d["reply_to"]
    msg.set_content(d["text"])
    if len(msg["To"].addresses) != 1:
        raise ValueError("one receiver only")
    return msg


def deliver(msg):
    with smtplib.SMTP(env("LABELTOOL_SMTP_HOST", "smtp.gmail.com"), int(env("LABELTOOL_SMTP_PORT", "587")),
                      timeout=30) as s:
        s.starttls()
        s.login(env("LABELTOOL_SMTP_USER"), env("LABELTOOL_SMTP_PASSWORD"))
        s.send_message(msg)


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def do_GET(self):
        path = self.path if self.path.startswith("/") and not self.path.startswith("//") else "/"
        self.send_response(302)
        self.send_header("Location", env("LABELTOOL_PUBLIC_URL").rstrip("/") + path)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET

    def answer(self, status, **data):
        b = json.dumps(data).encode()
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(b)

    def gone(self):     # a page left open from before the move: refuse the save, so nothing looks saved when it is not
        self.answer(410, error=f"The tool moved to {env('LABELTOOL_PUBLIC_URL')}. Please open it there.")

    do_PUT = do_DELETE = gone

    def do_POST(self):
        if self.path != "/mail-relay":
            return self.gone()
        size = self.headers.get("Content-Length", "")
        if not (size.isascii() and size.isdigit()) or int(size) > MAX_BODY:
            return self.answer(413, error="too large")
        body = self.rfile.read(int(size))
        refused = check(self.headers.get("X-Relay-Time", ""), self.headers.get("X-Relay-Signature", ""), body)
        if refused:
            return self.answer(refused, error="refused")
        try:
            msg = build(body)
        except Exception as e:
            return self.answer(400, error=f"bad message: {type(e).__name__}")
        try:
            deliver(msg)
        except Exception as e:
            print(f"relay FAILED ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
            return self.answer(502, error=f"mail server: {type(e).__name__}")
        print("relay sent one email", file=sys.stderr, flush=True)
        self.answer(200, ok=True)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8050), Handler).serve_forever()
