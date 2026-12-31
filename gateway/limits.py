"""Rate limits, kept in memory by one server process."""

import ipaddress
import time
from collections import defaultdict, deque

from .errors import Denied

MOST_NAMES = 50_000
hits: dict[str, deque] = defaultdict(deque)


def limit(name: str, most: int, seconds: int):
    """Turn the caller away if this name was counted `most` times in the last `seconds`."""
    t = time.monotonic()
    if len(hits) > MOST_NAMES:
        # Flooding us with new names drops the old counts first, not the ones that matter.
        for old in [k for k, v in hits.items() if not v or v[-1] < t - 3600]:
            del hits[old]
        if len(hits) > MOST_NAMES:
            hits.clear()
    q = hits[name]
    while q and q[0] < t - seconds:
        q.popleft()
    if len(q) >= most:
        wait = int(q[0] + seconds - t) + 1
        raise Denied(429, "rate_limited", "Too many requests. Wait a moment and try again.", wait)
    q.append(t)


def caller(req) -> str:
    """Who to count against. One home or server has a whole /64 of IPv6 addresses, so those count as one."""
    host = req.client.host if req.client else "?"
    if ":" not in host:
        return host
    return ":".join(ipaddress.IPv6Address(host.split("%")[0]).exploded.split(":")[:4])
