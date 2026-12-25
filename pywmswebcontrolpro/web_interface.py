"""Status and limits of slats over the interface of the web page of the gateway.

The web page in the gateway does not use the local API but /postMessage. In
measurements it got a status where the API answered radio busy most of the
time: 39 of 40 requests against 21 of 40, for the drives behind another device
in the radio mesh 19 of 20 against 1 of 20. The interface is not documented
and may change with every firmware, so it is only a fallback and only reads.

Every body is JSON that is combined with a mask by exclusive or, a request
without it is answered with HTTP 400. The mask is a list of numbers in a script
of the web page. It is read from there and stored, and read again when it does
not fit any more, so a firmware with another mask keeps working.
"""

import asyncio
import base64
import binascii
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from itertools import cycle
from typing import TYPE_CHECKING, Any, Literal

from aiohttp import ClientError, ClientResponseError, ClientTimeout

from .const import WMS_WebControl_pro_API_actionDescription
from .exceptions import WebControlProError
from .names import first_name
from .settings import ROTATION_LIMIT_REPORTED_BY_BUG

if TYPE_CHECKING:
    from .webcontrol import WebControlPro

__all__ = [
    "MAX_FAILURES",
    "WEB_INTERFACE_SPACING",
    "WebInterface",
    "WebStatus",
]

# A request right after the radio busy answer fails (error 65545 or no answer),
# after half a second and more it worked in live tests.
WEB_INTERFACE_SPACING = 1.5

# Failures in a row before a problem is reported, a single one can be chance.
MAX_FAILURES = 3

# The gateway gives up on a drive after 7 seconds, the page waits 9 seconds.
_TIMEOUT = 9
_CONTENT_TYPE = "application/octet-stream"

# The scripts have 11 MB, the gateway took 23 seconds for them. It answered
# other requests as fast as before meanwhile.
_SCRIPT_TIMEOUT = ClientTimeout(total=180, sock_read=20)
_SCRIPT = re.compile(r'<script[^>]*\ssrc="/?([^":]+)"')
# Lists of numbers that can be the mask, only the right one decodes an answer.
_MASK = re.compile(rb"\[(\d{1,3}(?:,\d{1,3}){15,})\]")
_SCAN_SIZE = 256 * 1024
# Longer than the text of a mask, which can lie across two parts.
_SCAN_OVERLAP = 32 * 1024

# Answers that reject the request itself: invalid JSON, parsing failed, invalid
# parameter, unknown action, invalid parameter or block, not supported. Other
# codes tell about the radio, for example 65544 for a drive that is silent.
_REJECTED = frozenset({1, 2, 3, 4, 65548, 65549, 65559})

_STATUS_BLOCK = 1
_STATUS_LENGTH = 7
# Position and rotation without a value.
_NO_VALUE = 255
_ROTATION_OFFSET = 127

# Tables of the gateway: the devices with their serial numbers and rotation
# limits, which are right here unlike those of the API, and the
# channels, which are the destinations of the API in the same order.
_DEVICE_BLOCK = 42
_DEVICE_SIZE = 64
_DEVICE_COUNT = 200
_DEVICE_ROTATION_MIN = 19
_DEVICE_ROTATION_MAX = 20
_CHANNEL_BLOCK = 50
_CHANNEL_SIZE = 188
_CHANNEL_COUNT = 300
# Channels in one request, all of them are too long for one answer.
_CHANNEL_CHUNK = 100
_CHANNEL_DEVICES = slice(0, 25)
_CHANNEL_NAME = slice(28, 68)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class WebStatus:
    """Measured values of a slat drive, None for a value it does not know."""

    percentage: float | None
    rotation: int | None


@dataclass(frozen=True)
class _Drive:
    """The first device of a destination in the tables of the gateway."""

    serial: int
    # Minimum and maximum in degrees, None if the gateway stores no real range.
    rotation_range: tuple[int, int] | None


class _RequestFailedError(Exception):
    """The web interface rejected a request or its answer is not understood."""


def _masked(data: bytes, mask: bytes) -> bytes:
    """Add or remove the mask of a body."""
    return bytes(a ^ b for a, b in zip(data, cycle(mask), strict=False))


