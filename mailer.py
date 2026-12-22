"""Email from the tool: the admin hears about each access request (with approve / reject links), and the person
hears when they are approved or not.

Switched on only when these are set (for example in a private env file on the server, never in git):
  LABELTOOL_SMTP_USER       the account that sends, e.g. a Gmail address
  LABELTOOL_SMTP_PASSWORD   its password; for Gmail an "app password" (Google account > Security > App passwords)
  LABELTOOL_ADMIN_EMAIL     where access requests go
  LABELTOOL_PUBLIC_URL      the address people open, e.g. https://example.org (used in the links)
Optional: LABELTOOL_SMTP_HOST (default smtp.gmail.com), LABELTOOL_SMTP_PORT (default 587, STARTTLS).
If the host blocks the mail ports (DigitalOcean does), send over HTTPS through deploy/mail_relay.py on another machine:
  LABELTOOL_SMTP_RELAY_URL  e.g. https://other.example.org/mail-relay
  LABELTOOL_SMTP_RELAY_KEY  the shared key; the SMTP user and password are then only needed on the other machine
With LABELTOOL_SMTP_HOST=test nothing is sent; messages go to `outbox` (for the tests).
"""
import hashlib
import hmac
import json
import os
import smtplib
import sys
import threading
import time
import urllib.request
from email.message import EmailMessage

outbox = []


def env(name, default=""):
    return os.environ.get(name, default).strip()


def configured():
    if env("LABELTOOL_SMTP_HOST") == "test":
        return True
    account = (("LABELTOOL_SMTP_RELAY_KEY",) if env("LABELTOOL_SMTP_RELAY_URL")
               else ("LABELTOOL_SMTP_USER", "LABELTOOL_SMTP_PASSWORD"))
    return all(env(k) for k in account + ("LABELTOOL_ADMIN_EMAIL", "LABELTOOL_PUBLIC_URL"))


def admin_email():
    return env("LABELTOOL_ADMIN_EMAIL")


def public_url():
    return env("LABELTOOL_PUBLIC_URL").rstrip("/")


def _relay(msg):
    body = json.dumps({"to": msg["To"], "subject": msg["Subject"], "reply_to": msg["Reply-To"],
                       "text": msg.get_content()}).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(env("LABELTOOL_SMTP_RELAY_KEY").encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(env("LABELTOOL_SMTP_RELAY_URL"), data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Relay-Time": stamp, "X-Relay-Signature": sig})
    with urllib.request.urlopen(req, timeout=60) as r:
        if r.status != 200 or not json.load(r).get("ok"):      # e.g. a redirect to a web page: nothing was sent
            raise RuntimeError("the relay did not confirm the email")


def _deliver(msg):
    host, port = env("LABELTOOL_SMTP_HOST", "smtp.gmail.com"), int(env("LABELTOOL_SMTP_PORT", "587"))
    try:
        if env("LABELTOOL_SMTP_RELAY_URL"):
            _relay(msg)
            print(f"mail sent: {msg['Subject']!r}", file=sys.stderr, flush=True)
            return
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(env("LABELTOOL_SMTP_USER"), env("LABELTOOL_SMTP_PASSWORD"))
            s.send_message(msg)
        print(f"mail sent: {msg['Subject']!r}", file=sys.stderr, flush=True)
    except Exception as e:      # never break a request because the mail failed; the admin page still works
        print(f"mail FAILED ({type(e).__name__}: {e}): {msg['Subject']!r}", file=sys.stderr, flush=True)


def send(to, subject, text, reply_to=None):
    """Send in the background (the request does not wait for the mail server). Does nothing if not configured."""
    if not configured() or not to:
        return False
    msg = EmailMessage()
    msg["From"] = f"Tomato labelling tool <{env('LABELTOOL_SMTP_USER') or 'test@localhost'}>"
    msg["To"] = to
    msg["Subject"] = subject
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(text)
    if env("LABELTOOL_SMTP_HOST") == "test":
        outbox.append(msg)
        return True
    threading.Thread(target=_deliver, args=(msg,), daemon=True).start()
    return True
