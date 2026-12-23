"""Mock gateway for tests: a fake aiohttp session that replays queued answers."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.destination import Destination
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY
from pywmswebcontrolpro.store import SETTINGS_FILE, STATE_FILE
from pywmswebcontrolpro.webcontrol import WebControlPro

DEST_ID = 7
ACTION_ID = 1
SECOND_ACTION_ID = 2

CONFIG = {
    "destinations": [
        {
            "id": DEST_ID,
            "names": ["Shutter"],
            "animationType": 2,
            "actions": [
                {
                    "id": ACTION_ID,
                    "actionType": WMS_WebControl_pro_API_actionType.Percentage,
                    "actionDescription": (
                        WMS_WebControl_pro_API_actionDescription.RollerShutterBlindDrive
                    ),
                },
                {
                    "id": SECOND_ACTION_ID,
                    "actionType": WMS_WebControl_pro_API_actionType.Percentage,
                    "actionDescription": (
                        WMS_WebControl_pro_API_actionDescription.ValanceDrive
                    ),
                },
            ],
        }
    ],
    "rooms": [],
    "scenes": [],
}


def status_ok(percentage: int = 40) -> dict[str, Any]:
    """Return a status answer with a value for the test action."""
    return {
        "details": [
            {
                "destinationId": DEST_ID,
                "data": {
                    "drivingCause": 0,
                    "productData": [
                        {"actionId": ACTION_ID, "value": {"percentage": percentage}}
                    ],
                },
            }
        ]
    }


STATUS_BUSY = {"errors": [ERROR_RADIO_BUSY]}
STATUS_EMPTY: dict[str, Any] = {}
STATUS_NO_DETAILS = {"details": []}


def stored_settings(persist: Path, dest_id: int = DEST_ID) -> Any:
    """Return the settings in the file of a destination by action."""
    return json.loads((persist / str(dest_id) / SETTINGS_FILE).read_text())["actions"]


def stored_state(persist: Path, dest_id: int = DEST_ID) -> Any:
    """Return the states in the file of a destination by action."""
    return json.loads((persist / str(dest_id) / STATE_FILE).read_text())["actions"]


class FakeResponse:
    """Response of the fake gateway."""

    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        """Accept every answer, the fake gateway has no HTTP status."""

    async def json(self) -> Any:
        """Return the queued payload or fail like a body that is no JSON."""
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class BadBody:
    """Answer whose body cannot be read as JSON."""

    def __init__(self, error: Exception) -> None:
        self.error = error


class FakeRequest:
    """Async context manager returned by the fake session."""

    def __init__(
        self,
        answer: Any,
        delay: float = 0,
        gateway: FakeGateway | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self._answer = answer
        self._gate = gate
        self._delay = delay
        self._gateway = gateway

    async def __aenter__(self) -> FakeResponse:
        if self._gateway is not None:
            self._gateway.in_flight += 1
            self._gateway.received.set()
            self._gateway.most_in_flight = max(
                self._gateway.most_in_flight, self._gateway.in_flight
            )
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._gate is not None:
            await self._gate.wait()
        if isinstance(self._answer, Exception):
            raise self._answer
        if isinstance(self._answer, BadBody):
            return FakeResponse(self._answer.error)
        return FakeResponse(self._answer)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._gateway is not None:
            self._gateway.in_flight -= 1


class FakeGateway:
    """Fake session that answers getStatus from a queue and records requests."""

    def __init__(self) -> None:
        self.status_answers: list[Any] = []
        self.requests: list[dict[str, Any]] = []
        self.config: Any = CONFIG
        self.command_answer: Any = {"status": 0}
        # Seconds the gateway takes to answer a command or a status request.
        self.command_delay = 0.0
        self.status_delay = 0.0
        # A command is answered only once the event is set.
        self.command_gate: asyncio.Event | None = None
        # The same for a status request.
        self.status_gate: asyncio.Event | None = None
        # Requests the gateway works on at the same time, and the most of them.
        self.in_flight = 0
        self.most_in_flight = 0
        # Set when the gateway gets a command or a status request.
        self.received = asyncio.Event()

    def post(self, url: str, json: dict[str, Any], timeout: int) -> FakeRequest:
        """Answer one request of the library."""
        self.requests.append(json)
        if json["command"] == "getConfiguration":
            return FakeRequest(self.config)
        if json["command"] == "getStatus":
            return FakeRequest(
                self.status_answers.pop(0), self.status_delay, self, self.status_gate
            )
        return FakeRequest(
            self.command_answer, self.command_delay, self, self.command_gate
        )

    @property
    def status_requests(self) -> int:
        """Return the number of getStatus requests sent so far."""
        return sum(r["command"] == "getStatus" for r in self.requests)


@pytest.fixture
def gateway() -> FakeGateway:
    """Return a fake gateway."""
    return FakeGateway()


@pytest.fixture
def make_control(gateway: FakeGateway) -> Callable[..., WebControlPro]:
    """Return a factory for a client connected to the fake gateway."""

    def factory(**kwargs: Any) -> WebControlPro:
        kwargs.setdefault("retry_delay", 0)
        kwargs.setdefault("request_spacing", 0)
        kwargs.setdefault("command_spacing", 0)
        return WebControlPro("gateway", gateway, **kwargs)  # type: ignore[arg-type]  # fake session

    return factory


@pytest.fixture
async def dest(make_control: Callable[..., WebControlPro]) -> Destination:
    """Return the test destination."""
    control = make_control()
    await control.refresh()
    return control.dests[DEST_ID]
