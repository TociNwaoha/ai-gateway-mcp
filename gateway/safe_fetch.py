"""Fetching a link a customer sent, without letting it reach our own network (SSRF).

Checking the name isn't enough: a name can point to a public address when we check it and a private one
when we connect. So we look it up once, check every address, and connect to the address we checked.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

client = httpx.AsyncClient(timeout=httpx.Timeout(20, connect=8), follow_redirects=False, trust_env=False)


async def resolve(host: str) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [f[4][0] for f in found]


def public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_global and not ip.is_multicast


async def fetch(url: str, most: int) -> bytes:
    """The file behind a public https link. Raises ValueError with a reason to show the customer."""
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port
    except ValueError:
        raise ValueError("isn't a link we can read.") from None
    if u.scheme != "https" or not host or port not in (None, 443) or u.username:
        raise ValueError("needs to be an ordinary https:// link.")
    try:
        found = await resolve(host)
    except (OSError, UnicodeError):
        found = []
    if not found or not all(public(a) for a in found):
        raise ValueError("doesn't lead to a public website.")
    address = f"[{found[0]}]" if ":" in found[0] else found[0]
    at = f"https://{address}{u.path or '/'}{'?' + u.query if u.query else ''}"
    try:
        # The TLS check still uses the real name (SNI), so the certificate has to match it.
        async with (
            asyncio.timeout(30),
            client.stream("GET", at, headers={"Host": host}, extensions={"sni_hostname": host}) as r,
        ):
            if r.status_code != 200:
                raise ValueError(f"answered {r.status_code} instead of the file.")
            out = bytearray()
            async for piece in r.aiter_bytes():
                out += piece
                if len(out) > most:
                    raise ValueError(f"is over {most // 1_000_000} MB.")
            return bytes(out)
    except (httpx.HTTPError, TimeoutError, UnicodeError):
        raise ValueError("didn't answer.") from None
