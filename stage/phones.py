"""Phone sessions: a random cookie, a generated nickname, and nothing typed by a person.

No personal data is stored (CLAUDE.md rule 9). A session is a random token, a random user key,
and a nickname picked from two word lists. No IP address is read or kept.
"""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import qrcode

ADJECTIVES = [
    "Brave", "Bright", "Calm", "Clever", "Cosmic", "Curious", "Daring", "Eager", "Fancy",
    "Gentle", "Giddy", "Happy", "Jolly", "Keen", "Kind", "Lively", "Lucky", "Mellow", "Merry",
    "Mighty", "Nimble", "Plucky", "Proud", "Quick", "Quiet", "Rapid", "Shiny", "Snappy", "Spry",
    "Steady", "Sunny", "Swift", "Tidy", "Witty", "Zesty", "Bold", "Chipper", "Dapper", "Peppy",
    "Sturdy",
]  # fmt: skip
ANIMALS = [
    "Otter", "Badger", "Falcon", "Heron", "Lynx", "Marmot", "Narwhal", "Ocelot", "Panda",
    "Puffin", "Quokka", "Raven", "Seal", "Tapir", "Walrus", "Wombat", "Yak", "Zebra", "Beaver",
    "Bison", "Crane", "Dingo", "Egret", "Ferret", "Gecko", "Ibis", "Jackal", "Koala", "Lemur",
    "Moose", "Newt", "Osprey", "Pika", "Robin", "Stoat", "Toucan", "Urchin", "Vole", "Wren",
    "Gopher",
]  # fmt: skip

SESSION_TTL_SECONDS = 3 * 60 * 60
COOKIE_NAME = "btr_session"


def make_nickname(rng: Any = secrets) -> str:
    return f"{rng.choice(ADJECTIVES)} {rng.choice(ANIMALS)}"


@dataclass(frozen=True)
class PhoneSession:
    token: str
    key: str
    nick: str

    def to_json(self) -> str:
        return json.dumps({"key": self.key, "nick": self.nick})


class PhoneStore(Protocol):
    async def load_phone(self, token: str) -> str | None: ...
    async def save_phone(self, token: str, payload: str, ttl: int) -> None: ...


class Phones:
    def __init__(
        self,
        store: PhoneStore,
        *,
        max_sessions: int = 200,
        order_interval: float = 1.5,
        active_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.max_sessions = max_sessions
        self.order_interval = order_interval
        self.active_seconds = active_seconds
        self.clock = clock
        self._sessions: dict[str, PhoneSession] = {}
        self._nick_by_key: dict[str, str] = {}
        self._last_seen: dict[str, float] = {}
        self._last_order: dict[str, float] = {}

    # -- sessions --------------------------------------------------------------------------

    def _remember(self, session: PhoneSession) -> None:
        self._sessions[session.token] = session
        self._nick_by_key[session.key] = session.nick

    async def get(self, token: str | None) -> PhoneSession | None:
        if not token or len(token) > 64 or not token.isalnum():
            return None
        session = self._sessions.get(token)
        if session:
            return session
        raw = await self.store.load_phone(token)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            session = PhoneSession(token, str(data["key"]), str(data["nick"]))
        except (ValueError, KeyError, TypeError):
            return None
        self._remember(session)
        return session

    def active_count(self) -> int:
        cutoff = self.clock() - self.active_seconds
        return sum(1 for seen in self._last_seen.values() if seen >= cutoff)

    async def join(self, existing_token: str | None = None) -> PhoneSession | None:
        """Return the caller's session, creating one if there is room. None when full."""
        session = await self.get(existing_token)
        if session:
            return session
        if self.active_count() >= self.max_sessions:
            return None
        taken = set(self._nick_by_key.values())
        nick = make_nickname()
        for _ in range(30):
            if nick not in taken:
                break
            nick = make_nickname()
        session = PhoneSession(secrets.token_hex(16), f"phone-{secrets.token_hex(6)}", nick)
        await self.store.save_phone(session.token, session.to_json(), SESSION_TTL_SECONDS)
        self._remember(session)
        self._last_seen[session.key] = self.clock()
        return session

    # -- orders ----------------------------------------------------------------------------

    def allow_order(self, session: PhoneSession) -> float:
        """Rate limit. Returns 0 when allowed, else seconds until the next order is allowed."""
        now = self.clock()
        last = self._last_order.get(session.token)
        if last is not None and now - last < self.order_interval:
            return self.order_interval - (now - last)
        self._last_order[session.token] = now
        self._last_seen[session.key] = now
        return 0.0

    def active_nicknames(self) -> dict[str, str]:
        cutoff = self.clock() - self.active_seconds
        return {
            key: self._nick_by_key[key]
            for key, seen in self._last_seen.items()
            if seen >= cutoff and key in self._nick_by_key
        }


def qr_svg(url: str, dark: str = "#191919", light: str = "#ffffff") -> str:
    """A QR code as a self-contained SVG, drawn from the code's module matrix."""
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    quiet = 3
    total = size + quiet * 2
    path = []
    for y, row in enumerate(matrix):
        x = 0
        while x < size:
            if row[x]:
                start = x
                while x < size and row[x]:
                    x += 1
                path.append(f"M{start + quiet} {y + quiet}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR code to join">'
        f'<rect width="{total}" height="{total}" fill="{light}"/>'
        f'<path d="{"".join(path)}" fill="{dark}"/></svg>'
    )
