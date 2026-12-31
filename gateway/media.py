"""Images and talking avatars, made by a simulated supplier. What's real is how they're paid for and kept."""

import asyncio
import hashlib
import math
import secrets
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import config, ledger, safe_fetch
from .config import NANO
from .db import now, one, rows, run, tx
from .errors import Denied, NeedsApproval
from .signing import file_link

PHOTO_MAX = 4_000_000
CONFIRM = "The face and the voice are mine, made up, or used with the person's permission."
DEMO_VIDEO = Path(__file__).with_name("demo.mp4")
JOB_SECONDS = 2  # how long a simulated video takes


@dataclass(frozen=True)
class Model:
    kind: str
    note: str
    price: float  # dollars for one image, or for one second of an avatar


# Made-up models and prices.
MODELS = {
    "demo-image": Model("image", "Quick drafts.", 0.02),
    "demo-image-pro": Model("image", "Fine detail.", 0.15),
    "demo-avatar": Model("avatar", "A person in a photo says your words.", 0.10),
}


def of_kind(kind: str) -> dict[str, Model]:
    return {k: m for k, m in MODELS.items() if m.kind == kind}


def agree(user, price: float, approved: float | None, what: str, also: str = ""):
    """Go on only if this is cheap, or the user agreed to a price that covers it. `also` is something else the
    user has to confirm first: then it never goes on, so they see the price together with what they confirm."""
    covered = approved is not None and approved + 0.005 >= price
    if not also and (covered or (approved is None and price <= config.ASK_ABOVE_USD)):
        return
    most = math.ceil(price * 100 - 1e-6) / 100
    left = ledger.balance(user["id"])["available"] / NANO
    over = f" That is over the ${approved:.2f} approved." if approved is not None and not covered else ""
    raise NeedsApproval(
        f"Not started, and nothing was charged. {what} costs ${price:.2f}.{over} "
        f"The user has ${left:.2f} of credit left{', which is not enough' if left < price else ''}. "
        "Tell the user this price and wait for their yes. Then call the tool again with the same arguments and "
        f"approved_usd: {approved if covered else most}." + (" " + also if also else "")
    )


# ---------- files ----------
def mime(b: bytes) -> str | None:
    """What a file is, from its first bytes. The name and type a caller claims are never trusted."""
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return None


def folder() -> Path:
    path = Path(config.MEDIA_DIR)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def store(user_id: int, kind: str, content_type: str, body: bytes, request_id: str | None = None) -> str:
    media_id = {"video": "vid_"}.get(kind, "img_") + secrets.token_hex(12)
    (folder() / media_id).write_bytes(body)
    run(
        "insert into media values(?,?,?,?,?,?,?)",
        *(media_id, user_id, request_id, kind, content_type, len(body), now()),
    )
    return media_id


def keep_upload(user, body: bytes) -> dict:
    kind = mime(body)
    if not kind:
        raise Denied(400, "bad_photo", "Send a PNG, JPEG or WebP photo as the body.")
    return {"id": store(user["id"], "upload", kind, body), "bytes": len(body)}


def picture(prompt: str, i: int, w: int = 256, h: int = 256) -> bytes:
    """A simulated image: a gradient whose colours come from the prompt."""
    d = hashlib.sha256(f"{prompt}{i}".encode()).digest()
    lines = (b"\0" + bytes(x + (y - x) * r // h for x, y in zip(d[:3], d[3:6], strict=True)) * w for r in range(h))

    def part(k: bytes, v: bytes) -> bytes:
        return struct.pack(">I", len(v)) + k + v + struct.pack(">I", zlib.crc32(k + v))

    head = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(b"".join(lines), 6)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", body) + part(b"IEND", b"")


async def photo_from(user, given: str):
    """Check the photo a caller named: an image on their own account, or a public https link."""
    if given.startswith("https://"):
        try:
            body = await safe_fetch.fetch(given, PHOTO_MAX)
        except ValueError as e:
            raise Denied(400, "bad_photo", f"The photo {e}") from None
        if not mime(body):
            raise Denied(400, "bad_photo", "That link isn't a PNG, JPEG or WebP photo.")
    elif not one("select 1 from media where id=? and user_id=? and mime like 'image/%'", given, user["id"]):
        raise Denied(400, "bad_photo", "That image isn't on this account.")


# ---------- making things ----------
async def make_images(user, key, model: str, prompt: str, n: int) -> tuple[dict, list[str]]:
    """Hold the price, make the images, then charge for the ones that arrived. A failure is free."""
    each = round(MODELS[model].price * NANO)
    rid = ledger.reserve(user["id"], model, each * n, key)
    made: list[str] = []
    try:
        for i in range(n):
            body = await asyncio.to_thread(picture, prompt, i)
            made.append(store(user["id"], "image", "image/png", body, rid))
    finally:
        done = ledger.finish(rid, "settled" if made else "released", each * len(made), "simulated")
    return done, made


def start_avatar(user, key, model: str, seconds: int) -> str:
    """Start a job. The price stays on hold until the video is here."""
    rid = ledger.reserve(user["id"], model, round(MODELS[model].price * seconds * NANO), key)
    job = "job_" + secrets.token_hex(12)
    with tx() as c:
        c.execute(
            "insert into jobs(id,user_id,request_id,state,seconds,ready_at) values(?,?,?,'running',?,?)",
            (job, user["id"], rid, seconds, now() + JOB_SECONDS),
        )
        # The exact sentence and the time are kept, so there is a record of what was confirmed.
        c.execute("insert into confirmations values(?,?,?,?)", (job, user["id"], CONFIRM, now()))
    return job


def look(user, job_id: str) -> dict:
    """Where a job is. The first look after it's ready stores the video and charges for it."""
    job = one("select * from jobs where id=? and user_id=?", job_id, user["id"])
    if not job:
        raise Denied(404, "not_found", "There is no such job on this account.")
    if job["state"] == "running" and job["ready_at"] <= now():
        video = store(user["id"], "video", "video/mp4", DEMO_VIDEO.read_bytes(), job["request_id"])
        run("update jobs set state='completed', media_id=? where id=?", video, job_id)
        hold = one("select hold from requests where id=?", job["request_id"])["hold"]
        ledger.finish(job["request_id"], "settled", hold, "simulated")
        job = one("select * from jobs where id=?", job_id)
    charge = one("select charge from requests where id=?", job["request_id"])["charge"]
    return {**dict(job), "cost_usd": charge / NANO, "link": job["media_id"] and file_link(job["media_id"])}


def made_with_keys(user) -> list[dict]:
    """This account's latest files, newest first."""
    return rows(
        "select id,kind,mime,bytes from media where user_id=? order by created desc, rowid desc limit 20", user["id"]
    )
