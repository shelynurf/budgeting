"""Google sign-in (feature 017): settings file, PKCE, the token call and the ID-token checks.

Google is used only to confirm who is signing in (constitution 2.4.0). Scopes: openid email
profile. No Google script is loaded on any page; sign-in is a plain redirect.

The ID token comes straight from Google's token endpoint over HTTPS in a server-to-server call,
so its signature is not checked (OpenID Connect Core 3.1.3.7, item 6). Its claims are.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
TIMEOUT = 10
FIELDS = ("owner_email", "client_id", "client_secret", "public_url")
ENV = {"owner_email": "BUDGET_OWNER_EMAIL", "client_id": "GOOGLE_CLIENT_ID",
       "client_secret": "GOOGLE_CLIENT_SECRET", "public_url": "BUDGET_PUBLIC_URL"}
LABELS = {"owner_email": "owner's Google email", "client_id": "client ID", "client_secret": "client secret"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class GoogleError(Exception):
    """Google couldn't be reached or refused the code."""


class ClaimError(Exception):
    """The ID token isn't acceptable (wrong audience, expired, unverified email, ...)."""


# ---------------------------------------------------------------- settings file

def config_file(data_dir):
    return Path(data_dir) / "google.json"


def load(data_dir):
    try:
        raw = json.loads(config_file(data_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        raw = {}
    cfg = {k: str(raw.get(k) or "").strip() for k in FIELDS}
    for k, env in ENV.items():
        if os.environ.get(env):
            cfg[k] = os.environ[env].strip()
    cfg["owner_email"] = normalize_email(cfg["owner_email"])
    cfg["public_url"] = cfg["public_url"].rstrip("/")
    return cfg


def save(data_dir, owner_email, client_id, client_secret, public_url):
    path = config_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"owner_email": normalize_email(owner_email), "client_id": client_id.strip(),
            "client_secret": client_secret.strip(), "public_url": public_url.strip().rstrip("/")}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def missing(cfg):
    return [LABELS[k] for k in ("owner_email", "client_id", "client_secret") if not cfg.get(k)]


def is_ready(cfg):
    return not missing(cfg)


def masked(secret):
    return ("••••" + secret[-4:]) if secret else ""


def normalize_email(s):
    return (s or "").strip().lower()


def valid_email(s):
    s = normalize_email(s)
    return len(s) <= 254 and bool(EMAIL_RE.match(s))


def public_host(cfg):
    return urllib.parse.urlsplit(cfg.get("public_url") or "").netloc.lower()


# ---------------------------------------------------------------- the sign-in round trip

def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def challenge_for(verifier):
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def new_pkce():
    verifier = _b64url(secrets.token_bytes(48))
    return verifier, challenge_for(verifier)


def auth_url(cfg, redirect_uri, state, nonce, challenge):
    q = {"client_id": cfg["client_id"], "response_type": "code", "scope": "openid email profile",
         "redirect_uri": redirect_uri, "state": state, "nonce": nonce, "code_challenge": challenge,
         "code_challenge_method": "S256", "prompt": "select_account"}
    return AUTH_ENDPOINT + "?" + urllib.parse.urlencode(q)


def exchange_code(cfg, code, redirect_uri, verifier):
    """Swap the one-time code for tokens. Returns the id_token string."""
    body = urllib.parse.urlencode({
        "code": code, "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
        "redirect_uri": redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier,
    }).encode("ascii")
    req = urllib.request.Request(TOKEN_ENDPOINT, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise GoogleError(type(e).__name__) from None
    token = data.get("id_token")
    if not token:
        raise GoogleError("no id_token")
    return token


def decode_payload(id_token):
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (IndexError, ValueError, UnicodeError):
        raise ClaimError("unreadable token") from None
    if not isinstance(data, dict):
        raise ClaimError("unreadable token")
    return data


def check_claims(id_token, client_id, nonce, now=None):
    """Return {"email", "name"} for an acceptable token, else raise ClaimError."""
    c = decode_payload(id_token)
    now = time.time() if now is None else now
    if c.get("iss") not in ISSUERS:
        raise ClaimError("issuer")
    aud = c.get("aud")
    if aud != client_id and not (isinstance(aud, list) and client_id in aud):
        raise ClaimError("audience")
    try:
        if float(c.get("exp", 0)) <= now:
            raise ClaimError("expired")
    except (TypeError, ValueError):
        raise ClaimError("expired") from None
    if not nonce or c.get("nonce") != nonce:
        raise ClaimError("nonce")
    if c.get("email_verified") not in (True, "true"):
        raise ClaimError("unverified")
    email = normalize_email(c.get("email"))
    if not valid_email(email):
        raise ClaimError("email")
    name = " ".join(str(c.get("name") or "").split())[:60]
    return {"email": email, "name": name}
