"""A destination of the gateway, for example a drive, a light or a load."""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from .action import ON_SEND, Action
from .const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
    WMS_WebControl_pro_API_animationType,
    WMS_WebControl_pro_API_drivingCause,
)
from .cover import Cover
from .exceptions import WebControlProError
from .light import Light
from .load import Load
from .names import first_name, usable_name
from .refresh import (
    ERROR_RADIO_BUSY,
    RefreshCause,
    RefreshOutcome,
    RefreshResult,
    RefreshStats,
    StaleChange,
)
from .room import Room
from .slat_rotation import SlatRotation
from .travel import Measurement

if TYPE_CHECKING:
    from .webcontrol import WebControlPro

__all__ = [
    "DEFAULT_REFRESH_RETRIES",
    "FAULT_FOLLOW_UP_DELAYS",
    "FOLLOW_UP_DELAY",
    "MAX_FOLLOW_UPS",
    "UNCONFIRMED_FOLLOW_UP_DELAY",
    "Destination",
]

# A busy radio channel is not asked again, every request adds radio traffic.
DEFAULT_REFRESH_RETRIES = 0

# A measurement that deviates from the known position means the cover moved
# without a command of the library or still moves. The status is asked again
# after this delay until two results match, at most MAX_FOLLOW_UPS times.
FOLLOW_UP_DELAY = 30.0
MAX_FOLLOW_UPS = 3

# A status after a cover command that brought no data is requested once more. In
# measurements the hub answered again after 15 seconds, the next regular request
# can be half an hour away.
UNCONFIRMED_FOLLOW_UP_DELAY = 60.0

# A reported fault is checked sooner than by the regular requests, but only a
# few times as radio time is scarce.
FAULT_FOLLOW_UP_DELAYS = (60.0, 300.0, 900.0)

# Drive actions that get a cover, a dimming action is a percentage as well.
_DRIVES = (
    WMS_WebControl_pro_API_actionDescription.AwningDrive,
    WMS_WebControl_pro_API_actionDescription.ValanceDrive,
    WMS_WebControl_pro_API_actionDescription.SlatDrive,
    WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive,
    WMS_WebControl_pro_API_actionDescription.WindowDrive,
)

_LOGGER = logging.getLogger(__name__)


def _earliest(delays: Iterable[float | None]) -> float | None:
    """Return the shortest delay, None without one."""
    return min((delay for delay in delays if delay is not None), default=None)


@dataclass
class _StatusRequest:
    """One status request and the callers of refresh that await it."""

    callers: int = 0
    # While True, the answer of the hub is still taken over after a cancel.
    at_hub: bool = False
    # Set once every caller cancelled, a busy answer is not retried then.
    abandoned: bool = False
    # The answer came over the web interface, which has no driving cause.
    web: bool = False
    task: asyncio.Task[RefreshOutcome] = field(init=False)


