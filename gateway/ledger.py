"""Prepaid balances. Hold the most a request can cost, do the work, then charge what it really cost, once.

The balance is never stored. It's the sum of an append-only ledger minus what is on hold, so there is no
number to get out of step, and database triggers block edits and deletes.
"""

import secrets

from . import config, keys
from .db import day_start, now, one, tx
from .errors import Denied


def credit(c, user_id: int, kind: str, amount: int, ref: str, note: str = "") -> bool:
    """Append one entry. The unique (kind, ref) makes a repeat do nothing. True if it was new."""
    return (
        c.execute(
            "insert or ignore into ledger(user_id,kind,amount,ref,note,created) values(?,?,?,?,?,?)",
            (user_id, kind, amount, ref, note, now()),
        ).rowcount
        == 1
    )


def balance(user_id: int) -> dict:
    posted = one("select coalesce(sum(amount),0) s from ledger where user_id=?", user_id)["s"]
    held = one(
        "select coalesce(sum(hold),0) s from requests where user_id=? and status in ('reserved','review')", user_id
    )["s"]
    return {"posted": posted, "held": held, "available": posted - held}


def platform_spent_today() -> int:
    return one(
        "select coalesce(sum(case when status in ('reserved','review') then hold else charge end),0) s "
        "from requests where created>=?",
        day_start(),
    )["s"]


def reserve(user_id: int, model: str, hold: int, key=None) -> str:
    """Put the highest possible price on hold. Every limit is checked in the same transaction, so requests
    sent at the same moment can't each see the same money."""
    rid = "req_" + secrets.token_hex(12)
    with tx() as c:
        if platform_spent_today() + hold > config.PLATFORM_DAILY_CAP:
            raise Denied(503, "platform_limit", "We've reached today's capacity. It resets at midnight UTC.")
        if balance(user_id)["available"] < hold:
            raise Denied(402, "insufficient_credit", "Not enough credit for this request.")
        if key and key["daily_limit"] is not None and keys.spent_today(key["id"]) + hold > key["daily_limit"]:
            raise Denied(402, "key_limit", "This key has reached its daily spending limit.")
        c.execute(
            "insert into requests(id,user_id,key_id,model,status,hold,created) values(?,?,?,?,'reserved',?,?)",
            (rid, user_id, key and key["id"], model, hold, now()),
        )
    return rid


def finish(rid: str, status: str, charge: int = 0, supplier: str = "", error: str | None = None) -> dict:
    """Take a request off hold exactly once, and never charge more than was held. A second call changes nothing.
    'review' (the supplier never said what it used) keeps the hold until someone settles or releases it."""
    with tx() as c:
        r = c.execute("select * from requests where id=?", (rid,)).fetchone()
        if r["status"] not in ("reserved", "review"):
            return dict(r)
        charge = min(charge, r["hold"]) if status == "settled" else 0
        if charge:
            credit(c, r["user_id"], "usage", -charge, rid, r["model"])
        c.execute(
            "update requests set status=?,charge=?,supplier=?,error=?,finished=? where id=?",
            (status, charge, supplier, error, now(), rid),
        )
        return dict(c.execute("select * from requests where id=?", (rid,)).fetchone())
