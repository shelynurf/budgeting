"""Network (LAN) mode: password login."""

import json

import pytest

from budgeting import auth
from budgeting.app import create_app

PW = "correct horse 42"
LAN_IP = {"REMOTE_ADDR": "192.168.1.20"}


@pytest.fixture
def app(tmp_path):
    auth._failures.clear()
    a = create_app(tmp_path / "budget.db", lan=True)
    a.config["TESTING"] = True
    return a


def client_with_csrf(app, **env):
    c = app.test_client()
    if env:
        c.environ_base.update(env)
    with c.session_transaction() as s:
        s["csrf"] = "t"
    return c


def test_local_mode_has_no_login(tmp_path):
    c = create_app(tmp_path / "budget.db").test_client()
    assert c.get("/").status_code == 200


def test_everything_redirects_until_password_is_set(app):
    c = client_with_csrf(app)
    r = c.get("/transactions")
    assert r.status_code == 302 and r.headers["Location"].endswith("/setup-password")
    assert c.get("/login").headers["Location"].endswith("/setup-password")


def test_password_can_only_be_set_from_this_computer(app, tmp_path):
    remote = client_with_csrf(app, **LAN_IP)
    r = remote.post("/setup-password", data={"password": PW, "confirm": PW, "csrf_token": "t"})
    assert r.status_code == 403 and not (tmp_path / "access.json").exists()
    assert b"Not set up yet" in remote.get("/setup-password").data


def test_setup_login_logout_flow(app, tmp_path):
    local = client_with_csrf(app)
    r = local.post("/setup-password", data={"password": "short", "confirm": "short", "csrf_token": "t"},
                   follow_redirects=True)
    assert b"at least 8 characters" in r.data
    r = local.post("/setup-password", data={"password": PW, "confirm": PW, "csrf_token": "t"}, follow_redirects=True)
    assert b"Password set" in r.data and r.status_code == 200
    stored = json.loads((tmp_path / "access.json").read_text())
    assert PW not in json.dumps(stored) and stored["password_hash"].startswith(("scrypt:", "pbkdf2:"))

    remote = client_with_csrf(app, **LAN_IP)
    assert remote.get("/").headers["Location"].startswith("/login")
    r = remote.post("/login", data={"password": "nope", "csrf_token": "t"}, follow_redirects=True)
    assert b"Wrong password" in r.data
    r = remote.post("/login?next=/periods", data={"password": PW, "csrf_token": "t"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/periods")
    with remote.session_transaction() as s:
        s["csrf"] = "t"
    assert remote.get("/periods").status_code == 200
    assert b"Sign out" in remote.get("/").data
    remote.post("/logout", data={"csrf_token": "t"})
    assert remote.get("/").status_code == 302


def test_open_redirects_are_ignored(app):
    local = client_with_csrf(app)
    local.post("/setup-password", data={"password": PW, "confirm": PW, "csrf_token": "t"})
    remote = client_with_csrf(app, **LAN_IP)
    r = remote.post("/login?next=//evil.example/x", data={"password": PW, "csrf_token": "t"})
    assert r.headers["Location"] == "/"


def test_too_many_wrong_passwords_lock_out(app, monkeypatch):
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    client_with_csrf(app).post("/setup-password", data={"password": PW, "confirm": PW, "csrf_token": "t"})
    remote = client_with_csrf(app, **LAN_IP)
    for _ in range(auth.MAX_FAILURES):
        remote.post("/login", data={"password": "nope", "csrf_token": "t"})
    r = remote.post("/login", data={"password": PW, "csrf_token": "t"}, follow_redirects=True)
    assert b"Too many wrong passwords" in r.data
    with remote.session_transaction() as s:
        assert not s.get("authed")


def test_lockout_window_math():
    auth._failures.clear()
    for t in range(5):
        auth.record_failure("1.2.3.4", now=1000 + t)
    assert auth.locked_out("1.2.3.4", now=1010)
    assert not auth.locked_out("1.2.3.4", now=1004 + auth.LOCKOUT + 1)
    assert not auth.locked_out("5.6.7.8", now=1010)


# ---------------------------------------------------------------- 014: Settings › Profile & account

def _signed_in(app, tmp_path):
    auth.save_hash(auth.access_file(tmp_path / "budget.db"), PW)
    c = client_with_csrf(app, **LAN_IP)
    c.post("/login", data={"password": PW, "csrf_token": "t"})
    with c.session_transaction() as s:
        s["csrf"] = "t"
    return c


def test_change_password_from_settings(app, tmp_path):
    c = _signed_in(app, tmp_path)
    page = c.get("/settings").get_data(as_text=True)
    assert "Change network password" in page and "Sign out" in page
    r = c.post("/settings/password", data={"current": "nope", "password": "newpass123", "confirm": "newpass123",
                                           "csrf_token": "t"}, follow_redirects=True)
    assert b"The current password is wrong." in r.data
    r = c.post("/settings/password", data={"current": PW, "password": "short", "confirm": "short", "csrf_token": "t"},
               follow_redirects=True)
    assert b"Use at least 8 characters." in r.data
    r = c.post("/settings/password", data={"current": PW, "password": "newpass123", "confirm": "other123",
                                           "csrf_token": "t"}, follow_redirects=True)
    assert b"don&#39;t match" in r.data
    r = c.post("/settings/password", data={"current": PW, "password": "newpass123", "confirm": "newpass123",
                                           "csrf_token": "t"}, follow_redirects=True)
    assert b"Password changed." in r.data
    stored = auth.load_hash(auth.access_file(tmp_path / "budget.db"))
    assert auth.check_password(stored, "newpass123") and not auth.check_password(stored, PW)


def test_sign_out_all_devices(app, tmp_path):
    phone = _signed_in(app, tmp_path)
    pc = _signed_in(app, tmp_path)
    assert phone.get("/").status_code == 200
    r = pc.post("/settings/sign-out-all", data={"csrf_token": "t"}, follow_redirects=True)
    assert b"All other devices are signed out." in r.data
    assert pc.get("/").status_code == 200  # the device that pressed it stays signed in
    r = phone.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert _signed_in(app, tmp_path).get("/").status_code == 200  # signing in again works
