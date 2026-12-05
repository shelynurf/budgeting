"""Sign-in for network (LAN) mode: the app password, and (feature 017) Google.

In LAN mode every page needs the app password. The password is created on first use, and only
from this computer itself (127.0.0.1), so another device on the network can't claim it first.
It is stored hashed (werkzeug scrypt) in data/access.json.

Feature 017 adds Google sign-in next to it: the owner is one Google email set on this computer,
plus members the owner invites. Every request re-checks who is signed in.
"""

import json
import secrets
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import abort, current_app, flash, g, redirect, render_template, request, session, url_for
from flask.sessions import SecureCookieSessionInterface
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, google_auth as G

MAX_FAILURES, WINDOW, LOCKOUT = 5, 10 * 60, 5 * 60   # 5 wrong tries in 10 min -> 5 min pause
OPEN_ENDPOINTS = {"login", "setup_password", "static", "google_start", "google_callback"}
SESSION_DAYS = 30
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
_failures = {}  # ip -> [timestamps]
LOGIN_ERRORS = {
    "cancelled": "Sign-in was cancelled.",
    "expired": "That sign-in link expired. Try again.",
    "google": "Couldn't reach Google. Try again, or use the app password.",
}


def access_file(db_file):
    return Path(db_file).with_name("access.json")


def load_hash(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("password_hash")
    except (FileNotFoundError, ValueError):
        return None


def save_hash(path, password):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"password_hash": generate_password_hash(password)}), encoding="utf-8")


def check_password(stored, password):
    return bool(stored) and check_password_hash(stored, password or "")


def session_epoch():
    """Bumped by Settings › "Sign out all devices"; sessions from an older epoch must sign in again."""
    from flask import g
    row = g.conn.execute("SELECT value FROM settings WHERE key = 'session_epoch'").fetchone()
    return row[0] if row else "0"


def is_local(addr):
    return addr in ("127.0.0.1", "::1", "localhost")


# ---------------------------------------------------------------- feature 017 helpers

def data_dir(app=None):
    app = app or current_app
    return Path(app.config["DB_FILE"] or "data/budget.db").parent


def google_cfg():
    return G.load(data_dir())


def _host():
    return (request.host or "").lower()


def _hostname():
    h = _host()
    return h if h.startswith("[") and h.endswith("]") else h.rsplit(":", 1)[0]


def on_public_host(cfg=None):
    cfg = cfg if cfg is not None else google_cfg()
    ph = G.public_host(cfg)
    return bool(ph) and _host() == ph


def request_is_local(cfg=None):
    """True only for a browser on this computer itself, not a visitor forwarded by a tunnel."""
    return (is_local(request.remote_addr) and not request.headers.get("X-Forwarded-For")
            and not on_public_host(cfg))


def google_host_ok(cfg):
    return G.is_ready(cfg) and (_hostname() in LOCAL_HOSTS or on_public_host(cfg))


def redirect_uri_for(cfg):
    if on_public_host(cfg):
        return cfg["public_url"] + "/auth/google/callback"
    return request.host_url.rstrip("/") + "/auth/google/callback"


def current_role():
    """owner | member | None. Local mode (no sign-in) is always the owner."""
    if not current_app.config.get("LOGIN_REQUIRED"):
        return "owner"
    if not session.get("authed"):
        return None
    return session.get("role") or "owner"     # sessions from before 017 were password sign-ins


def owner_only(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if current_role() != "owner":
            abort(403, "Only the owner can do this.")
        return view(*a, **kw)
    return wrapped


def safe_next(nxt):
    nxt = nxt or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else None


def _start_session(role, via, email="", name=""):
    session.clear()
    session.permanent = True
    session.update(authed=True, epoch=session_epoch(), role=role, via=via, email=email, name=name)


def still_allowed():
    """Re-check a Google session against the current settings and members list."""
    if session.get("via") != "google":
        return True
    email = session.get("email") or ""
    if session.get("role") == "owner":
        cfg = google_cfg()
        return G.is_ready(cfg) and email == cfg["owner_email"]
    return db.is_member(g.conn, email)


def load_session_key(path):
    path = Path(path)
    try:
        key = path.read_text(encoding="utf-8").strip()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_hex(32)
    path.write_text(key, encoding="utf-8")
    return key


class _SessionInterface(SecureCookieSessionInterface):
    """Mark the cookie Secure whenever the page itself came over HTTPS (e.g. a public address later)."""

    def get_cookie_secure(self, app):
        try:
            return request.is_secure or super().get_cookie_secure(app)
        except RuntimeError:
            return super().get_cookie_secure(app)


def locked_out(ip, now=None):
    now = now or time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < WINDOW]
    _failures[ip] = recent
    return len(recent) >= MAX_FAILURES and now - recent[-1] < LOCKOUT


