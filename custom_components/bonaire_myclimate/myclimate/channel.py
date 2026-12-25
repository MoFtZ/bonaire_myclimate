"""Requests and their replies on the live session.

A zone info reply carries no request id: it names only `getzoneinfo`, which
tells it from a push. So the channel has one request out at a time and
takes the next reply on the same connection as the answer. It serves the
live session only: the session opens it once the handshake is done and
closes it when the session is lost, which fails the request in flight. A
request that gets no reply in time means the session is dead (the unit
goes silent on a session it no longer serves): the channel tells the
session, which ends it.
"""

import asyncio
from collections.abc import Callable

from . import messages
from .errors import MyClimateError, NotConnectedError
from .models import ZoneInfo
from .timings import Timings

# Sends on the connection with the given generation; raises
# NotConnectedError, after closing the connection, if it cannot.
Transmit = Callable[[int, bytes], None]


class ConnectionLost(MyClimateError):
    """There is no live session, or it ended before the reply."""


class Channel:
    """Send requests on the live session and pair them with their replies.

    The caller waits for each request to end before sending the next.
    `on_silence(generation)` is called when a request on the session
    `generation` got no reply in time; the session then ends.
    """

    def __init__(
        self,
        transmit: Transmit,
        timings: Timings,
        on_silence: Callable[[int], None],
    ) -> None:
        self._transmit = transmit
        self._timings = timings
        self._on_silence = on_silence
        self._generation: int | None = None
        # The request in flight: its connection and the future for its reply.
        self._request: tuple[int, asyncio.Future[ZoneInfo]] | None = None
        # Loop time the latest request ended, or the channel opened.
        self._last_request = 0.0

    @property
    def generation(self) -> int | None:
        """The live session's connection; None while there is none."""
        return self._generation

    def quiet_for(self) -> float:
        """Seconds since the latest request ended, or the channel opened."""
        return asyncio.get_running_loop().time() - self._last_request

    def open(self, generation: int) -> None:
        """The session on connection `generation` is live."""
        self._generation = generation
        self._last_request = asyncio.get_running_loop().time()

    def close(self) -> None:
        """The live session is lost or being ended."""
        self._generation = None
        if self._request is not None and not self._request[1].done():
            self._request[1].set_exception(ConnectionLost("connection lost"))

    def zone_info_received(
        self, generation: int, zone_info: ZoneInfo, *, reply: bool
    ) -> None:
        """Every zone info on the session; `reply` if it answers a request."""
        request = self._request
        if (
            reply
            and request is not None
            and request[0] == generation
            and not request[1].done()
        ):
            request[1].set_result(zone_info)

    async def get_zone_info(self) -> ZoneInfo:
        """Ask for zone info and return the reply, never a push.

        Raises ConnectionLost, also when there is no reply in time (which
        ends the session).
        """
        generation = self._generation
        if generation is None:
            raise ConnectionLost("not connected")
        try:
            self._transmit(generation, messages.ZONE_INFO_REQUEST)
        except NotConnectedError:
            # Transmit closed the connection, and the session this channel.
            # Closing here too only makes sure a retry cannot spin.
            if self._generation == generation:
                self.close()
            raise ConnectionLost("not connected") from None
        loop = asyncio.get_running_loop()
        future: asyncio.Future[ZoneInfo] = loop.create_future()
        self._request = (generation, future)
        try:
            async with asyncio.timeout(self._timings.response_timeout):
                return await future
        except TimeoutError:
            pass
        finally:
            self._request = None
            self._last_request = loop.time()
        # Silence: the unit no longer serves this session. A late reply
        # would be taken as the next request's, so the session ends here.
        if self._generation == generation:
            self._on_silence(generation)
            if self._generation == generation:
                self.close()
        raise ConnectionLost("no zone info")
