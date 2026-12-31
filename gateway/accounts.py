"""Passwords, browser sessions and the check that keeps other websites from acting for a signed-in user."""

import hashlib
import hmac
import secrets

from .db import now, one, run
from .errors import Denied
from .keys import sha

SESSION_DAYS = 30


def hash_pw(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(pw.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)
    return salt.hex() + "$" + digest.hex()


def check_pw(pw: str, stored: str) -> bool:
    return hmac.compare_digest(hash_pw(pw, bytes.fromhex(stored.split("$")[0])), stored)


# Checked when the email is unknown, so the answer takes as long as it does for a wrong password.
DUMMY = hash_pw("not-a-password")


def start_session(user_id: int) -> str:
    """The cookie's value. Like an API key, only its hash is stored."""
    token = secrets.token_urlsafe(32)
    run("insert into sessions values(?,?,?)", sha(token), user_id, now() + SESSION_DAYS * 86400)
    return token


def current(req):
    token = req.cookies.get("session")
    return token and one(
        "select u.* from sessions s join users u on u.id=s.user_id "
        "where s.hash=? and s.expires>? and u.status='active'",
        *(sha(token), now()),
    )


def same_site(req):
    """Another website can't send a custom header without CORS approval, which we never give. This blocks CSRF."""
    if req.method != "GET" and req.headers.get("x-app") != "1":
        raise Denied(403, "bad_origin", "Request blocked.")


def need(req):
    same_site(req)
    user = current(req)
    if not user:
        raise Denied(401, "sign_in", "Please sign in.")
    return user
