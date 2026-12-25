"""Mock gateway for tests: a fake aiohttp session that replays queued answers."""

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp import ClientError, ClientResponseError

from pywmswebcontrolpro.const import (
    WMS_WebControl_pro_API_actionDescription,
    WMS_WebControl_pro_API_actionType,
)
from pywmswebcontrolpro.destination import Destination
from pywmswebcontrolpro.refresh import ERROR_RADIO_BUSY
from pywmswebcontrolpro.store import SETTINGS_FILE, STATE_FILE
from pywmswebcontrolpro.web_interface import _masked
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

    @property
    def content(self) -> FakeResponse:
        """Return the reader of the body."""
        return self

    async def iter_any(self) -> AsyncIterator[bytes]:
        """Return the body in small parts."""
        for at in range(0, len(self._payload), 1000):
            yield self._payload[at : at + 1000]

    async def read(self) -> bytes:
        """Return the body of an answer of the web interface."""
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


@dataclass
class WebBody:
    """Body that the web interface sends instead of its answer."""

    body: bytes


HUB_SERIAL = 77
WEB_MASK = bytes(range(3, 250, 7)) * 5


def web_answer(asked: dict[str, Any], answer: bytes | int) -> bytes:
    """Return the answer of the web interface, data or a status code."""
    body: dict[str, Any] = {"status": answer}
    if isinstance(answer, bytes):
        data = base64.b64encode(answer).decode()
        body = {"status": 0, "response": {**asked, "data": data}}
    return json.dumps(body).encode()


def mask_script(mask: bytes) -> bytes:
    """Return a script of the web page with a mask and other lists of numbers."""
    other = b"d([" + b",".join([b"7"] * 80) + b"]);e([" + b",".join([b"999"] * 99)
    return (
        other + b"]);f=new Uint8Array(" + str([*mask]).replace(" ", "").encode() + b")"
    )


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
        # Status bytes of the drives over the web interface, a status code, or a
        # body or an error that takes the place of the answer. Without one the
        # web interface does not work.
        self.web_answers: list[bytes | int | WebBody | Exception] = []
        # The messages to the web interface, and its tables by block.
        self.web_requests: list[dict[str, Any]] = []
        self.web_tables: dict[int, bytes] = {}
        self.web_info: Any = {"response": {"serialNumber": HUB_SERIAL}}
        # The mask in use, and the files of the web page by path.
        self.web_mask = WEB_MASK
        self.web_files: dict[str, bytes | Exception] = {
            "": b'<script src="a.js"></script><script src="b.js" defer></script>',
            "a.js": b"var a=[1,2,3]",
            "b.js": mask_script(WEB_MASK),
        }
        self.web_downloads: list[str] = []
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

    def request(
        self,
        method: str,
        url: str,
        timeout: Any,
        data: bytes | None = None,
        headers: Any = None,
    ) -> FakeRequest:
        """Answer one request to the web interface or for a file of the web page."""
        path = url.removeprefix("http://gateway/")
        if path in self.web_files:
            self.web_downloads.append(path)
            return FakeRequest(self.web_files[path])
        if path == "info":
            return self._web_answer(json.dumps(self.web_info).encode())
        assert data is not None
        try:
            message = json.loads(_masked(data, self.web_mask))
        except ValueError:
            return FakeRequest(ClientResponseError(Mock(), (), status=400))
        self.web_requests.append(message)
        asked = message["parameters"]
        if asked["eui"] == HUB_SERIAL:
            table = self.web_tables[asked["block"]]
            part = table[asked["address"] :][: asked["length"]]
            return self._web_answer(web_answer(asked, part))
        answer = self.web_answers.pop(0) if self.web_answers else ClientError()
        if isinstance(answer, WebBody):
            return self._web_answer(answer.body)
        if isinstance(answer, Exception):
            return FakeRequest(answer)
        return self._web_answer(web_answer(asked, answer))

    def _web_answer(self, body: bytes) -> FakeRequest:
        return FakeRequest(_masked(body, self.web_mask), 0, self)

    @property
    def web_status_requests(self) -> list[int]:
        """Return the serial numbers of the drives asked over the web interface."""
        asked = [message["parameters"] for message in self.web_requests]
        return [a["eui"] for a in asked if a["eui"] != HUB_SERIAL]

    @property
    def status_requests(self) -> int:
        """Return the number of getStatus requests sent so far."""
        return sum(r["command"] == "getStatus" for r in self.requests)


@pytest.fixture
def gateway() -> FakeGateway:
    """Return a fake gateway."""
    return FakeGateway()


@pytest.fixture
def make_control(
    gateway: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., WebControlPro]:
    """Return a factory for a client connected to the fake gateway."""
    monkeypatch.setattr("pywmswebcontrolpro.web_interface.WEB_INTERFACE_SPACING", 0)

    def factory(**kwargs: Any) -> WebControlPro:
        kwargs.setdefault("retry_delay", 0)
        kwargs.setdefault("request_spacing", 0)
        kwargs.setdefault("command_spacing", 0)
        kwargs.setdefault("web_interface_fallback", True)
        return WebControlPro("gateway", gateway, **kwargs)  # type: ignore[arg-type]  # fake session

    return factory


@pytest.fixture
async def dest(make_control: Callable[..., WebControlPro]) -> Destination:
    """Return the test destination."""
    control = make_control()
    await control.refresh()
    return control.dests[DEST_ID]
