"""Forgotten password: the person types their email, gets a link, and chooses a new password.

The link is signed, not stored. It is tied to the account's current password and email, so it stops working as soon as
the password changes (it works once), and after LINK_MINUTES. The answer to a request never says whether the email
has an account. The secret part comes after "#" in the link, so it does not reach server logs.
"""
import hashlib
import hmac
import time

from flask import jsonify, request, send_from_directory

import mailer

LINK_MINUTES = 60
GONE = "this link does not work any more; ask for a new one"


def register(app, db, limiter, static, json_body, link_secret, password_problem, set_password):
    def sign(u, exp):
        msg = f"reset|{u['id']}|{exp}|{u['email']}|{u['pw_hash'] or ''}|{u['pw_salt'] or ''}"
        return hmac.new(link_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()

    def target(token):
        """The account a link belongs to, or None if the link is wrong, used or too old."""
        parts = str(token).split("-")
        if len(parts) != 3 or not all(p.isascii() and p.isdigit() and len(p) < 16 for p in parts[:2]):
            return None
        u = db().execute("SELECT * FROM users WHERE id = ? AND status = 'active'", (int(parts[0]),)).fetchone()
        if u is None or not hmac.compare_digest(sign(u, int(parts[1])).encode(), parts[2].encode()):
            return None
        return u if int(parts[1]) >= time.time() else None

    def event(uid, kind):
        db().execute("INSERT INTO events (user_id, kind, at) VALUES (?, ?, ?)", (uid, kind, time.time()))

    @app.get("/reset")
    def reset_page():
        return send_from_directory(static, "reset.html")

    @app.post("/api/reset/request")
    def reset_request():
        b = json_body()
        email = str(b.get("email", "")).strip().lower()
        if "@" not in email or len(email) > 120:
            return jsonify(error="please type your email address"), 400
        if not mailer.configured():
            return jsonify(error="this tool cannot send emails; ask the project team for a new secret key"), 503
        # counted for every address, known or not, so the limit gives nothing away either
        if limiter.blocked("reset", request.remote_addr, limit=20, window=3600) or \
                limiter.blocked("reset-to", email, limit=3, window=3600):
            return jsonify(error="too many requests; look for the email we sent, or try again in an hour"), 429
        limiter.hit("reset", request.remote_addr)
        limiter.hit("reset-to", email)
        u = db().execute("SELECT * FROM users WHERE email = ? AND status = 'active' ORDER BY id DESC LIMIT 1",
                         (email,)).fetchone()
        if u is not None:
            exp = int(time.time()) + LINK_MINUTES * 60
            link = f"{mailer.public_url()}/reset#{u['id']}-{exp}-{sign(u, exp)}"
            event(u["id"], "reset_asked")
            db().commit()
            mailer.send(
                u["email"], "Yeni şifre / New password",
                f"Merhaba {u['name']},\n\nDomates etiketleme aracında yeni bir şifre seçmek için bu bağlantıyı açın:\n\n"
                f"{link}\n\nBağlantı bir kez ve bir saat boyunca çalışır. Bunu siz istemediyseniz bu e-postayı "
                f"dikkate almayın; şifreniz değişmez.\n\n---\n\n"
                f"Hello {u['name']},\n\nOpen the link above to choose a new password for the tomato labelling tool. "
                f"It works once, for one hour. If you did not ask for this, ignore this email; your password stays "
                f"the same.\n", reply_to=mailer.admin_email())
        return jsonify(ok=True)

    def from_link(b):
        """(account, None) or (None, error answer)."""
        if limiter.blocked("reset-link", request.remote_addr, limit=30):
            return None, (jsonify(error="too many wrong attempts; wait 15 minutes"), 429)
        u = target(b.get("token", ""))
        if u is None:
            limiter.hit("reset-link", request.remote_addr)
            return None, (jsonify(error=GONE), 404)
        return u, None

    @app.post("/api/reset/check")
    def reset_check():
        u, bad = from_link(json_body())
        return bad or jsonify(email=u["email"])

    @app.post("/api/reset/set")
    def reset_set():
        b = json_body()
        u, bad = from_link(b)
        if bad:
            return bad
        problem = password_problem(b.get("password"), dict(u))
        if problem:
            return jsonify(error=problem), 400
        set_password(db(), u["id"], b["password"])
        db().execute("DELETE FROM sessions WHERE user_id = ?", (u["id"],))      # signed out everywhere
        event(u["id"], "password_reset")
        db().commit()
        mailer.send(
            u["email"], "Şifreniz değişti / Your password was changed",
            f"Merhaba {u['name']},\n\nDomates etiketleme aracındaki şifreniz değiştirildi. Bunu siz yapmadıysanız "
            f"hemen bu e-postayı yanıtlayın.\n\n---\n\n"
            f"Hello {u['name']},\n\nYour password for the tomato labelling tool was changed. If this was not you, "
            f"reply to this email right away.\n", reply_to=mailer.admin_email())
        return jsonify(ok=True)