def _decoded(body: bytes, mask: bytes) -> dict[str, Any] | None:
    """Return the message in a masked body, None if the mask does not fit."""
    try:
        message = json.loads(_masked(body, mask))
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


class WebInterface:
    """Read-only client of the interface of the web page of one gateway."""

    def __init__(self, control: WebControlPro) -> None:
        """Create a client that takes turns with the requests of the API."""
        self._control = control
        # First drive of each destination, once read.
        self._drives: dict[int, _Drive] = {}
        self._mask = b""
        # Several destinations that need the mask read it only once.
        self._mask_lock = asyncio.Lock()
        # Web page and answer for which no script had a mask.
        self._searched: tuple[str, bytes] | None = None
        self._failures = 0
        self._last_failure: str | None = None

    @property
    def problem(self) -> str | None:
        """Return the last failure once the interface failed repeatedly."""
        return self._last_failure if self._failures >= MAX_FAILURES else None

    def forget_drives(self) -> None:
        """Read the tables of the gateway again with the next status."""
        self._drives = {}

    async def prepare(self) -> bool:
        """Read the mask if none is stored that fits, and the rotation limits.

        Returns True if both worked. A failure is not counted, the next status
        tries it again.
        """
        try:
            await self._update_mask()
            await self._look_up_drives()
        except (_RequestFailedError, WebControlProError) as err:
            _LOGGER.debug("Web interface of %s: %s", self._control.host, err)
            return False
        return True

    async def status(
        self,
        dest_id: int,
        sending: Callable[[], None],
        skip: Callable[[], bool],
    ) -> tuple[WebStatus, float] | None:
        """Return the status of a slat drive and the answer time in seconds.

        A destination with several drives gets the status of the first one,
        like on the web page. None without a status or if skip returned True
        before the request was sent.
        """
        try:
            if not self._mask:
                await self._update_mask()
            used = self._mask
            try:
                answer = await self._ask(dest_id, sending, skip)
            except _RequestFailedError:
                await self._update_mask()
                if self._mask == used:
                    raise
                answer = await self._ask(dest_id, sending, skip)
        except _RequestFailedError as err:
            self._failed(str(err))
            return None
        except (WebControlProError, KeyError) as err:
            # The configuration of the API was not readable or has changed.
            _LOGGER.debug("No drive known for destination %s: %r", dest_id, err)
            return None
        if answer is None:
            return None
        if self.problem:
            _LOGGER.warning("The web interface of %s works again", self._control.host)
        self._failures = 0
        status, duration = answer
        if status is None:
            # The drive may have been replaced, so its serial number is read again.
            self.forget_drives()
            return None
        return status, duration

    async def _ask(
        self,
        dest_id: int,
        sending: Callable[[], None],
        skip: Callable[[], bool],
    ) -> tuple[WebStatus | None, float] | None:
        """Request the status once, see status."""
        if dest_id not in self._drives:
            await self._look_up_drives()
        serial = self._drives[dest_id].serial

        async def send() -> WebStatus | None:
            data = await self._read(serial, _STATUS_BLOCK, _STATUS_LENGTH)
            return None if data is None else _status(data)

        return await self._control._web_in_turn(
            send, dest_id, WEB_INTERFACE_SPACING, sending, skip
        )

    async def _update_mask(self) -> None:
        """Read the mask from the web page unless the known one still fits."""
        async with self._mask_lock:
            if not self._mask:
                self._mask = await self._control._store.load_web_key()
            sample = await self._read_info()
            if self._mask and _decoded(sample, self._mask) is not None:
                return
            _LOGGER.debug("Reading the mask of %s", self._control.host)
            self._mask = await self._find_mask(sample)
            await self._control._store.save_web_key(self._mask)

    async def _find_mask(self, sample: bytes) -> bytes:
        """Return the mask in the scripts of the web page that decodes a sample.

        The scripts are read without _common_lock, commands do not wait.
        """
        page = b"".join([part async for part in self._download("")]).decode(
            errors="replace"
        )
        if self._searched != (page, sample):
            for script in _SCRIPT.findall(page):
                text = b""
                async for part in self._download(script):
                    text = text[-_SCAN_OVERLAP:] + part
                    for numbers in _MASK.findall(text):
                        values = [int(number) for number in numbers.split(b",")]
                        if max(values) > 255:
                            continue
                        mask = bytes(values)
                        if _decoded(sample, mask) is not None:
                            return mask
            # The same scripts are not read again with every request.
            self._searched = (page, sample)
        raise _RequestFailedError("No fitting key found in the web page")

    async def _download(self, path: str) -> AsyncIterator[bytes]:
        """Return a file of the web page in parts."""
        try:
            async with self._control._session.request(
                "GET", f"http://{self._control.host}/{path}", timeout=_SCRIPT_TIMEOUT
            ) as response:
                response.raise_for_status()
                part = b""
                async for data in response.content.iter_any():
                    part += data
                    if len(part) >= _SCAN_SIZE:
                        yield part
                        part = b""
                yield part
        except (ClientError, TimeoutError) as err:
            raise _RequestFailedError(f"Web page not readable: {_reason(err)}") from err

    def diag(self) -> dict[str, Any]:
        """Return the state for the diagnostics."""
        return {
            "problem": self.problem,
            "failures": self._failures,
            "last_failure": self._last_failure,
            "destinations": sorted(self._drives),
        }

    def _failed(self, reason: str) -> None:
        _LOGGER.debug("Web interface of %s: %s", self._control.host, reason)
        self._failures += 1
        self._last_failure = reason
        self.forget_drives()
        if self._failures == MAX_FAILURES:
            _LOGGER.warning(
                "The web interface of %s does not work any more: %s",
                self._control.host,
                reason,
            )

    async def _look_up_drives(self) -> None:
        """Read the drives and store their rotation limits.

        The limits replace the ones that were set or learned before.
        """
        drives = await self._read_drives()
        self._drives = drives
        rotate = WMS_WebControl_pro_API_actionDescription.SlatRotate
        for dest_id, dest in list(self._control.dests.items()):
            drive = drives.get(dest_id)
            if drive and drive.rotation_range and dest.hasAction(rotate):
                minimum, maximum = drive.rotation_range
                await dest.action(rotate).set_rotation_range(
                    minimum=minimum, maximum=maximum
                )

    async def _read_drives(self) -> dict[int, _Drive]:
        """Return the first drive of each destination.

        The gateway answers these requests itself without the radio.
        """
        config = await self._control._getConfiguration()
        try:
            dests = [
                (int(dest["id"]), first_name(dest["names"]))
                for dest in config["destinations"]
            ]
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Unexpected configuration: %r", err)
            return {}
        info = self._decode(await self._read_info(), "/info")
        try:
            hub = int(info["response"]["serialNumber"])
        except (KeyError, TypeError, ValueError) as err:
            raise _RequestFailedError(f"Unexpected answer to info: {err!r}") from err
        devices = await self._read_table(
            hub, _DEVICE_BLOCK, 0, _DEVICE_COUNT * _DEVICE_SIZE
        )
        channels: list[bytes] = []
        for first in range(0, _CHANNEL_COUNT, _CHANNEL_CHUNK):
            table = await self._read_table(
                hub,
                _CHANNEL_BLOCK,
                first * _CHANNEL_SIZE,
                _CHANNEL_CHUNK * _CHANNEL_SIZE,
            )
            channels += [
                table[at : at + _CHANNEL_SIZE]
                for at in range(0, len(table), _CHANNEL_SIZE)
                if any(table[at : at + _CHANNEL_SIZE][_CHANNEL_DEVICES])
            ]
            if len(channels) >= len(dests):
                break
        names = [_text(channel[_CHANNEL_NAME]) for channel in channels]
        if names != [name for _, name in dests]:
            raise _RequestFailedError(
                f"The {len(names)} channels do not match the {len(dests)} destinations"
            )
        return {
            dest_id: _drive(devices, channel)
            for (dest_id, _), channel in zip(dests, channels, strict=True)
        }

    async def _read_table(
        self, eui: int, block: int, address: int, length: int
    ) -> bytes:
        async with self._control._common_lock:
            data = await self._read(eui, block, length, address)
        if data is None:
            raise _RequestFailedError(f"No data for block {block} of the gateway")
        return data

    async def _read(
        self, eui: int, block: int, length: int, address: int = 0
    ) -> bytes | None:
        """Read a block of a device, the caller holds _common_lock.

        None if the device did not answer or the radio was busy.
        """
        message: Mapping[str, Any] = {
            "action": "mb8Read",
            "parameters": {
                "address": address,
                "block": block,
                "eui": eui,
                "length": length,
            },
            "changeIds": [],
        }
        _LOGGER.debug("Request to %s: %s", self._control.host, message)
        path = "/postMessage"
        body = _masked(json.dumps(message).encode(), self._mask)
        answer = self._decode(await self._request("POST", path, body), path)
        code = answer.get("status")
        if not isinstance(code, int) or code in _REJECTED:
            raise _RequestFailedError(f"Request rejected with status {code!r}")
        if code != 0:
            _LOGGER.debug("No data for block %s, status %s", block, code)
            return None
        try:
            response = answer["response"]
            data = base64.b64decode(response["data"], validate=True)
            expected = response["eui"] == eui and response["block"] == block
        except (KeyError, TypeError, binascii.Error) as err:
            raise _RequestFailedError(f"Unexpected answer: {err!r}") from err
        if not expected or len(data) != length:
            raise _RequestFailedError("Unexpected answer: wrong device or length")
        return data

    async def _read_info(self) -> bytes:
        """Return the masked information about the gateway."""
        async with self._control._common_lock:
            return await self._request("GET", "/info")

    async def _request(
        self, method: Literal["GET", "POST"], path: str, data: bytes | None = None
    ) -> bytes:
        """Send one request, the caller holds _common_lock."""
        try:
            async with self._control._session.request(
                method,
                f"http://{self._control.host}{path}",
                data=data,
                headers={"Accept": _CONTENT_TYPE, "Content-Type": _CONTENT_TYPE},
                timeout=ClientTimeout(total=_TIMEOUT),
            ) as response:
                response.raise_for_status()
                body: bytes = await response.read()
        except (ClientError, TimeoutError) as err:
            raise _RequestFailedError(
                f"Request to {path} failed: {_reason(err)}"
            ) from err
        return body

    def _decode(self, body: bytes, path: str) -> dict[str, Any]:
        if (message := _decoded(body, self._mask)) is None:
            raise _RequestFailedError(f"Answer to {path} is not readable")
        return message


