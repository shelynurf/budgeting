"""Feature 017: Google sign-in (owner + invited members). Google itself is never called."""

import base64
import json
import time

import pytest

from budgeting import auth, db, google_auth as G
from budgeting.app import create_app

OWNER, FAMILY, STRANGER = "owner@gmail.com", "family@gmail.com", "stranger@gmail.com"
LAN_IP = {"REMOTE_ADDR": "192.168.1.20"}
PW = "correct horse 42"


# ---------------------------------------------------------------- helpers

def make_token(email=OWNER, aud="cid", nonce="n1", iss="https://accounts.google.com", verified=True,
               exp=None, name="Owner Person"):
    claims = {"iss": iss, "aud": aud, "nonce": nonce, "email": email, "email_verified": verified,
              "exp": exp if exp is not None else time.time() + 600, "name": name}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJSUzI1NiJ9.{body}.sig"


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    for k in G.ENV.values():
        monkeypatch.delenv(k, raising=False)
    auth._failures.clear()


@pytest.fixture
def app(tmp_path):
    G.save(tmp_path, OWNER, "cid", "secret-1234", "")
    a = create_app(tmp_path / "budget.db", lan=True)
    a.config["TESTING"] = True
    return a


@pytest.fixture
def fake_google(monkeypatch):
    """Make the token call return a token for whoever `fake_google.email` is."""
    state = {"email": OWNER, "verified": True, "fail": False, "name": "Owner Person"}

    def exchange(cfg, code, redirect_uri, verifier):
        if state["fail"]:
            raise G.GoogleError("timeout")
        state["redirect_uri"] = redirect_uri
        return make_token(state["email"], aud=cfg["client_id"], nonce=state["nonce"], verified=state["verified"],
                          name=state["name"])

    monkeypatch.setattr(G, "exchange_code", exchange)
    return state


def client(app, **env):
    c = app.test_client()
    if env:
        c.environ_base.update(env)
    with c.session_transaction() as s:
        s["csrf"] = "t"
    return c


def google_sign_in(c, fake, email=OWNER, next_=None, **kw):
    fake["email"] = email
    r = c.get("/auth/google" + (f"?next={next_}" if next_ else ""), **kw)
    assert r.status_code == 302 and r.headers["Location"].startswith(G.AUTH_ENDPOINT)
    with c.session_transaction(**({"base_url": kw["base_url"]} if "base_url" in kw else {})) as s:
        state, fake["nonce"] = s["g_state"], s["g_nonce"]
    return c.get(f"/auth/google/callback?state={state}&code=abc", **kw)


def post(c, url, data=None, **kw):
    with c.session_transaction(**({"base_url": kw["base_url"]} if "base_url" in kw else {})) as s:
        s["csrf"] = "t"      # signing in starts a fresh session; the page would hand out a new token
    return c.post(url, data=dict(data or {}, csrf_token="t"), **kw)


# ---------------------------------------------------------------- unit: settings, email, PKCE, claims

def test_config_load_missing_masked_and_env(tmp_path, monkeypatch):
    cfg = G.load(tmp_path)
    assert not G.is_ready(cfg) and G.missing(cfg) == ["owner's Google email", "client ID", "client secret"]
    G.save(tmp_path, "  Me@Gmail.COM ", "cid", "abcdefgh", "https://pc.example.ts.net/")
    cfg = G.load(tmp_path)
    assert cfg["owner_email"] == "me@gmail.com" and cfg["public_url"] == "https://pc.example.ts.net"
    assert G.is_ready(cfg) and G.masked("abcdefgh") == "••••efgh" and G.masked("") == ""
    assert G.public_host(cfg) == "pc.example.ts.net"
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "from-env")
    assert G.load(tmp_path)["client_id"] == "from-env"


def test_email_checks():
    assert G.valid_email("a.b+tag@gmail.com") and G.normalize_email(" A@B.co ") == "a@b.co"
    for bad in ("", "nope", "a@b", "a b@c.d", "@b.co", "a@@b.co"):
        assert not G.valid_email(bad), bad