class Destination:
    """A component of the gateway with its actions and the last known status."""

    def __init__(
        self,
        control: WebControlPro,
        id: int,
        actions: list[dict[str, Any]],
        animationType: int,
        names: object = None,
        **kwargs: Any,
    ) -> None:
        self._control = control
        self._id = int(id)
        if (name := usable_name(first_name(names))) is None:
            _LOGGER.warning("Destination %s has no name in the configuration", self._id)
        self._name = name or f"Destination {self._id}"
        self._actions = {
            action.id: action for action in (Action(self, **data) for data in actions)
        }
        self._animationType = WMS_WebControl_pro_API_animationType(animationType)
        self._drivingCause = WMS_WebControl_pro_API_drivingCause.Unknown
        self._unknownProducts: dict[int, Any] = {}
        self._heartbeatError = None
        self._blocking = None
        self._status: dict[str, Any] = {}
        self._stats = RefreshStats(window=control.stats_window.total_seconds())
        self._stats.restore_recent(control._store.recent_results(self._id))
        # The hub runs only the last command of a destination, its commands
        # are sent one after the other.
        self._command_lock = asyncio.Lock()
        # When the last stop was accepted, None after a later drive or turn.
        self._stopped_at: float | None = None
        # Counts the commands, a status requested before one is not taken over.
        self._commands = 0
        self._follow_ups = 0
        self._fault_follow_ups = 0
        # The status after the last cover command may still be asked once more.
        self._confirm = False
        # A status request that waits for the other requests. A refresh
        # meanwhile joins it, its answer is newer than the call.
        self._waiting: _StatusRequest | None = None
        # Every drive has a cover from the start, so its model is restored and
        # takes every status over.
        self._covers = {
            action.id: self._new_cover(action)
            for action in self._actions.values()
            if action.actionDescription in _DRIVES
        }
        self._light: Light | None = None
        self._load: Load | None = None
        self._slat_rotation: SlatRotation | None = None

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<Destination {self.id}: {self}>"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Destination) and self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    @property
    def host(self) -> str:
        """Return the host of the gateway."""
        return self._control.host

    @property
    def id(self) -> int:
        """Return the id of the destination."""
        return self._id

    @property
    def name(self) -> str:
        """Return the name of the destination."""
        return self._name

    def _rename(self, names: object) -> bool:
        """Take over the names of the configuration, True if the name changed.

        A configuration without a name keeps the known one.
        """
        name = usable_name(first_name(names))
        if name is None or name == self._name:
            return False
        self._name = name
        return True

    def _update_limits(self, actions: list[dict[str, Any]]) -> None:
        """Take over the limits of the known actions from the configuration."""
        for config in actions:
            if action := self._actions.get(config["id"]):
                action._update_limits(config)

    @property
    def actions(self) -> Mapping[int, Action]:
        """Return the actions of the destination by id."""
        return MappingProxyType(self._actions)

    @property
    def animationType(self) -> WMS_WebControl_pro_API_animationType:
        """Return the kind of device that the destination controls."""
        return self._animationType

    @property
    def drivingCause(self) -> WMS_WebControl_pro_API_drivingCause:
        """Return why the drive moved last."""
        return self._drivingCause

    @property
    def room(self) -> Room | None:
        """Return the room of the destination, if it belongs to one."""
        for room in self._control.rooms.values():
            if self._id in room._destination_ids:
                return room
        return None

    @property
    def blocking(self) -> bool | None:
        """Return True if the last report says the drive is blocked.

        None if no status has reported it yet.
        """
        return None if self._blocking is None else bool(self._blocking)

    @property
    def heartbeat_error(self) -> bool | None:
        """Return True if the last report says the device misses its heartbeat.

        None if no status has reported it yet.
        """
        return None if self._heartbeatError is None else bool(self._heartbeatError)

    @property
    def fault(self) -> bool | None:
        """Return True while a blocked drive or a heartbeat error is reported.

        Only a status changes it, neither a command nor a failed request.
        None if no status has reported either of them yet.
        """
        if self.blocking is None and self.heartbeat_error is None:
            return None
        return bool(self.blocking or self.heartbeat_error)

    @property
    def available(self) -> bool:
        """Return False while a fault is reported, see fault.

        Commands are sent regardless, do not use it to lock out operation.
        """
        return not self.fault

    @property
    def status(self) -> Mapping[str, Any]:
        """Return the last status that the gateway answered."""
        return MappingProxyType(self._status)

    @property
    def covers(self) -> Mapping[int, Cover]:
        """Return the covers of the destination by the id of their drive action."""
        return MappingProxyType(self._covers)

    @property
    def stats(self) -> RefreshStats:
        """Return a snapshot of the refresh counters of this destination."""
        return self._stats.snapshot()

    async def sync(self) -> None:
        """Store changes of all actions with one write for each file."""
        for action in self._actions.values():
            action._publish()
        for cover in self._covers.values():
            cover._publish()
        await self._control._store.flush()

    async def refresh(
        self,
        retries: int = DEFAULT_REFRESH_RETRIES,
        *,
        raise_on_error: bool = False,
        cause: RefreshCause = RefreshCause.COMMAND,
    ) -> RefreshOutcome:
        """Request the status once and retry up to retries times if radio busy.

        With retries=0 exactly one request is sent. The values are taken over
        by the actions and the measured percentage and rotation by the
        movement models of all drives, whether a cover was asked for or not,
        and stored. A status that went to the hub before a command of the
        destination was sent is not taken over. A request that waited for the
        other requests while a command of the destination was sent is not sent,
        the command plans its own request (result SKIPPED, not counted in
        stats). On any failure the previously known
        values stay unchanged. The outcome tells how each cover took the
        measurement over and when to ask again. It is counted in stats
        instead of being logged for every failure. With raise_on_error a
        WebControlProError of the request is raised instead of counted.
        cause tells the statistics a regular request from one after a command.
        A refresh while a request of the destination still waits to be sent
        gets the outcome or the error of that request instead of sending its own.

        A cancelled caller leaves the request to the others. The last one
        cancels a request or retry that still waits to be sent. A request at the
        hub runs to the end, so its answer is taken over and stored, and only
        then that caller gets its CancelledError.
        """
        if not raise_on_error and (request := self._waiting) is not None:
            _LOGGER.debug("Status of %s (%s) joins the waiting request", self, self._id)
        else:
            request = _StatusRequest()
            if not raise_on_error:
                self._waiting = request

            async def run() -> RefreshOutcome:
                try:
                    return await self._refresh(retries, raise_on_error, cause, request)
                finally:
                    self._sent(request)

            # Started at once, so a free hub gets it before this call yields.
            request.task = asyncio.create_task(run(), eager_start=True)

        request.callers += 1
        try:
            # Unlike awaiting the task, this leaves it running on cancel.
            await asyncio.wait((request.task,))
        except asyncio.CancelledError:
            request.callers -= 1
            if not request.callers:
                await self._abandon(request)
            raise
        return request.task.result()

    async def _abandon(self, request: _StatusRequest) -> None:
        """End a status request that all its callers cancelled."""
        task = request.task
        request.abandoned = True
        if not request.at_hub:
            # A refresh before the task has ended must not join it.
            self._sent(request)
            task.cancel()
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait((task,))
        if not task.cancelled() and (err := task.exception()) is not None:
            _LOGGER.warning(
                "Status of %s (%s) failed after its callers were cancelled: %r",
                self,
                self._id,
                err,
            )

    def _sent(self, request: _StatusRequest) -> None:
        """Let later refreshes send their own request."""
        if self._waiting is request:
            self._waiting = None

    async def _refresh(
        self,
        retries: int,
        raise_on_error: bool,
        cause: RefreshCause,
        request: _StatusRequest,
    ) -> RefreshOutcome:
        result, values, duration, commands = await self._request_status(
            retries, raise_on_error, request
        )
        if result is RefreshResult.SKIPPED:
            _LOGGER.debug(
                "Status of %s (%s), %s: skipped, a command was sent while it waited",
                self,
                self._id,
                cause.value,
            )
            return RefreshOutcome(result)
        self._record(result, cause, duration)
        if result is not RefreshResult.OK:
            self._follow_ups = 0
            delays: tuple[float | None, ...] = ()
            # After a command its own request goes on with the checks.
            if self._commands == commands:
                delays = (self._unconfirmed_follow_up(), self._fault_follow_up())
            outcome = RefreshOutcome(result, follow_up=_earliest(delays))
        elif self._commands != commands:
            outcome = RefreshOutcome(result, values, outdated=True)
        else:
            self._confirm = False
            measurements = self._take_over(
                values, None if request.web else self._drivingCause
            )
            delays = (self._follow_up(measurements), self._fault_follow_up())
            outcome = RefreshOutcome(
                result,
                values,
                MappingProxyType(measurements),
                follow_up=_earliest(delays),
            )
        _LOGGER.debug(
            "Status of %s (%s), %s: %s %s, %s",
            self,
            self._id,
            cause.value,
            result.value,
            values,
            "outdated"
            if outcome.outdated
            else f"follow-up {outcome.follow_up}, {self._follow_ups} in a row",
        )
        if outcome and not outcome.outdated:
            await self.sync()
        else:
            await self._control._store.flush()
        return outcome

    def _start_command(self, *, confirm: bool = False) -> None:
        """Count a command of a facade, it starts a new series of follow-ups.

        With confirm a status without data after it is requested once more.
        """
        self._commands += 1
        self._confirm = confirm
        self._follow_ups = 0
        # A waiting request is skipped, a refresh after the command sends its own.
        self._waiting = None

    def _start_movement(self, action: Action, duration: float) -> None:
        """Tell the hub client that an accepted command moves the device."""
        self._control._start_movement(self._id, action.id, duration)

    async def _run_command[T](self, command: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Run one command of a facade after the ones before it.

        A caller cancelled while the command waits to be sent stops it. Once it
        goes to the hub, sending, taking over the state and storing it run to
        the end, and only then the caller gets its CancelledError.
        """
        sent = False

        def sending() -> None:
            nonlocal sent
            sent = True

        async def run() -> T:
            ON_SEND.set(sending)
            return await command()

        async with self._command_lock:
            task = asyncio.create_task(run())
            try:
                # Unlike awaiting the task, this leaves it running on cancel.
                await asyncio.wait((task,))
            except asyncio.CancelledError:
                if not sent:
                    task.cancel()
                while not task.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait((task,))
                if not task.cancelled() and (err := task.exception()) is not None:
                    _LOGGER.warning(
                        "Command of %s (%s) failed after its caller was cancelled: %r",
                        self,
                        self._id,
                        err,
                    )
                raise
            return task.result()

    def _take_over(
        self,
        values: dict[int, dict[str, Any]],
        driving_cause: WMS_WebControl_pro_API_drivingCause | None,
    ) -> dict[int, Measurement]:
        """Hand the values to the actions and the drives, by drive action id."""
        for action_id, value in values.items():
            self._actions[action_id]._update_params(value)
        measurements: dict[int, Measurement] = {}
        for drive_id, cover in self._covers.items():
            if (measurement := cover._take_over(values, driving_cause)) is not None:
                measurements[drive_id] = measurement
        return measurements

    def _follow_up(self, measurements: dict[int, Measurement]) -> float | None:
        """Count a deviation of the destination, return the delay to ask again.

        A destination is asked again for all its covers together. A status
        taken during a calculated drive leaves the count as it is.
        """
        applied = [m for m in measurements.values() if m.applied]
        if any(m.deviation for m in applied) and self._follow_ups < MAX_FOLLOW_UPS:
            self._follow_ups += 1
            return FOLLOW_UP_DELAY
        if applied or not measurements:
            self._follow_ups = 0
        return None

    def _unconfirmed_follow_up(self) -> float | None:
        """Return the delay to ask once more for the result of a cover command."""
        if not self._confirm:
            return None
        self._confirm = False
        return UNCONFIRMED_FOLLOW_UP_DELAY

    def _fault_follow_up(self) -> float | None:
        """Return the delay to check a reported fault again, None to leave it."""
        if not self.fault:
            self._fault_follow_ups = 0
        elif self._fault_follow_ups < len(FAULT_FOLLOW_UP_DELAYS):
            self._fault_follow_ups += 1
            return FAULT_FOLLOW_UP_DELAYS[self._fault_follow_ups - 1]
        return None

    async def _request_status(
        self,
        retries: int,
        raise_on_error: bool,
        request: _StatusRequest,
    ) -> tuple[RefreshResult, dict[int, dict[str, Any]], float | None, int]:
        """Return the result, the values and the answer time of the last request.

        The last item is the command count when the request started, a command
        sent while it waits skips it and one sent later makes its answer
        outdated.
        """
        status: dict[str, Any] = {}
        duration: float | None = None
        commands = self._commands

        def sending() -> None:
            request.at_hub = True
            self._sent(request)

        def skip() -> bool:
            return self._commands != commands

        for attempt in range(retries + 1):
            try:
                answer = await self._control._getStatus(self._id, sending, skip)
            except WebControlProError:
                if raise_on_error:
                    raise
                return RefreshResult.ERROR, {}, None, commands
            if answer is None:
                return RefreshResult.SKIPPED, {}, None, commands
            status, duration = answer
            if ERROR_RADIO_BUSY not in (status.get("errors") or ()):
                break
            if attempt < retries:
                request.at_hub = False
                if request.abandoned:
                    return RefreshResult.BUSY, {}, duration, commands
                await asyncio.sleep(self._control.retry_delay)
        else:
            answer = await self._ask_web_interface(request, sending, skip)
            if answer is None:
                return RefreshResult.BUSY, {}, duration, commands
            return RefreshResult.OK, *answer, commands

        if not status:
            return RefreshResult.EMPTY, {}, duration, commands

        try:
            values = self._apply_status(status)
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Unexpected status for %s (%s): %r", self, self._id, err)
            return RefreshResult.ERROR, {}, duration, commands
        if values is None:
            result = (
                RefreshResult.ERROR if status.get("errors") else RefreshResult.EMPTY
            )
            return result, {}, duration, commands
        self._status = status
        return RefreshResult.OK, values, duration, commands

    async def _ask_web_interface(
        self,
        request: _StatusRequest,
        sending: Callable[[], None],
        skip: Callable[[], bool],
    ) -> tuple[dict[int, dict[str, Any]], float] | None:
        """Return the values and the answer time after a radio busy answer.

        Only for slat drives, the bytes of other devices are not known. None
        if the web interface has no values either.
        """
        cover = next(
            (
                cover
                for cover in self._covers.values()
                if cover.drive.actionDescription
                is WMS_WebControl_pro_API_actionDescription.SlatDrive
            ),
            None,
        )
        request.at_hub = False
        if cover is None or request.abandoned:
            return None
        answer = await self._control._getWebStatus(self._id, sending, skip)
        if answer is None:
            return None
        status, duration = answer
        values: dict[int, dict[str, Any]] = {}
        if status.percentage is not None:
            values[cover.drive.id] = {"percentage": status.percentage}
        if status.rotation is not None and cover.rotation is not None:
            values[cover.rotation.id] = {"rotation": status.rotation}
        if not values:
            return None
        self._stats.web_interface += 1
        request.web = True
        return values, duration

    def _apply_status(self, status: dict[str, Any]) -> dict[int, dict[str, Any]] | None:
        values: dict[int, dict[str, Any]] = {}
        refreshed = False
        for detail in status.get("details") or ():
            # Ids can arrive as text, actions are keyed by number.
            dest_id = detail.get("destinationId")
            if dest_id not in (self._id, str(self._id)) or "data" not in detail:
                continue

            refreshed = True
            data = detail["data"]
            if "drivingCause" in data:
                self._drivingCause = WMS_WebControl_pro_API_drivingCause(
                    data["drivingCause"]
                )
            if "heartbeatError" in data:
                self._heartbeatError = data["heartbeatError"]
            if "blocking" in data:
                self._blocking = data["blocking"]

            for product in data.get("productData", []):
                action_id = int(product["actionId"])
                if action_id in self._actions and "value" in product:
                    values[action_id] = dict(product["value"])
                    continue

                _LOGGER.debug(
                    "Unknown actionId %s in productData for %s (%s)",
                    action_id,
                    self,
                    self._id,
                )
                self._unknownProducts[action_id] = product

        return values if refreshed else None

    def _record(
        self, result: RefreshResult, cause: RefreshCause, duration: float | None
    ) -> None:
        change = self._stats.record(
            result,
            now=time.monotonic(),
            stale_after=self._control.stale_warning_after.total_seconds(),
            cause=cause,
            duration=duration,
        )
        self._control._store.set_recent_results(self._id, self._stats.recent_by_clock())
        if change is StaleChange.STALE:
            _LOGGER.warning(
                "No status for %s (%s) for %s, last result: %s",
                self,
                self._id,
                self._control.stale_warning_after,
                result.value,
            )
        elif change is StaleChange.RECOVERED:
            _LOGGER.warning("Status for %s (%s) is available again", self, self._id)

    def hasAction(
        self,
        actionDescription: WMS_WebControl_pro_API_actionDescription,
        actionType: WMS_WebControl_pro_API_actionType | None = None,
    ) -> bool:
        """Return True if the destination has a matching action."""
        for action in self._actions.values():
            if action.actionDescription == actionDescription and (
                actionType is None or actionType == action.actionType
            ):
                return True
        return False

    def action(
        self,
        actionDescription: WMS_WebControl_pro_API_actionDescription,
        actionType: WMS_WebControl_pro_API_actionType | None = None,
    ) -> Action:
        """Return the matching action or raise NotImplementedError."""
        for action in self._actions.values():
            if action.actionDescription == actionDescription and (
                actionType is None or actionType == action.actionType
            ):
                return action
        type_name = "*" if actionType is None else actionType.name
        raise NotImplementedError(
            f"Failed to find action with description {actionDescription.name} "
            f"and type {type_name} in {self} ({self._id})"
        )

    def cover(
        self, actionDescription: WMS_WebControl_pro_API_actionDescription
    ) -> Cover:
        """Return the commands of the cover moved by the matching drive action.

        A slat drive has the rotation of the destination as well. Raises
        NotImplementedError if the destination has no such drive or the
        action is no drive.
        """
        drive = self.action(actionDescription)
        if (cover := self._covers.get(drive.id)) is None:
            raise NotImplementedError(f"{drive} of {self} ({self._id}) is no drive")
        return cover

    def _new_cover(self, drive: Action) -> Cover:
        rotation = None
        if (
            drive.actionDescription
            is WMS_WebControl_pro_API_actionDescription.SlatDrive
            and self.hasAction(WMS_WebControl_pro_API_actionDescription.SlatRotate)
        ):
            rotation = self.action(WMS_WebControl_pro_API_actionDescription.SlatRotate)
        return Cover(self, drive, rotation)

    def light(self) -> Light:
        """Return the commands of the light of the destination.

        A dimmer gets its dimming action as well. Raises NotImplementedError
        if the destination has no light switch.
        """
        if self._light is None:
            switch = self.action(WMS_WebControl_pro_API_actionDescription.LightSwitch)
            dimming = None
            if self.hasAction(WMS_WebControl_pro_API_actionDescription.LightDimming):
                dimming = self.action(
                    WMS_WebControl_pro_API_actionDescription.LightDimming
                )
            self._light = Light(self, switch, dimming)
        return self._light

    def load(self) -> Load:
        """Return the commands of the load of the destination.

        Raises NotImplementedError if the destination has no load switch.
        """
        if self._load is None:
            self._load = Load(
                self, self.action(WMS_WebControl_pro_API_actionDescription.LoadSwitch)
            )
        return self._load

    def slat_rotation(self) -> SlatRotation:
        """Return the commands of slats that turn without a slat drive.

        Raises NotImplementedError if the destination has no rotation action
        or has a slat drive: then Destination.cover with the slat drive turns
        the slats, so that a running drive goes on.
        """
        if self._slat_rotation is None:
            rotation = self.action(WMS_WebControl_pro_API_actionDescription.SlatRotate)
            if self.hasAction(WMS_WebControl_pro_API_actionDescription.SlatDrive):
                raise NotImplementedError(
                    f"{self} ({self._id}) turns its slats with the slat drive cover"
                )
            self._slat_rotation = SlatRotation(self, rotation)
        return self._slat_rotation

    async def identify(self) -> None:
        """Send the identify command of the hub to the device.

        Waits for the other commands of the destination. Raises
        NotImplementedError if the destination has no identify action.
        """
        action = self.action(WMS_WebControl_pro_API_actionDescription.Identify)

        async def send() -> None:
            self._start_command()
            await action.prep()()

        await self._run_command(send)

    def diag(self) -> dict[str, Any]:
        """Return the destination for the diagnostics."""
        return {
            "id": self.id,
            "name": self.name,
            "room": {self.room.id: self.room.name} if self.room else None,
            "actions": {k: v.diag() for k, v in self._actions.items()},
            "covers": {k: v.diag() for k, v in self._covers.items()},
            "animationType": self.animationType.name,
            "drivingCause": self.drivingCause.name,
            "available": self.available,
            "unknownProducts": self._unknownProducts,
            "heartbeatError": self._heartbeatError,
            "blocking": self._blocking,
            "status": self._status,
            "stats": self._stats.as_dict(),
        }
