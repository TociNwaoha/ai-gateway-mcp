"""The web app: what every request passes through, then the addresses."""

import asyncio
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import accounts, config, keys, ledger, mcp, media, signing, suppliers
from .config import NANO
from .db import now, one, run, tx
from .errors import Denied
from .limits import caller, limit

log = logging.getLogger("gateway")
app = FastAPI(title=config.SITE, docs_url=None, redoc_url=None, openapi_url=None)


class NoQuery(logging.Filter):
    """The access log without what follows the "?", which can hold the signature that opens a file."""

    def filter(self, r):
        if isinstance(r.args, tuple) and len(r.args) == 5:
            r.args = (*r.args[:2], str(r.args[2]).split("?")[0], *r.args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(NoQuery())


# ---------- every request ----------
def problem(e: Denied) -> JSONResponse:
    kind = "invalid_request_error" if e.status < 500 else "api_error"
    headers = {"Retry-After": str(max(1, e.retry))} if e.retry is not None else None
    return JSONResponse({"error": {"code": e.code, "message": e.message, "type": kind}}, e.status, headers=headers)


def size_limit(path: str) -> int:
    return 4_000_000 if path.startswith("/v1/") or path == "/upload" else 1_000_000


TOO_LARGE = Denied(413, "too_large", "Request is too large.")


@app.middleware("http")
async def guard(req: Request, call):
    declared = req.headers.get("content-length") or "0"
    if not declared.isdecimal() or int(declared) > size_limit(req.url.path):
        res = problem(TOO_LARGE)
    else:
        try:
            if req.url.path.startswith("/v1/") and req.method != "GET":
                keys.check(req)  # before any of the body is read
            res = await call(req)
        except Denied as e:
            res = problem(e)
    res.headers.update({
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "same-origin",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    })  # fmt: skip
    if config.BASE_URL.startswith("https://"):
        res.headers["Strict-Transport-Security"] = "max-age=31536000"
    res.headers.setdefault("Cache-Control", "no-store")
    return res


class SizeCap:
    """Counts what really arrives, because a request sent in pieces declares no length."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        seen, over = 0, False

        async def counted():
            nonlocal seen, over
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > size_limit(scope["path"]):
                over = True
                raise ValueError("too large")  # stops the reading. Our own answer replaces whatever the app says
            return message

        async def ours(message):
            if not over:
                await send(message)

        try:
            await self.app(scope, counted, ours)
        except Exception:
            if not over:
                raise
        if over:
            await problem(TOO_LARGE)(scope, receive, send)


app.add_middleware(SizeCap)


@app.exception_handler(Denied)
async def denied(req: Request, e: Denied):
    return problem(e)


@app.exception_handler(RequestValidationError)
async def invalid(req: Request, e: RequestValidationError):
    first = e.errors()[0]
    where = ".".join(str(x) for x in first["loc"][1:])
    return problem(Denied(400, "invalid_request", f"{where}: {first['msg']}" if where else first["msg"]))


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# ---------- accounts, for a signed-in browser ----------
class Creds(BaseModel):
    email: str = Field(max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=10, max_length=200)


def signed_in(user_id: int) -> JSONResponse:
    res = JSONResponse({"ok": True})
    res.set_cookie(
        "session",
        accounts.start_session(user_id),
        max_age=accounts.SESSION_DAYS * 86400,
        httponly=True,
        secure=config.SECURE_COOKIES,
        samesite="lax",
    )
    return res


@app.post("/api/signup")
async def signup(b: Creds, req: Request):
    accounts.same_site(req)
    limit("signup" + caller(req), 5, 3600)
    pw = await asyncio.to_thread(accounts.hash_pw, b.password)
    email = b.email.lower()
    if not run("insert or ignore into users(email,pw,created) values(?,?,?)", email, pw, now()).rowcount:
        raise Denied(409, "exists", "That email already has an account. Sign in instead.")
    user_id = one("select id from users where email=?", email)["id"]
    with tx() as c:
        ledger.credit(c, user_id, "signup", config.SIGNUP_CREDIT, f"user_{user_id}", "Play money")
    return signed_in(user_id)


@app.post("/api/login")
async def login(b: Creds, req: Request):
    accounts.same_site(req)
    email = b.email.lower()
    limit("login" + caller(req), 20, 900)
    limit("login" + email, 10, 900)
    user = one("select * from users where email=?", email)
    right = await asyncio.to_thread(accounts.check_pw, b.password, user["pw"] if user else accounts.DUMMY)
    if not (user and right):
        raise Denied(401, "wrong", "That email and password don't match.")
    if user["status"] != "active":
        raise Denied(403, "blocked", "This account is paused.")
    return signed_in(user["id"])


@app.post("/api/logout")
async def logout(req: Request):
    accounts.need(req)
    run("delete from sessions where hash=?", keys.sha(req.cookies["session"]))
    res = JSONResponse({"ok": True})
    res.delete_cookie("session")
    return res


@app.get("/api/me")
async def me(req: Request):
    user = accounts.need(req)
    return {"email": user["email"], "balance": ledger.balance(user["id"])}


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    daily_limit_usd: float | None = Field(None, gt=0, le=10_000)


@app.get("/api/keys")
async def key_list(req: Request):
    return keys.listed(accounts.need(req)["id"])


@app.post("/api/keys")
async def key_new(b: KeyIn, req: Request):
    return {"key": keys.create(accounts.need(req)["id"], b.name, b.daily_limit_usd)}


@app.delete("/api/keys/{key_id}")
async def key_revoke(key_id: int, req: Request):
    keys.revoke(accounts.need(req)["id"], key_id)
    return {"ok": True}


# ---------- the API, for a key ----------
class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(pattern="^(system|user|assistant)$")
    content: str


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = "demo-chat"
    messages: list[Message] = Field(min_length=1)
    max_tokens: int = Field(1000, ge=1, le=8000)


PRICE_IN, PRICE_OUT = 1000, 3000  # made-up prices, in nano-dollars a token


async def simulated(asked: str):
    reply = f'This is a simulated reply. You asked: "{asked[:160]}"'
    yield {"text": reply}
    yield {"usage": (len(asked) // 4 + 4, len(reply) // 4)}
    yield {"supplier": "simulated"}


@app.post("/v1/chat/completions")
async def chat(b: ChatIn, req: Request):
    user, key = keys.use(req)
    if b.model != "demo-chat":
        raise Denied(404, "model_not_found", "That model doesn't exist.")
    # A token is at least one byte, so this many input tokens is the most it can be.
    bound = sum(len(m.content.encode()) + 16 for m in b.messages)
    rid = ledger.reserve(user["id"], b.model, bound * PRICE_IN + b.max_tokens * PRICE_OUT, key)
    events = (
        suppliers.stream(b.model_dump() | {"stream": True}) if suppliers.usable() else simulated(b.messages[-1].content)
    )
    said, usage, supplier, status, error = "", None, "", "released", "stopped"
    try:
        async for e in events:
            said += e.get("text", "")
            usage, supplier = e.get("usage", usage), e.get("supplier", supplier)
        # No usage means we don't know the price. The money stays on hold until someone has looked.
        status, error = ("settled", None) if usage else ("review", "supplier sent no usage")
    except suppliers.Upstream as e:
        error = e.code
        log.warning("%s %s %s", rid, e.code, e.detail)
        raise Denied(502, "supplier_error", "The model's supplier had a problem. You weren't charged.") from None
    finally:
        charge = usage[0] * PRICE_IN + usage[1] * PRICE_OUT if usage else 0
        done = ledger.finish(rid, status, charge, supplier, error)
    return JSONResponse(
        {
            "id": rid,
            "object": "chat.completion",
            "model": b.model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": said}, "finish_reason": "stop"}],
            "usage": usage and {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)},
            "cost_usd": done["charge"] / NANO,
        },
        headers={"X-Request-Id": rid},
    )


@app.post("/v1/media")
async def upload_with_key(req: Request):
    user, _ = keys.use(req)
    limit(f"up{user['id']}", 60, 3600)
    return media.keep_upload(user, await req.body())


@app.post("/upload")
async def upload_with_link(req: Request, k: str = ""):
    user = signing.upload_owner(k)
    limit(f"up{user['id']}", 60, 3600)
    return media.keep_upload(user, await req.body())


@app.get("/v1/media/{media_id}")
async def open_file(media_id: str, req: Request, e: int = 0, s: str = ""):
    m = one("select m.* from media m join users u on u.id=m.user_id where m.id=? and u.status='active'", media_id)
    user = accounts.current(req)
    allowed = m and (signing.file_open(media_id, e, s) or (user and user["id"] == m["user_id"]))
    if not allowed or not (media.folder() / m["id"]).exists():
        raise Denied(404, "not_found", "That file doesn't exist, or its link has expired.")
    return FileResponse(
        media.folder() / m["id"], media_type=m["mime"], headers={"Cache-Control": "private, max-age=3600"}
    )


@app.post("/webhooks/payments")
async def payment_webhook(req: Request):
    body, h = await req.body(), req.headers
    return {"result": signing.payment_event(body, h.get("x-timestamp", ""), h.get("x-signature", ""))}


app.include_router(mcp.router)
