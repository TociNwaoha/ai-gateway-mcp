"""Links and webhooks that prove themselves with an HMAC signature instead of an API key."""

import hashlib
import hmac
import json
import re

from . import config, ledger
from .db import now, one, tx
from .errors import Denied

UPLOAD_SECONDS, FILE_SECONDS = 1800, 86400


def seal(text: str) -> str:
    return hmac.new(config.SIGNING_SECRET.encode(), text.encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    """Compare in constant time. As bytes, because odd characters in a str would raise an error."""
    return hmac.compare_digest(a.encode(), b.encode())


# ---------- upload links: an agent hands one out so the API key never has to appear in a command ----------
def upload_link(user_id: int, key_id: int) -> str:
    expires = now() + UPLOAD_SECONDS
    signature = seal(f"upload:{user_id}:{key_id}:{expires}")
    return f"{config.BASE_URL}/upload?k={user_id}.{key_id}.{expires}.{signature}"


def upload_owner(k: str):
    """Whose link this is. It can only add a file, for half an hour, and dies with the key that asked for it."""
    p = k.split(".")
    if len(k) < 120 and re.fullmatch(r"\d{1,15}\.\d{1,15}\.\d{1,15}\..+", k, re.ASCII) and len(p) == 4:
        user_id, key_id, expires = map(int, p[:3])
        if expires > now() and same(seal(f"upload:{user_id}:{key_id}:{expires}"), p[3]):
            user = one(
                "select u.* from users u join api_keys k on k.user_id=u.id "
                "where u.id=? and k.id=? and u.status='active' and k.revoked is null",
                *(user_id, key_id),
            )
            if user:
                return user
    raise Denied(404, "not_found", "This upload link has expired. Ask for a new one.")


# ---------- file links: open one file, for a day ----------
def file_link(media_id: str) -> str:
    expires = now() + FILE_SECONDS
    return f"{config.BASE_URL}/v1/media/{media_id}?e={expires}&s={seal(f'media:{media_id}:{expires}')}"


def file_open(media_id: str, expires: int, signature: str) -> bool:
    return expires > now() and same(seal(f"media:{media_id}:{expires}"), signature)


# ---------- payment webhooks ----------
def webhook_signature(body: bytes, ts: int) -> str:
    return hmac.new(config.SIGNING_SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def payment_event(body: bytes, ts: str, signature: str) -> str:
    """A signed event from the payment processor. Credits once per payment, however often the event arrives."""
    fresh = re.fullmatch(r"\d{1,12}", ts, re.ASCII) and abs(now() - int(ts)) <= 300
    if not fresh or not same(webhook_signature(body, int(ts)), signature):
        raise Denied(400, "bad_signature", "Signature check failed.")
    event = json.loads(body)
    with tx() as c:
        if not c.execute("insert or ignore into payment_events values(?,?)", (event["id"], now())).rowcount:
            return "duplicate"
        p = c.execute("select * from payments where id=?", (event["payment_id"],)).fetchone()
        if not p or event["cents"] != p["cents"]:
            raise Denied(400, "mismatch", "Payment does not match.")
        if event["type"] == "paid" and p["status"] == "pending":
            c.execute("update payments set status='paid' where id=?", (p["id"],))
            ledger.credit(c, p["user_id"], "deposit", p["cents"] * config.NANO // 100, p["id"], "Top-up")
        elif event["type"] == "refunded" and p["status"] == "paid":
            c.execute("update payments set status='refunded' where id=?", (p["id"],))
            ledger.credit(c, p["user_id"], "refund", -p["cents"] * config.NANO // 100, p["id"], "Refund")
    return "ok"
