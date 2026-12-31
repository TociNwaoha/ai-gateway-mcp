"""API keys: shown once, stored only as a hash, checked before anything else is read.

A key is 36 random bytes, so a plain SHA-256 is enough to store it safely: there is nothing to guess.
Passwords are guessable, so accounts.py uses salted scrypt for those.
"""

import hashlib
import secrets

from .config import NANO
from .db import day_start, now, one, rows, run
from .errors import Denied
from .limits import caller, limit

MOST_KEYS = 20


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def create(user_id: int, name: str, daily_limit_usd: float | None = None) -> str:
    """Make a key and return it. This is the only time it exists in readable form."""
    if one("select count(*) n from api_keys where user_id=? and revoked is null", user_id)["n"] >= MOST_KEYS:
        raise Denied(400, "too_many_keys", f"You can have {MOST_KEYS} keys. Revoke one first.")
    key = "sk-" + secrets.token_urlsafe(36)
    limit_nano = None if daily_limit_usd is None else int(daily_limit_usd * NANO)
    run(
        "insert into api_keys(user_id,name,prefix,hash,daily_limit,created) values(?,?,?,?,?,?)",
        *(user_id, name, key[:9], sha(key), limit_nano, now()),
    )
    return key


def listed(user_id: int) -> list[dict]:
    """What the account page shows: the first nine characters, never the key or its hash."""
    return rows(
        "select id,name,prefix,daily_limit,created,last_used from api_keys "
        "where user_id=? and revoked is null order by id desc",
        user_id,
    )


def revoke(user_id: int, key_id: int):
    """Stops the key at once, along with every upload link it made. Someone else's key answers like a missing one."""
    done = run("update api_keys set revoked=? where id=? and user_id=? and revoked is null", now(), key_id, user_id)
    if not done.rowcount:
        raise Denied(404, "not_found", "Not found.")


def check(req):
    """The key this request carries. Called from the middleware, before any of the body is read."""
    header = req.headers.get("authorization", "")
    key = None
    if header[:7].lower() == "bearer ":
        key = one(
            "select k.*, u.status user_status from api_keys k join users u on u.id=k.user_id "
            "where k.hash=? and k.revoked is null",
            sha(header[7:].strip()),
        )
    if not key or key["user_status"] != "active":
        limit("badkey" + caller(req), 60, 60)  # slows down anyone trying keys
        raise Denied(401, "invalid_api_key", "Missing or invalid API key.")
    return key


def use(req):
    """The account and key behind a request, counted against the account's rate limit."""
    key = check(req)
    limit(f"api{key['user_id']}", 600, 60)
    run("update api_keys set last_used=? where id=?", now(), key["id"])
    return one("select * from users where id=?", key["user_id"]), key


def spent_today(key_id: int) -> int:
    """What this key has spent since midnight UTC, counting work still running at its highest possible price."""
    return one(
        "select coalesce(sum(case when status in ('reserved','review') then hold else charge end),0) s "
        "from requests where key_id=? and created>=?",
        *(key_id, day_start()),
    )["s"]