def _reason(err: Exception) -> str:
    """Return the kind of an error, its text can contain the host."""
    if isinstance(err, ClientResponseError):
        return f"HTTP status {err.status}"
    return type(err).__name__


def _status(data: bytes) -> WebStatus:
    position, rotation = data[0], data[1]
    return WebStatus(
        percentage=None if position == _NO_VALUE else position / 2,
        rotation=None if rotation == _NO_VALUE else rotation - _ROTATION_OFFSET,
    )


def _text(data: bytes) -> str:
    return data.split(b"\0", 1)[0].decode("latin-1")


def _drive(devices: bytes, channel: bytes) -> _Drive:
    """Return the first device of a channel."""
    # One bit for each device, the lowest one first.
    members = int.from_bytes(channel[_CHANNEL_DEVICES], "little")
    at = ((members & -members).bit_length() - 1) * _DEVICE_SIZE
    device = devices[at : at + _DEVICE_SIZE]
    return _Drive(int.from_bytes(device[:4], "little"), _rotation_range(device))


def _rotation_range(device: bytes) -> tuple[int, int] | None:
    """Return the rotation limits of a device, None if they are no real range."""
    raw = device[_DEVICE_ROTATION_MIN], device[_DEVICE_ROTATION_MAX]
    minimum, maximum = (value - _ROTATION_OFFSET for value in raw)
    if _NO_VALUE in raw or minimum >= maximum:
        return None
    # The whole range of the byte is what the API reports by mistake.
    if maximum - minimum == 2 * ROTATION_LIMIT_REPORTED_BY_BUG:
        return None
    return minimum, maximum
