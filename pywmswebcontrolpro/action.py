"""An action of a destination with its stored settings."""

import math
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import asdict, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from .const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
    WMS_WebControl_pro_API_responseType,
)
from .settings import (
    MAX_VALUE,
    MIN_VALUE,
    ActionSettings,
    RotationLimits,
    TravelDirection,
)

if TYPE_CHECKING:
    from .destination import Destination
    from .webcontrol import WebControlPro

__all__ = [
    "Action",
    "ActionList",
]

# Called right before a command of a facade goes to the hub, from then on a
# cancelled caller no longer stops it.
ON_SEND: ContextVar[Callable[[], None] | None] = ContextVar("on_send", default=None)


class ActionList(list[dict[str, Any]]):
    """Actions that are sent to the gateway with one request."""

    def __init__(self, control: WebControlPro) -> None:
        """Create an empty list for the given client."""
        super().__init__()
        self._control = control

    async def __call__(
        self,
        responseType: WMS_WebControl_pro_API_responseType = (
            WMS_WebControl_pro_API_responseType.Instant
        ),
    ) -> Any:
        """Send all actions and return the answer of the gateway."""
        if len(self) == 0:
            raise ValueError("ActionList is empty")
        return await self._control._action(
            actions=self,
            responseType=responseType,
        )


