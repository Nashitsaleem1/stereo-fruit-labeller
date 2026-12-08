"""Email from the tool: the admin hears about each access request (with approve / reject links), and the person
hears when they are approved or not.

Switched on only when these are set (for example in a private env file on the server, never in git):
  LABELTOOL_SMTP_USER       the account that sends, e.g. a Gmail address
  LABELTOOL_SMTP_PASSWORD   its password; for Gmail an "app password" (Google account > Security > App passwords)
  LABELTOOL_ADMIN_EMAIL     where access requests go
  LABELTOOL_PUBLIC_URL      the address people open, e.g. https://example.org (used in the links)
Optional: LABELTOOL_SMTP_HOST (default smtp.gmail.com), LABELTOOL_SMTP_PORT (default 587, STARTTLS).
With LABELTOOL_SMTP_HOST=test nothing is sent; messages go to `outbox` (for the tests).
"""
import os
import smtplib
import sys
import threading
from email.message import EmailMessage

outbox = []


def env(name, default=""):
    return os.environ.get(name, default).strip()


def configured():
    if env("LABELTOOL_SMTP_HOST") == "test":
        return True
    return all(env(k) for k in ("LABELTOOL_SMTP_USER", "LABELTOOL_SMTP_PASSWORD", "LABELTOOL_ADMIN_EMAIL",
                                "LABELTOOL_PUBLIC_URL"))


def admin_email():
    return env("LABELTOOL_ADMIN_EMAIL")


def public_url():
    return env("LABELTOOL_PUBLIC_URL").rstrip("/")


def _deliver(msg):
    host, port = env("LABELTOOL_SMTP_HOST", "smtp.gmail.com"), int(env("LABELTOOL_SMTP_PORT", "587"))
    try:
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
