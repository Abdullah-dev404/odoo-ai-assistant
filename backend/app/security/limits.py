"""Limits on logins, questions and changes.

Counted in memory, which suits the single backend process this app runs as. A restart resets them.
"""

import ipaddress
import math
import time
from collections import deque
from collections.abc import Callable, Hashable, Iterable

MINUTE, DAY = 60, 24 * 60 * 60


class RateLimiter:
    """At most `limit` events per key in any window of `seconds`."""

    def __init__(
        self, limit: int, seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._limit, self._seconds, self._clock = limit, seconds, clock
        self._events: dict[Hashable, deque[float]] = {}
        self._next_sweep = 0.0

    def wait(self, key: Hashable) -> int:
        """Seconds until the next event is allowed; 0 means now. Counts nothing."""
        now = self._clock()
        self._sweep(now)
        events = self._events.get(key)
        if events is None:
            return 0
        self._trim(events, now)
        if len(events) < self._limit:
            return 0
        return max(1, math.ceil(events[0] + self._seconds - now))

    def add(self, key: Hashable) -> None:
        self._events.setdefault(key, deque()).append(self._clock())

    def undo(self, key: Hashable) -> None:
        if events := self._events.get(key):
            events.pop()

    def clear(self, key: Hashable) -> None:
        self._events.pop(key, None)

    def _trim(self, events: deque[float], now: float) -> None:
        while events and events[0] <= now - self._seconds:
            events.popleft()

    def _sweep(self, now: float) -> None:
        """Forget idle keys, so that made-up names cannot fill the memory."""
        if now < self._next_sweep:
            return
        self._next_sweep = now + MINUTE
        for key, events in list(self._events.items()):
            self._trim(events, now)
            if not events:
                del self._events[key]


def take(limits: Iterable[tuple[RateLimiter, Hashable]]) -> int:
    """Count one event against every limit, or against none. Returns the seconds to wait."""
    limits = list(limits)
    if wait := max(limiter.wait(key) for limiter, key in limits):
        return wait
    for limiter, key in limits:
        limiter.add(key)
    return 0


def network_of(address: str | None) -> str:
    """One IPv6 customer controls a whole /64, so that counts as one address."""
    try:
        ip = ipaddress.ip_address(address or "")
    except ValueError:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((ip, 64), strict=False))
    return str(ip)


class LoginGuard:
    """Slows down password guessing.

    An attempt counts before the password is checked, so that many at once cannot slip through.
    The limit per name over all addresses is high: otherwise anyone could lock a user out easily.
    """

    WINDOW = 15 * MINUTE

    def __init__(self) -> None:
        self._pair = RateLimiter(5, self.WINDOW)
        self._address = RateLimiter(20, self.WINDOW)
        self._name = RateLimiter(50, self.WINDOW)

    def start(self, username: str, address: str | None) -> int:
        name, network = username.strip().lower(), network_of(address)
        return take([(self._pair, (name, network)), (self._address, network), (self._name, name)])

    def succeeded(self, username: str, address: str | None) -> None:
        name, network = username.strip().lower(), network_of(address)
        self._pair.clear((name, network))
        self._address.undo(network)
        self._name.undo(name)

    def is_last_attempt(self, username: str, address: str | None) -> bool:
        return self._pair.wait((username.strip().lower(), network_of(address))) > 0


class UsageLimits:
    """Questions cost money at the AI provider, so they are limited per user."""

    def __init__(self, questions_per_minute: int, questions_per_day: int) -> None:
        self._minute = RateLimiter(questions_per_minute, MINUTE)
        self._day = RateLimiter(questions_per_day, DAY)
        self._decisions = RateLimiter(30, MINUTE)

    def question(self, user_id: int) -> int:
        return take([(self._minute, user_id), (self._day, user_id)])

    def decision(self, user_id: int) -> int:
        return take([(self._decisions, user_id)])
