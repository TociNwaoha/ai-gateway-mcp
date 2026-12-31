"""Calling the companies that run the models: the key stays here, and a failure moves on to the next one.

The suppliers in this repository are made up. In the private app each one has its own adapter.
"""

import json
import os
import re
import time
from collections.abc import AsyncIterator

import httpx

# name: (address, the environment variable that holds its key). Keys are never in the code or the database.
SUPPLIERS = {
    "alpha": ("https://alpha.example/v1", "ALPHA_API_KEY"),
    "beta": ("https://beta.example/v1", "BETA_API_KEY"),
}
REST_AFTER, REST_SECONDS = 3, 60
client = httpx.AsyncClient(follow_redirects=False)
health: dict[str, dict] = {}


class Upstream(Exception):
    """A supplier's failure. `switch` says whether another supplier could do better."""

    def __init__(self, code: str, switch: bool = True, detail: str = ""):
        super().__init__(code)
        self.code, self.switch, self.detail = code, switch, detail


def failed(name: str):
    h = health.setdefault(name, {"row": 0, "until": 0.0})
    h["row"] += 1
    if h["row"] >= REST_AFTER:
        h["until"] = time.time() + REST_SECONDS


def worked(name: str):
    health.pop(name, None)


def usable() -> list[str]:
    """Suppliers with a key. Resting ones go last rather than away, so there is always a last try."""
    ready = [n for n, (_, var) in SUPPLIERS.items() if os.environ.get(var)]
    return sorted(ready, key=lambda n: health.get(n, {}).get("until", 0) > time.time())


def refusal(status: int, body: bytes, key: str) -> Upstream:
    """A supplier's error as ours. Customers get our own words, and the log gets this with the key cut out."""
    try:
        error = json.loads(body)["error"]
        message, code = str(error.get("message") or ""), str(error.get("code") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        message, code = body.decode(errors="replace"), ""
    code = " " + code if re.fullmatch(r"[a-z_]{3,40}", code) else ""
    # A request that one supplier calls malformed is malformed everywhere, so we don't try the next.
    return Upstream(f"supplier_http_{status}{code}", status not in (400, 413, 422), message.replace(key, "[key]")[:300])


async def call(name: str, body: dict) -> AsyncIterator[dict]:
    """One supplier's streamed reply, as {"text": ...} pieces and a last {"usage": (in, out)}."""
    base, var = SUPPLIERS[name]
    key = os.environ[var]
    try:
        async with client.stream(
            "POST", base + "/chat/completions", json=body, headers={"Authorization": "Bearer " + key}
        ) as r:
            if r.status_code != 200:
                raise refusal(r.status_code, await r.aread(), key)
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue
                d = json.loads(line[5:])
                if d.get("error") is not None:
                    raise Upstream("supplier_stream_error", detail=str(d["error"]).replace(key, "[key]")[:300])
                for choice in d.get("choices") or []:
                    if text := (choice.get("delta") or {}).get("content"):
                        yield {"text": text}
                if u := d.get("usage"):
                    yield {"usage": (int(u["prompt_tokens"]), int(u["completion_tokens"]))}
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Upstream("supplier_" + type(e).__name__.lower()) from None


async def stream(body: dict) -> AsyncIterator[dict]:
    """The reply from the first supplier that works. Once any text has been sent on, we never start over:
    the customer would see half of one answer and then another."""
    names = usable()
    if not names:
        raise Upstream("no_supplier", switch=False)
    for n, name in enumerate(names):
        began = False
        try:
            async for event in call(name, body):
                began = began or "text" in event
                yield event
            worked(name)
            yield {"supplier": name}
            return
        except Upstream as e:
            if e.switch:
                failed(name)
            if began or not e.switch or n + 1 == len(names):
                raise