class Action:
    """One function of a destination, for example moving an awning."""

    def __init__(
        self,
        dest: Destination,
        id: int,
        actionType: int,
        actionDescription: int,
        **kwargs: Any,
    ) -> None:
        """Create the action from the configuration of the gateway."""
        self._dest = dest
        self._id = int(id)
        self._store = dest._control._store
        self._actionType = WMS_WebControl_pro_API_actionType(actionType)
        self._actionDescription = WMS_WebControl_pro_API_actionDescription(
            actionDescription
        )
        self._attrs = kwargs
        self._params: dict[str, Any] = {}
        stored = self._store.settings(dest.id, self._id)
        overwrites = stored.get("overwrites")
        self._limits = RotationLimits(
            (kwargs.get(MIN_VALUE), kwargs.get(MAX_VALUE)),
            overwrites if isinstance(overwrites, dict) else None,
            workaround=self._actionType is WMS_WebControl_pro_API_actionType.Rotation,
        )
        self._settings = ActionSettings.from_dict(stored.get("settings"))

    def __str__(self) -> str:
        return self.actionDescription.name

    def __repr__(self) -> str:
        return f"<Action {self.id}: {self} ({self.actionType.name})>"

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Action)
            and self._dest == other._dest
            and self.id == other.id
        )

    def __hash__(self) -> int:
        return hash((self._dest.id, self.id))

    # --- Properties ---

    @property
    def host(self) -> str:
        """Return the host of the gateway."""
        return self._dest.host

    @property
    def id(self) -> int:
        """Return the id of the action."""
        return self._id

    @property
    def actionType(self) -> WMS_WebControl_pro_API_actionType:
        """Return the kind of value or command of the action."""
        return self._actionType

    @property
    def actionDescription(self) -> WMS_WebControl_pro_API_actionDescription:
        """Return the function of the action."""
        return self._actionDescription

    @property
    def config(self) -> Mapping[str, Any]:
        """Return the configuration of the hub without id, type and description.

        For example the limits minValue and maxValue as the hub reports them.
        """
        return MappingProxyType(self._attrs)

    @property
    def values(self) -> Mapping[str, Any]:
        """Return the values of the last status or of a later accepted command.

        Only the commands of SlatRotation, Light and Load take their values over.
        The commands of a Cover leave them unchanged, its Cover.model has the
        percentage and rotation to show. Empty until a status or one of those
        commands set them, for example percentage, rotation or onOffState.
        """
        return MappingProxyType(self._params)

    # --- Private methods ---

    def _update_limits(self, config: Mapping[str, Any]) -> None:
        """Take over the limits of a new configuration, only if they are a range."""
        limits = (config.get(MIN_VALUE), config.get(MAX_VALUE))
        if not RotationLimits.is_range(limits):
            return
        self._attrs[MIN_VALUE], self._attrs[MAX_VALUE] = limits
        self._limits.update_reported(limits)

    def _update_params(self, value: dict[str, Any]) -> None:
        self._params.update(value)
        if self._actionType is WMS_WebControl_pro_API_actionType.Rotation:
            self._limits.learn(value.get("rotation"))

    def _assume(self, values: dict[str, Any]) -> None:
        """Take over the values of an accepted command until a status tells others."""
        self._params.update(values)

    def _publish(self) -> None:
        """Hand the data that differs from the defaults to the store."""
        settings: dict[str, Any] = {}
        if overwrites := self._limits.overwrites:
            settings["overwrites"] = dict(overwrites)
        if changed := self._settings.changed():
            settings["settings"] = changed
        self._store.set_settings(self._dest.id, self._id, settings)

    # --- Public methods ---

    @property
    def settings(self) -> ActionSettings:
        """Return the settings of this action."""
        return self._settings

    async def set_travel_time(self, direction: TravelDirection, seconds: float) -> None:
        """Store the travel time of a full drive in seconds, 0 means unknown."""
        if not (math.isfinite(seconds) and seconds >= 0):
            raise ValueError(f"Travel time must be a number >= 0: {seconds}")
        self._settings = replace(
            self._settings, **{f"travel_time_{direction.value}": float(seconds)}
        )
        await self.sync()

    async def set_turn_time(self, direction: TravelDirection, seconds: float) -> None:
        """Store the time of the slats over the whole rotation range in seconds.

        OPEN is the turn to the minimum rotation, CLOSE the turn to the
        maximum. 0 turns the slats at once in the movement model.
        """
        if not (math.isfinite(seconds) and seconds >= 0):
            raise ValueError(f"Turn time must be a number >= 0: {seconds}")
        self._settings = replace(
            self._settings, **{f"turn_time_{direction.value}": float(seconds)}
        )
        await self.sync()

    @property
    def reported_rotation_range(self) -> tuple[Any, Any]:
        """Return the rotation limits as the hub reports them."""
        return self._limits.reported

    @property
    def rotation_range(self) -> tuple[float, float]:
        """Return the rotation limits in use, minimum and maximum, see RotationLimits.

        Only a rotation action has the workaround for the firmware bug and
        learns limits from measured rotations.
        """
        return self._limits.range

    async def set_rotation_range(
        self, *, minimum: float | None = None, maximum: float | None = None
    ) -> None:
        """Overwrite one or both rotation limits and store them.

        Raises ValueError for a limit that is no finite number.
        """
        self._limits.set(minimum=minimum, maximum=maximum)
        await self.sync()

    async def reset_rotation_range(self) -> None:
        """Remove the overwritten rotation limits and store that."""
        self._limits.reset()
        await self.sync()

    @property
    def open_rotation(self) -> int:
        """Return the rotation of open slats, closest to 0 within the limits in use."""
        return self._limits.open_rotation

    @property
    def closed_rotations(self) -> list[int]:
        """Return the rotations of closed slats with the limits in use.

        See closed_rotations in travel.py, the first is the one to close to.
        """
        return self._limits.closed_rotations

    async def sync(self) -> None:
        """Store changes of overwrites and settings.

        The setters of this action do it themselves, Destination.refresh does
        it after a status that it took over.
        """
        self._publish()
        await self._store.flush()

    def prep(self, **kwargs: Any) -> ActionList:
        """Return an action list with this action and the given parameters."""
        actionList = ActionList(self._dest._control)
        actionList.append(
            {
                "destinationId": self._dest.id,
                "actionId": self.id,
                "parameters": kwargs,
            }
        )
        return actionList

    async def __call__(
        self,
        responseType: WMS_WebControl_pro_API_responseType = (
            WMS_WebControl_pro_API_responseType.Instant
        ),
        **kwargs: Any,
    ) -> Any:
        """Send the action with the given parameters to the gateway."""
        return await self._dest._control._action(
            actions=self.prep(**kwargs),
            responseType=responseType,
        )

    def diag(self) -> dict[str, Any]:
        """Return the action for the diagnostics."""
        return {
            "id": self.id,
            "actionType": self.actionType.name,
            "actionDescription": self.actionDescription.name,
            "attrs": self._attrs,
            "params": self._params,
            "overwrites": dict(self._limits.overwrites),
            "defaults": dict(self._limits.default),
            "settings": asdict(self._settings),
        }