def record_failure(ip, now=None):
    _failures.setdefault(ip, []).append(now or time.time())


def install(app):
    """Require the password on every request (call only in LAN mode)."""
    path = access_file(app.config["DB_FILE"] or "data/budget.db")
    app.config["LOGIN_REQUIRED"] = True
    app.config["SECRET_KEY"] = load_session_key(data_dir(app) / "session.key")
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=SESSION_DAYS)
    app.session_interface = _SessionInterface()

    @app.before_request
    def _require_login():
        if request.endpoint in OPEN_ENDPOINTS:
            return None
        if session.get("authed"):
            if session.get("epoch", "0") == session_epoch():
                if still_allowed():
                    return None
                session.clear()
                return redirect(url_for("login", denied=1))
            session.clear()
        if not load_hash(path) and not google_host_ok(google_cfg()):
            return redirect(url_for("setup_password"))
        return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))

    @app.route("/setup-password", methods=["GET", "POST"])
    def setup_password():
        if load_hash(path):
            return redirect(url_for("login"))
        if not request_is_local():
            return render_template("auth.html", mode="not_local"), 403
        if request.method == "POST":
            pw, again = request.form.get("password") or "", request.form.get("confirm") or ""
            if len(pw) < 8:
                flash("Use at least 8 characters.", "error")
            elif pw != again:
                flash("The two passwords don't match.", "error")
            else:
                save_hash(path, pw)
                _start_session("owner", "password")
                flash("Password set. Other devices on your network can now sign in with it.", "success")
                return redirect(url_for("dashboard"))
        return render_template("auth.html", mode="setup")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        stored = load_hash(path)
        cfg = google_cfg()
        public = on_public_host(cfg)
        google = google_host_ok(cfg)
        if not stored and not google:
            if public:
                return render_template("auth.html", mode="not_ready"), 503
            return redirect(url_for("setup_password"))
        allow_password = bool(stored) and not public
        if request.method == "POST":
            ip = request.remote_addr or "?"
            if not allow_password:
                abort(403)
            if locked_out(ip):
                flash("Too many wrong passwords. Wait a few minutes and try again.", "error")
            elif check_password_hash(stored, request.form.get("password") or ""):
                _failures.pop(ip, None)
                _start_session("owner", "password")
                return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
            else:
                record_failure(ip)
                time.sleep(0.5)
                flash("Wrong password.", "error")
        message = None
        if request.args.get("denied"):
            message = "This Google account doesn't have access to this budget. Ask the owner to invite you."
        elif request.args.get("error") in LOGIN_ERRORS:
            message = LOGIN_ERRORS[request.args["error"]]
        return render_template("auth.html", mode="login", google=google, allow_password=allow_password,
                               google_configured=G.is_ready(cfg), message=message,
                               next=safe_next(request.args.get("next")) or "")

    @app.get("/auth/google")
    def google_start():
        cfg = google_cfg()
        if not google_host_ok(cfg):
            abort(404)
        verifier, challenge = G.new_pkce()
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        session.update(g_state=state, g_nonce=nonce, g_verifier=verifier,
                       g_next=safe_next(request.args.get("next")) or "")
        return redirect(G.auth_url(cfg, redirect_uri_for(cfg), state, nonce, challenge))

    @app.get("/auth/google/callback")
    def google_callback():
        cfg = google_cfg()
        if not google_host_ok(cfg):
            abort(404)
        state, nonce = session.pop("g_state", None), session.pop("g_nonce", None)
        verifier, nxt = session.pop("g_verifier", None), session.pop("g_next", "")
        if request.args.get("error"):
            return redirect(url_for("login", error="cancelled" if request.args["error"] == "access_denied" else "google"))
        if not state or not secrets.compare_digest(state, request.args.get("state") or "") or not request.args.get("code"):
            return redirect(url_for("login", error="expired"))
        try:
            token = G.exchange_code(cfg, request.args["code"], redirect_uri_for(cfg), verifier)
        except G.GoogleError:
            return redirect(url_for("login", error="google"))
        try:
            who = G.check_claims(token, cfg["client_id"], nonce)
        except G.ClaimError as e:
            current_app.logger.warning("Google sign-in refused (%s)", e)
            return redirect(url_for("login", denied=1))
        if who["email"] == cfg["owner_email"]:
            _start_session("owner", "google", who["email"], who["name"])
        elif db.is_member(g.conn, who["email"]):
            db.touch_member(g.conn, who["email"], who["name"])
            _start_session("member", "google", who["email"], who["name"])
        else:
            current_app.logger.warning("Google sign-in refused for %s at %s", who["email"],
                                       time.strftime("%Y-%m-%d %H:%M:%S"))
            return redirect(url_for("login", denied=1))
        return redirect(safe_next(nxt) or url_for("dashboard"))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    return path
