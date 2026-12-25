"""Client of the local API of the WMS WebControl pro gateway."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aiohttp import ClientError, ClientResponseError, ClientSession, ClientTimeout

from .action import ON_SEND
from .const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_command_action,
    WMS_WebControl_pro_API_command_getConfiguration,
    WMS_WebControl_pro_API_command_getStatus,
    WMS_WebControl_pro_API_command_ping,
    WMS_WebControl_pro_API_command_sceneActions,
    WMS_WebControl_pro_API_protocolVersion,
    WMS_WebControl_pro_API_responseType,
    WMS_WebControl_pro_API_sceneActionType,
    WMS_WebControl_pro_API_source,
)
from .destination import Destination
from .exceptions import (
    WebControlProCommandError,
    WebControlProConnectionError,
    WebControlProResponseError,
)
from .refresh import DEFAULT_STATS_WINDOW, RefreshStats
from .room import Room
from .scene import Scene
from .store import HubStore
from .web_interface import WebInterface, WebStatus

__all__ = [
    "DEFAULT_COMMAND_SPACING",
    "DEFAULT_REQUEST_SPACING",
    "DEFAULT_RETRY_DELAY",
    "DEFAULT_STALE_WARNING_AFTER",
    "ConfigChanges",
    "WebControlPro",
]

DEFAULT_STALE_WARNING_AFTER = timedelta(hours=24)
DEFAULT_RETRY_DELAY = 1.0
DEFAULT_REQUEST_SPACING = 0.5
# The hub accepts a command at once and sends it on the radio afterwards. A
# status request right after a command was answered with radio busy in live
# tests (1.3 s, error 327685), so status requests wait this long after the
# last command.
DEFAULT_COMMAND_SPACING = 2.0
_RADIO_COMMANDS = frozenset(
    {WMS_WebControl_pro_API_command_action, WMS_WebControl_pro_API_command_sceneActions}
)


_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConfigChanges:
    """Destinations that appeared, disappeared or got a new name with a refresh."""

    added: frozenset[int] = frozenset()
    removed: frozenset[int] = frozenset()
    renamed: frozenset[int] = frozenset()


class WebControlPro:
    """Client of one WMS WebControl pro gateway."""

    def __init__(
        self,
        host: str,
        session: ClientSession,
        persist: str | None = None,
        *,
        stale_warning_after: timedelta = DEFAULT_STALE_WARNING_AFTER,
        retry_delay: float = DEFAULT_RETRY_DELAY,
        request_spacing: float = DEFAULT_REQUEST_SPACING,
        command_spacing: float | None = None,
        stats_window: timedelta = timedelta(seconds=DEFAULT_STATS_WINDOW),
        web_interface_fallback: bool = False,
    ) -> None:
        """Create a client.

        persist is the directory for the stored settings and the last state
        of the actions, without it nothing is stored. stale_warning_after
        sets how long a destination may stay silent before a warning is
        logged, retry_delay the pause in seconds between retries after a
        radio busy answer and request_spacing the minimum pause in seconds
        between two status requests, command_spacing the minimum pause in
        seconds between a command and the next status request, by default
        DEFAULT_COMMAND_SPACING. stats_window is the time that the recent
        success rate of the statistics looks back. web_interface_fallback asks
        a slat drive once over the interface of the web page of the hub when
        its status is answered with radio busy and takes the rotation limits
        of slats from there, by default it does not.
        """
        self.stale_warning_after = stale_warning_after
        self.stats_window = stats_window
        self.retry_delay = retry_delay
        self._common_lock = asyncio.Lock()
        self._status_lock = asyncio.Lock()
        # Held by a request to the web interface until it is answered. It has
        # its own lock, so it does not queue behind the requests of the API.
        self._web_lock = asyncio.Lock()
        self.request_spacing = request_spacing
        self._status_last = time.monotonic() - self.request_spacing
        self.command_spacing = (
            DEFAULT_COMMAND_SPACING if command_spacing is None else command_spacing
        )
        self._command_last = time.monotonic() - self.command_spacing
        # When each movement started by a command is over, by destination and
        # action. The hub handles one radio job at a time, a status request
        # to any device can cost a command that the drives still need.
        self._movements: dict[tuple[int, int], float] = {}
        # Pauses of the waiting status requests.
        self._status_pauses: set[asyncio.Task[None]] = set()
        self._web_interface = WebInterface(self) if web_interface_fallback else None
        self._host = host
        self._control = f"http://{host}/commonCommand"
        self._session = session
        self._store = HubStore(Path(persist) if persist else None)
        self._config: dict[str, Any] = {}
        self._dests: dict[int, Destination] = {}
        self._rooms: dict[int, Room] = {}
        self._scenes: dict[int, Scene] = {}

    async def _commonCommand(self, command: str, **kwargs: Any) -> Any:
        # One request at a time per hub, a command waits for a running status
        # request and the other way round.
        async with self._common_lock:
            return await self._exchange(command, **kwargs)

    async def _exchange(self, command: str, **kwargs: Any) -> Any:
        """Send one request, the caller holds _common_lock."""
        data = {
            "protocolVersion": WMS_WebControl_pro_API_protocolVersion,
            "command": command,
            "source": WMS_WebControl_pro_API_source,
        }
        data.update(kwargs)
        if command in _RADIO_COMMANDS and (on_send := ON_SEND.get()) is not None:
            on_send()
        _LOGGER.debug("Request to %s: %s", self._host, data)
        started = time.monotonic()
        try:
            answer = await self._post(command, data)
        finally:
            if command in _RADIO_COMMANDS:
                self._command_last = time.monotonic()
        elapsed = time.monotonic() - started
        if command == WMS_WebControl_pro_API_command_getConfiguration:
            _LOGGER.debug("Answer to %s received", command)
        else:
            _LOGGER.debug("Answer to %s after %.2f s: %s", command, elapsed, answer)
        if not isinstance(answer, dict):
            raise WebControlProResponseError(f"Unexpected answer to {command}")
        return answer

    async def _post(self, command: str, data: dict[str, Any]) -> Any:
        try:
            async with self._session.post(
                url=self._control, json=data, timeout=ClientTimeout(total=5)
            ) as response:
                response.raise_for_status()
                return await response.json()
        except (ClientResponseError, ValueError) as err:
            _LOGGER.debug("Unexpected answer to %s: %r", command, err)
            raise WebControlProResponseError(
                f"Unexpected answer to {command}: {err!r}"
            ) from err
        except (ClientError, TimeoutError) as err:
            _LOGGER.debug("No answer to %s: %r", command, err)
            raise WebControlProConnectionError(
                f"No answer to {command}: {err!r}"
            ) from err

    async def _command(self, command: str, **kwargs: Any) -> Any:
        answer = await self._commonCommand(command, **kwargs)
        if errors := answer.get("errors"):
            raise WebControlProCommandError(errors)
        return answer

    async def _ping(self) -> Any:
        return await self._commonCommand(WMS_WebControl_pro_API_command_ping)

    async def _getConfiguration(self) -> Any:
        return await self._commonCommand(
            WMS_WebControl_pro_API_command_getConfiguration
        )

    async def _getStatus(
        self,
        destinationId: int,
        sending: Callable[[], None] | None = None,
        skip: Callable[[], bool] | None = None,
    ) -> tuple[Any, float] | None:
        """Return the status answer and the seconds the hub took for it.

        sending is called right before the request goes to the hub, after the
        wait for the other requests and the spacing. skip is asked before
        every wait and before the request; if it returns True, the request is
        not sent and None is returned.
        """

        async def send() -> Any:
            return await self._exchange(
                WMS_WebControl_pro_API_command_getStatus,
                destinations=[destinationId],
            )

        async with self._status_lock:
            return await self._when_free(
                send, destinationId, self.request_spacing, sending, skip
            )

    async def _getWebStatus(
        self,
        destinationId: int,
        sending: Callable[[], None],
        skip: Callable[[], bool],
    ) -> tuple[WebStatus, float] | None:
        """Return the status read over the web interface like _getStatus.

        None also if the web interface is switched off or has no status.
        """
        if self._web_interface is None:
            return None
        return await self._web_interface.status(destinationId, sending, skip)

    async def _web_in_turn[T](
        self,
        send: Callable[[], Awaitable[T]],
        destinationId: int,
        spacing: float,
        sending: Callable[[], None] | None,
        skip: Callable[[], bool] | None,
    ) -> tuple[T, float] | None:
        """Run send for the web interface before the waiting API requests.

        It completes a request that was already sent, so the values of one
        device do not wait until all the others were asked.
        """
        async with self._web_lock:
            return await self._when_free(
                send, destinationId, spacing, sending, skip, web=True
            )

    async def _when_free[T](
        self,
        send: Callable[[], Awaitable[T]],
        destinationId: int,
        spacing: float,
        sending: Callable[[], None] | None,
        skip: Callable[[], bool] | None,
        *,
        web: bool = False,
    ) -> tuple[T, float] | None:
        """Run send once the hub is free for a status request, see _getStatus.

        spacing is the pause in seconds after the last status request. The
        caller holds the lock of its interface, web tells which one it is.
        """
        # Commands run while the request waits, so check again each time.
        while True:
            if skip is not None and skip():
                return None
            if (wait := self._status_wait(spacing)) > 0:
                _LOGGER.debug("Status request for %s waits %.2f s", destinationId, wait)
                # Outside _common_lock, commands do not wait for the spacing.
                pause = asyncio.create_task(asyncio.sleep(wait))
                self._status_pauses.add(pause)
                try:
                    await asyncio.wait((pause,))
                finally:
                    pause.cancel()
                    self._status_pauses.discard(pause)
                continue
            if not web and self._web_lock.locked():
                async with self._web_lock:
                    continue
            async with self._common_lock:
                # A command can have run or arrived during the wait for the lock.
                if (
                    (skip is not None and skip())
                    or self._status_wait(spacing) > 0
                    or (not web and self._web_lock.locked())
                ):
                    continue
                if sending is not None:
                    sending()
                # The waiting is not part of the answer time.
                started = time.monotonic()
                try:
                    answer = await send()
                finally:
                    self._status_last = time.monotonic()
                return answer, self._status_last - started

    def _status_wait(self, spacing: float) -> float:
        """Return the seconds until a status request may be sent."""
        now = time.monotonic()
        return max(
            spacing - (now - self._status_last),
            self.command_spacing - (now - self._command_last),
            max(self._movements.values(), default=now) - now,
        )

    def _start_movement(self, dest_id: int, action_id: int, duration: float) -> None:
        """Hold back all status requests while a command moves a device."""
        now = time.monotonic()
        self._movements = {k: end for k, end in self._movements.items() if end > now}
        self._movements[dest_id, action_id] = now + duration
        self._end_status_pauses()

    def _end_status_pauses(self) -> None:
        """Let the waiting status requests check again whether they may be sent."""
        for pause in self._status_pauses:
            pause.cancel()

    def _stop_movements(self, dest_id: int) -> None:
        """Forget the movements of a destination that was stopped."""
        self._movements = {
            key: end for key, end in self._movements.items() if key[0] != dest_id
        }
        self._end_status_pauses()

    async def _action(
        self,
        actions: list[dict[str, Any]],
        responseType: WMS_WebControl_pro_API_responseType = (
            WMS_WebControl_pro_API_responseType.Instant
        ),
    ) -> Any:
        return await self._command(
            WMS_WebControl_pro_API_command_action,
            responseType=responseType,
            actions=actions,
        )

    async def _sceneActions(
        self,
        sceneId: int,
        sceneActionType: WMS_WebControl_pro_API_sceneActionType = (
            WMS_WebControl_pro_API_sceneActionType.Execute
        ),
        responseType: WMS_WebControl_pro_API_responseType = (
            WMS_WebControl_pro_API_responseType.Instant
        ),
    ) -> Any:
        # A scene can move every cover.
        for dest in self._dests.values():
            for cover in dest._covers.values():
                cover._check.drop()
        return await self._command(
            WMS_WebControl_pro_API_command_sceneActions,
            responseType=responseType,
            sceneId=sceneId,
            sceneActionType=sceneActionType,
        )

    async def ping(self) -> bool:
        """Return True if the gateway answers the ping."""
        ping = await self._ping()
        return bool(ping.get("status") == 0)

    async def refresh(self) -> ConfigChanges:
        """Read the configuration and create destinations, rooms and scenes.

        A configuration that is not understood raises WebControlProResponseError
        and leaves the known destinations, rooms and scenes unchanged.

        A destination that is already known stays the same object, so its
        actions keep their movement model and stored state. It takes over the
        names of the configuration and the limits of its known actions. Only new destinations are created, and the
        result names the destinations that appeared, disappeared or got a new
        name. Rooms and scenes are created again.
        """
        config = await self._getConfiguration()
        known = self._dests
        try:
            # Ids are keys of several mappings and of the store, all as int.
            configs = {int(dest["id"]): dest for dest in config["destinations"]}
            # New actions read their stored data when they are created.
            await self._store.load(list(configs))
            dests = {
                dest_id: known.get(dest_id) or Destination(self, **dest)
                for dest_id, dest in configs.items()
            }
            rooms = {int(room["id"]): Room(self, **room) for room in config["rooms"]}
            scenes = {
                int(scene["id"]): Scene(self, **scene) for scene in config["scenes"]
            }
            # Copies with number ids, the known actions are looked up by them.
            actions = {
                dest_id: [{**act, "id": int(act["id"])} for act in dest["actions"]]
                for dest_id, dest in configs.items()
                if dest_id in known
            }
        except (KeyError, TypeError, ValueError) as err:
            raise WebControlProResponseError(
                f"Unexpected configuration: {err!r}"
            ) from err
        self._config = config
        self._dests = dests
        self._rooms = rooms
        self._scenes = scenes
        if self._web_interface is not None and dests.keys() != known.keys():
            self._web_interface.forget_drives()
        for dest_id, dest_actions in actions.items():
            dests[dest_id]._update_limits(dest_actions)
        return ConfigChanges(
            added=frozenset(self._dests) - frozenset(known),
            removed=frozenset(known) - frozenset(self._dests),
            renamed=frozenset(
                dest_id
                for dest_id, dest in configs.items()
                if dest_id in known and dests[dest_id]._rename(dest.get("names"))
            ),
        )

    async def prepare_web_interface(self) -> bool:
        """Read the key of the web interface and the rotation limits of the slats.

        The key takes about half a minute if none is stored that fits, commands
        and other status requests go on meanwhile. The rotation limits that the
        hub stores for its drives replace the ones in use, which are stored like
        limits that were set, see RotationLimits. Without this call both is done
        with the first radio busy answer of a slat drive.

        Returns True if both was read, False if it cannot be read or is not
        needed: the interface is switched off or the configuration that refresh
        read has no destination with slats.
        """
        if self._web_interface is None or not any(
            dest.hasAction(WMS_WebControl_pro_API_actionDescription.SlatDrive)
            or dest.hasAction(WMS_WebControl_pro_API_actionDescription.SlatRotate)
            for dest in self._dests.values()
        ):
            return False
        return await self._web_interface.prepare()

    def dest(self, name: str) -> Destination:
        """Return the destination with the given name or raise KeyError."""
        for dest in self._dests.values():
            if dest.name == name:
                return dest
        raise KeyError(f"Destination with name '{name}' not found")

    def diag(self) -> dict[str, Any]:
        """Return the client for the diagnostics."""
        return {
            "host": self._host,
            "config": self._config,
            "dests": {k: v.diag() for k, v in self._dests.items()},
            "rooms": {k: v.diag() for k, v in self._rooms.items()},
            "scenes": {k: v.diag() for k, v in self._scenes.items()},
            "web_interface": self._web_interface and self._web_interface.diag(),
        }

    @property
    def host(self) -> str:
        """Return the host of the gateway."""
        return self._host

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the configuration of the gateway."""
        return MappingProxyType(self._config)

    @property
    def dests(self) -> Mapping[int, Destination]:
        """Return the destinations by id."""
        return MappingProxyType(self._dests)

    @property
    def stats(self) -> RefreshStats:
        """Return the refresh counters of all destinations together."""
        return RefreshStats.combined(dest.stats for dest in self._dests.values())

    @property
    def web_interface_problem(self) -> str | None:
        """Return why the status over the web interface does not work any more.

        None while it works, was not needed yet or is switched off. The hub
        answered before each of these requests, so a hub that is offline or a
        drive that does not answer is no such problem.
        """
        return self._web_interface.problem if self._web_interface else None

    @property
    def rooms(self) -> Mapping[int, Room]:
        """Return the rooms by id."""
        return MappingProxyType(self._rooms)

    @property
    def scenes(self) -> Mapping[int, Scene]:
        """Return the scenes by id."""
        return MappingProxyType(self._scenes)