def test_pkce_matches_rfc7636_example():
    assert G.challenge_for("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    v, c = G.new_pkce()
    assert 43 <= len(v) <= 128 and G.challenge_for(v) == c


def test_auth_url_asks_only_for_identity():
    url = G.auth_url({"client_id": "cid"}, "http://localhost:8000/auth/google/callback", "st", "no", "ch")
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    for part in ("scope=openid+email+profile", "code_challenge_method=S256", "state=st", "nonce=no",
                 "prompt=select_account", "redirect_uri=http%3A%2F%2Flocalhost%3A8000%2Fauth%2Fgoogle%2Fcallback"):
        assert part in url


def test_check_claims():
    now = time.time()
    assert G.check_claims(make_token(email="Owner@Gmail.com"), "cid", "n1", now) == {"email": OWNER, "name": "Owner Person"}
    assert G.check_claims(make_token(iss="accounts.google.com", aud=["x", "cid"]), "cid", "n1", now)["email"] == OWNER
    bad = {
        "issuer": make_token(iss="https://evil.example"),
        "audience": make_token(aud="other"),
        "expired": make_token(exp=now - 1),
        "nonce": make_token(nonce="other"),
        "unverified": make_token(verified=False),
        "email": make_token(email="not-an-email"),
    }
    for reason, tok in bad.items():
        with pytest.raises(G.ClaimError, match=reason):
            G.check_claims(tok, "cid", "n1", now)
    for junk in ("", "abc", "a.!!!.c", "a." + base64.urlsafe_b64encode(b"[1]").decode() + ".c"):
        with pytest.raises(G.ClaimError):
            G.check_claims(junk, "cid", "n1", now)
    with pytest.raises(G.ClaimError):
        G.check_claims(make_token(), "cid", None, now)


# ---------------------------------------------------------------- US1: owner signs in

def test_button_only_where_google_accepts_the_address(app, tmp_path):
    page = client(app).get("/login").get_data(as_text=True)
    assert "Sign in with Google" in page and 'name="password"' not in page    # no password set yet
    page = client(app).get("/login", base_url="http://127.0.0.1:8000").get_data(as_text=True)
    assert "Sign in with Google" in page
    # Phone on home Wi-Fi by IP: password only (none set yet -> setup page says "not set up").
    auth.save_hash(auth.access_file(tmp_path / "budget.db"), PW)
    page = client(app, **LAN_IP).get("/login", base_url="http://192.168.1.10:8000").get_data(as_text=True)
    assert "Sign in with Google" not in page and 'name="password"' in page and "public HTTPS address" in page
    assert client(app, **LAN_IP).get("/auth/google", base_url="http://192.168.1.10:8000").status_code == 404


def test_not_configured_means_no_change(tmp_path):
    a = create_app(tmp_path / "budget.db", lan=True)
    a.config["TESTING"] = True
    c = client(a)
    assert c.get("/").headers["Location"].endswith("/setup-password")
    assert c.get("/auth/google").status_code == 404


def test_owner_signs_in_and_lands_on_next(app, fake_google):
    c = client(app)
    r = c.get("/budgets")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    r = google_sign_in(c, fake_google, next_="/budgets")
    assert r.status_code == 302 and r.headers["Location"].endswith("/budgets")
    assert fake_google["redirect_uri"] == "http://localhost/auth/google/callback"
    page = c.get("/").get_data(as_text=True)
    assert "Owner Person" in page and c.get("/settings/sign-in").status_code == 200
    with c.session_transaction() as s:
        assert s["role"] == "owner" and s["via"] == "google" and s.permanent and "g_state" not in s


def test_callback_failures(app, fake_google):
    c = client(app)
    assert "error=cancelled" in c.get("/auth/google/callback?error=access_denied").headers["Location"]
    assert "error=expired" in c.get("/auth/google/callback?state=x&code=y").headers["Location"]
    c.get("/auth/google")
    assert "error=expired" in c.get("/auth/google/callback?state=wrong&code=y").headers["Location"]
    fake_google["fail"] = True
    r = google_sign_in(c, fake_google)
    assert "error=google" in r.headers["Location"]
    assert "Couldn&#39;t reach Google" in c.get(r.headers["Location"]).get_data(as_text=True)
    fake_google["fail"] = False
    fake_google["verified"] = False
    assert "denied=1" in google_sign_in(c, fake_google).headers["Location"]
    assert c.get("/").status_code == 302


def test_stranger_is_refused_and_nothing_stored(app, fake_google, caplog):
    c = client(app)
    r = google_sign_in(c, fake_google, email=STRANGER)
    assert "denied=1" in r.headers["Location"]
    assert "doesn&#39;t have access" in c.get(r.headers["Location"]).get_data(as_text=True)
    assert c.get("/").status_code == 302
    with db.connect(app.config["DB_FILE"]) as conn:
        assert db.members(conn) == []
    assert STRANGER in caplog.text


def test_open_redirect_is_ignored(app, fake_google):
    c = client(app)
    r = google_sign_in(c, fake_google, next_="//evil.example/x")
    assert r.headers["Location"] in ("/", "http://localhost/")


def test_owner_email_change_ends_old_owner_session(app, fake_google, tmp_path):
    c = client(app)
    google_sign_in(c, fake_google)
    assert c.get("/").status_code == 200
    G.save(tmp_path, "new-owner@gmail.com", "cid", "secret-1234", "")
    r = c.get("/")
    assert r.status_code == 302 and "denied=1" in r.headers["Location"]


def test_session_survives_restart_and_sign_out_all_ends_it(app, fake_google, tmp_path):
    c = client(app)
    google_sign_in(c, fake_google)
    assert (tmp_path / "session.key").exists()
    cookie = c.get_cookie("session")
    again = create_app(tmp_path / "budget.db", lan=True)
    c2 = again.test_client()
    c2.set_cookie("session", cookie.value)
    assert c2.get("/").status_code == 200
    post(c, "/settings/sign-out-all")
    assert c2.get("/").status_code == 302


def test_password_still_works_and_is_owner(app, tmp_path):
    auth.save_hash(auth.access_file(tmp_path / "budget.db"), PW)
    c = client(app, **LAN_IP)
    r = post(c, "/login", {"password": PW}, base_url="http://192.168.1.10:8000")
    assert r.status_code == 302 and c.get("/settings/sign-in", base_url="http://192.168.1.10:8000").status_code == 200


def test_public_address_offers_google_only(app, fake_google, tmp_path):
    G.save(tmp_path, OWNER, "cid", "secret-1234", "https://pc.example.ts.net")
    auth.save_hash(auth.access_file(tmp_path / "budget.db"), PW)
    c = client(app)
    kw = {"base_url": "https://pc.example.ts.net"}
    page = c.get("/login", **kw).get_data(as_text=True)
    assert "Sign in with Google" in page and 'name="password"' not in page
    assert post(c, "/login", {"password": PW}, **kw).status_code == 403
    r = google_sign_in(c, fake_google, **kw)
    assert fake_google["redirect_uri"] == "https://pc.example.ts.net/auth/google/callback"
    assert "Secure" in r.headers["Set-Cookie"]
    # A tunnel visitor looks local (127.0.0.1) but is not: Google settings can't be changed from there.
    r = post(c, "/settings/sign-in/google", {"owner_email": OWNER, "client_id": "cid"}, **kw)
    assert r.status_code == 403


# ---------------------------------------------------------------- US2: members

def _owner(app, fake):
    c = client(app)
    google_sign_in(c, fake)
    return c


def test_add_member_validation(app, fake_google):
    c = _owner(app, fake_google)
    for email, msg in (("", "Enter an email address."), ("nope", "doesn&#39;t look like an email"),
                       (OWNER.upper(), "That is you"), ):
        assert msg in post(c, "/settings/members", {"email": email}, follow_redirects=True).get_data(as_text=True)
    assert "They can sign in with Google now." in post(c, "/settings/members", {"email": FAMILY}, follow_redirects=True).get_data(as_text=True)
    assert "Already a member." in post(c, "/settings/members", {"email": FAMILY.upper()}, follow_redirects=True).get_data(as_text=True)
    page = c.get("/settings/sign-in").get_data(as_text=True)
    assert FAMILY in page and "not signed in yet" in page


def test_member_can_budget_but_not_manage(app, fake_google):
    owner = _owner(app, fake_google)
    post(owner, "/settings/members", {"email": FAMILY})
    m = client(app)
    fake_google["name"] = "Family Person"
    r = google_sign_in(m, fake_google, email=FAMILY)
    assert r.status_code == 302 and "denied" not in r.headers["Location"]
    for url in ("/", "/transactions", "/budgets", "/periods", "/categories", "/rules", "/import", "/owed",
                "/playground", "/settings", "/settings/appearance"):
        assert m.get(url).status_code == 200, url
    with db.connect(app.config["DB_FILE"]) as conn:
        food = conn.execute("SELECT id FROM categories WHERE type='expense' LIMIT 1").fetchone()[0]
    r = post(m, "/transactions", {"type": "expense", "date": "2026-12-04", "amount": "25.000", "category_id": food, "note": "Bakso"})
    assert r.status_code == 302
    for url in ("/settings/sign-in",):
        assert m.get(url).status_code == 403
    for url, data in (("/settings/members", {"email": "x@y.co"}), ("/settings/members/remove", {"email": FAMILY}),
                      ("/settings/password", {}), ("/settings/sign-out-all", {}),
                      ("/settings/sign-in/google", {"owner_email": FAMILY})):
        assert post(m, url, data).status_code == 403, url
    page = m.get("/settings").get_data(as_text=True)
    assert "Family Person" in page and "Sign out all" not in page and "Change network password" not in page
    assert 'href="/settings/sign-in"' not in page
    with db.connect(app.config["DB_FILE"]) as conn:
        [row] = db.members(conn)
    assert row["name"] == "Family Person" and row["last_login_at"]


def test_removed_member_is_out_on_next_request(app, fake_google):
    owner = _owner(app, fake_google)
    post(owner, "/settings/members", {"email": FAMILY})
    m = client(app)
    google_sign_in(m, fake_google, email=FAMILY)
    assert m.get("/").status_code == 200
    r = post(owner, "/settings/members/remove", {"email": FAMILY}, follow_redirects=True)
    assert "lose access on their next page load" in r.get_data(as_text=True)
    r = m.get("/transactions")
    assert r.status_code == 302 and "denied=1" in r.headers["Location"]


# ---------------------------------------------------------------- US3: settings page

def test_save_google_settings_from_this_computer(tmp_path):
    a = create_app(tmp_path / "budget.db", lan=True)
    a.config["TESTING"] = True
    auth.save_hash(auth.access_file(tmp_path / "budget.db"), PW)
    c = client(a)
    post(c, "/login", {"password": PW})
    page = c.get("/settings/sign-in").get_data(as_text=True)
    assert "Google sign-in is off" in page and "Missing: owner&#39;s Google email, client ID, client secret" in page
    assert "http://localhost:8000/auth/google/callback" in page
    r = post(c, "/settings/sign-in/google", {"owner_email": "", "client_id": "cid"})
    assert r.status_code == 400 and "Enter the owner" in r.get_data(as_text=True)
    r = post(c, "/settings/sign-in/google", {"owner_email": OWNER, "client_id": "cid", "client_secret": "s3cret-abcd",
                                            "public_url": "http://pc.local"})
    assert "must start with https://" in r.get_data(as_text=True)
    r = post(c, "/settings/sign-in/google", {"owner_email": OWNER, "client_id": "cid", "client_secret": "s3cret-abcd"},
             follow_redirects=True)
    page = r.get_data(as_text=True)
    assert "Google settings saved." in page and "Google sign-in is on" in page
    assert "s3cret-abcd" not in page and "••••abcd" in page
    # Blank secret keeps the stored one.
    post(c, "/settings/sign-in/google", {"owner_email": OWNER, "client_id": "cid2", "client_secret": ""})
    cfg = G.load(tmp_path)
    assert cfg["client_secret"] == "s3cret-abcd" and cfg["client_id"] == "cid2"
    # From another device on the network: read-only.
    remote = client(a, **LAN_IP)
    post(remote, "/login", {"password": PW}, base_url="http://192.168.1.10:8000")
    page = remote.get("/settings/sign-in", base_url="http://192.168.1.10:8000").get_data(as_text=True)
    assert "can only be changed on the computer that runs the app" in page and "s3cret" not in page
    r = post(remote, "/settings/sign-in/google", {"owner_email": STRANGER, "client_id": "x"},
             base_url="http://192.168.1.10:8000")
    assert r.status_code == 403 and G.load(tmp_path)["owner_email"] == OWNER


def test_local_mode_still_needs_no_sign_in_and_can_configure(tmp_path):
    a = create_app(tmp_path / "budget.db")
    a.config["TESTING"] = True
    c = client(a)
    assert c.get("/").status_code == 200 and c.get("/settings/sign-in").status_code == 200
    assert not (tmp_path / "session.key").exists()


def test_each_account_has_its_own_profile_name(app, fake_google):
    owner = _owner(app, fake_google)
    post(owner, "/settings/profile", {"display_name": "Andi"})
    post(owner, "/settings/members", {"email": FAMILY})
    m = client(app)
    fake_google["name"] = "Rina Google"
    google_sign_in(m, fake_google, email=FAMILY)
    # Before choosing a name, the member sees their Google name, not the owner's.
    page = m.get("/").get_data(as_text=True)
    assert 'title="Rina Google"' in page and "Andi" not in page
    r = post(m, "/settings/profile", {"display_name": "  Rina   "}, follow_redirects=True)
    assert "Profile saved." in r.get_data(as_text=True)
    assert 'value="Rina"' in m.get("/settings").get_data(as_text=True)
    # The owner's name is unchanged, and the owner sees the member's chosen name in Members.
    page = owner.get("/settings").get_data(as_text=True)
    assert 'value="Andi"' in page and 'title="Andi"' in page
    assert ">Rina</div>" in owner.get("/settings/sign-in").get_data(as_text=True)
    assert 'title="Rina"' not in owner.get("/").get_data(as_text=True)
