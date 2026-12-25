"""A scene of the gateway."""

from typing import TYPE_CHECKING, Any

from .names import first_name, usable_name
from .room import Room
from .travel import TravelSettings

if TYPE_CHECKING:
    from .webcontrol import WebControlPro

__all__ = [
    "SCENES",
    "SETTLE_AFTER_SCENE",
    "Scene",
]

# The hub does not tell which destinations a scene moves or for how long, so
# the status is requested after the delay of a drive of unknown duration.
SETTLE_AFTER_SCENE = TravelSettings().settle_unknown_travel
# Stands for the destination in the movements of a scene, no real id is negative.
SCENES = -1


class Scene:
    """A scene that the gateway can execute."""

    def __init__(
        self, control: WebControlPro, id: int, names: object = None, **kwargs: Any
    ) -> None:
        self._control = control
        self._id = int(id)
        self._name = usable_name(first_name(names)) or f"Scene {self._id}"

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<Scene {self.id}: {self}>"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Scene) and self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    @property
    def host(self) -> str:
        """Return the host of the gateway."""
        return self._control.host

    @property
    def id(self) -> int:
        """Return the id of the scene."""
        return self._id

    @property
    def name(self) -> str:
        """Return the name of the scene."""
        return self._name

    @property
    def room(self) -> Room | None:
        """Return the room of the scene, if it belongs to one."""
        for room in self._control.rooms.values():
            if self._id in room._scene_ids:
                return room
        return None

    async def __call__(self, **kwargs: Any) -> Any:
        """Execute the scene and return the answer of the gateway."""
        return await self._control._sceneActions(self._id, **kwargs)

    async def execute(self) -> float:
        """Execute the scene.

        Returns the delay in seconds until the status of every destination
        should be requested. A scene that the hub rejects raises a
        WebControlProError.
        """
        await self._control._sceneActions(self._id)
        self._control._start_movement(SCENES, self._id, SETTLE_AFTER_SCENE)
        return SETTLE_AFTER_SCENE

    def diag(self) -> dict[str, Any]:
        """Return the scene for the diagnostics."""
        return {
            "id": self.id,
            "name": self.name,
            "room": {self.room.id: self.room.name} if self.room else None,
        }
