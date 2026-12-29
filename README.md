# pywmswebcontrolpro

Python library for the Warema WMS WebControl pro API. It is the companion library of the
Home Assistant integration [`wms_webcontrol_pro`](https://github.com/zomtec/ha_wms_webcontrol_pro).

Reference: https://media.warema.com/dokumente/anleitungen-handbuecher/966664/warema_2064534_alhb_de_v0.pdf

## Origin and license

This project is a fork of [`pywmspro`](https://github.com/mback2k/pywmspro) by
Marc Hoersken, licensed under the Apache License 2.0. The full history of the original
is kept in this repository. All files changed since the fork are changed by this
project's contributors; see the git history for details. The license text is in
`LICENSE` and applies to this repository unchanged.

## Example usage

```python
import asyncio

from aiohttp import ClientSession

from pywmswebcontrolpro import WMS_WebControl_pro_API_actionDescription, WebControlPro


async def main() -> None:
    async with ClientSession() as session:
        hub = WebControlPro("webcontrol", session, persist="wms-data")
        print("Ping:", await hub.ping())
        await hub.refresh()

        for dest in hub.dests.values():
            outcome = await dest.refresh()
            print(dest.room, dest, dest.animationType.name, outcome.result.value)

        blind = hub.dest("Blind").cover(
            WMS_WebControl_pro_API_actionDescription.SlatDrive
        )
        delay = await blind.move(50, rotation=0)
        print("Check the blind in", delay, "seconds")

        await hub.dest("Light").light().turn_on()

        for scene in hub.scenes.values():
            print(scene.room, scene)


asyncio.run(main())
```

`WebControlPro.diag()` returns everything the client knows, for example for a bug report.

## Public API and stability

The package exports what an application needs, `from pywmswebcontrolpro import ...`:

- The client and the configuration: `WebControlPro`, `ConfigChanges`, `Destination`,
  `Room`, `Scene`, `Action` and the enumerations of the hub
  (`WMS_WebControl_pro_API_actionDescription`, `..._actionType`, `..._animationType`,
  `..._drivingCause`).
- The facades that send commands and keep the state of a device: `Cover` (with its
  `CoverModel`), `Light`, `Load` and `SlatRotation`.
- Results and settings: `RefreshOutcome`, `RefreshResult`, `RefreshCause`,
  `RefreshStats`, `Measurement`, `PositionSource`, `TravelSettings`, `ActionSettings`,
  `TravelDirection` and `RotationLimits`.
- The errors (`WebControlProError` and its subclasses) and the helpers for the values of
  the hub: `clamp_percent`, `valid_percentage`, `valid_rotation`, `open_rotation` and
  `closed_rotations`.

Every module lists its public names in `__all__`, for example the constants of the
delays (`FOLLOW_UP_DELAY`, `COMBINE_WINDOW`). Everything else, above all names with a
leading underscore, is internal and may change at any time. An application reads the
state through the facades and their properties, `Action.values` and `Action.config` are
read-only. `Action.prep()` and calling an action send a raw command that no facade
covers; the facades do not know about it.

The versions follow [semantic versioning](https://semver.org): the public API only
changes incompatibly with a new major version. Every change that can break an application
is listed under "Breaking changes" in `CHANGELOG.md`.

## Status refresh

`Destination.refresh()` requests the status of a destination once and returns a
`RefreshOutcome` with the result (`ok`, `busy`, `empty`, `error` or `skipped`) and the
values of the actions. A "radio busy" answer is not retried by default, because every
request adds traffic to the radio channel; `retries=2` asks up to two more times. On any
failure the previous values stay unchanged. The outcome is truthy only for `ok`.

The destination takes the status over itself and stores it; the application only reads
the facades (`Cover`, `Light`, `Load`, `SlatRotation`) and plans the next request:

- The values go to the actions (`Action.values`, read-only), so `Light.is_on`,
  `Light.brightness`, `Load.is_on` and `SlatRotation.rotation` show them. The measured percentage and rotation go to the
  movement model of every drive of the destination, also when the application never
  asked for its cover. A model ignores them while it calculates a drive (see "Cover
  commands" below). The commands of a `Cover` change the model, not `Action.values`, so
  show the percentage and rotation of a drive from `Cover.model`.
- `RefreshOutcome.measurements` tells by drive action id how each cover took its values
  over (`Measurement.applied`, `Measurement.deviation` from the known percentage by
  more than `TravelSettings.percentage_tolerance`). A cover without a valid value in
  the status has no entry.
- `RefreshOutcome.follow_up` is the delay in seconds until the status should be
  requested again, `None` if no further request is needed. A deviation means that the
  cover moved without a command of the library or still moves, so the status is asked
  again after `FOLLOW_UP_DELAY` (30 seconds) until two results match, at most
  `MAX_FOLLOW_UPS` (3) times in a row (both in `pywmswebcontrolpro/destination.py`).
  The count belongs to the destination: an awning and its valance are asked again
  together. A command to the destination, a failed request or a matching result starts
  a new series.
- If the first request after a command of a `Cover` brings no data, for example with
  radio busy, `follow_up` is `UNCONFIRMED_FOLLOW_UP_DELAY` (60 seconds). This happens
  once for each command, then it is left to the regular requests.
- `Destination.blocking` and `Destination.heartbeat_error` are what the last status
  reported, `Destination.fault` is `True` while one of them is set; each is `None` before
  it was reported. A fault does not block commands, and only a status clears it. While
  it lasts, `follow_up` asks again after 60, 300 and 900 seconds
  (`FAULT_FOLLOW_UP_DELAYS`), also after a failed request, and then leaves it to the
  regular requests of the application. A status without a fault starts a new series. If
  a deviation asks for an earlier request, `follow_up` is that delay.
- `RefreshOutcome.outdated` is `True` when a command to the destination was sent after
  the status request went to the hub. The answer may predate the command, so it is not
  taken over; the command returns its own delay for the next request.
- A request that still waits for the spacing when a command to the destination is sent
  is not sent: its result is `RefreshResult.SKIPPED`, it is not counted in
  `Destination.stats`, and every `refresh()` that joined it before the command gets
  this outcome. Its answer would come while the command moves the cover, so it would be
  ignored or radio busy. It is skipped at the end of the wait it is in, without waiting
  for the spacing after the command. A `refresh()` after the command sends its own
  request; the application requests the status after the command with the delay the
  command returns. Both rules count the commands of `Cover`, `Light`, `Load`,
  `SlatRotation` and `Destination.identify()`, not a scene, which does not tell its
  destinations.
- A `refresh()` while a status request of the same destination still waits for the
  spacing gets the outcome of that request and sends none of its own: the waiting
  request goes to the hub after the call, so its answer is as new. A request that is
  already on its way is not shared, its answer can predate the call.
- Cancelling a `refresh()` affects only that caller, the others that share the request
  still get its outcome or error. Once all of them are cancelled, a request or retry
  that still waits is not sent. A request at the hub runs to the end, is taken over and
  stored, and only then the last caller gets its `CancelledError`.

`WebControlPro(request_spacing=...)` sets the minimum pause between two status requests
to the hub (default 0.5 seconds).

### No status while a drive moves

The hub handles one radio job at a time. A status request during a drive is mostly
answered with radio busy, and a command that meets a running request can get lost
although the hub accepts it. The library calculates the movement itself, so it sends no
status request to any destination while a device moves:

- A `refresh()` waits until the delay that the last command returned is over, for the
  destination that moves and for all others. Without a travel time this is the delay
  for a drive of unknown duration (120 seconds), the same after `Scene.execute()`. The
  request waits like it does for the spacing, all rules above apply.
- `Cover.stop()` ends the wait for the drives of its destination.
- Commands do not wait, and `WebControlPro.refresh()` and `ping()` neither, the hub
  answers them without the radio.
- A drive that the library did not start, for example from a wall transmitter, is not
  known and holds nothing back. The same is true for a raw `Action.prep()` command.

### Status over the web interface after radio busy

The web page in the hub reads the status over an interface of its own, `/postMessage`.
In measurements on one hub with 8 drives (firmware 12J) it answered 39 of 40 requests,
the API 21 of 40. For the four drives that are reached through another device the
difference was 19 of 20 against 1 of 20.

With `WebControlPro(web_interface_fallback=True)` the library uses it as well, by
default it does not. When the status of a slat drive is answered with radio busy (after
the `retries`), it asks once over this interface, 1.5 seconds later
(`WEB_INTERFACE_SPACING`). It only reads, commands always use the API. The result is
then `ok` instead of `busy` and `RefreshStats.web_interface` counts it. Such a request
takes up to 9 seconds, a command waits for it. A command that arrives before it is sent
skips it. It has these limits:

- Only slat drives, the values of other devices have not been examined.
- Only the percentage and the rotation. `drivingCause`, `blocking`, `heartbeat_error`
  and `Destination.status` keep the values of the last answer of the API.
- A destination with several drives gets the values of its first drive, as on the web
  page.
- The interface is not documented, a new firmware can change or remove it.

`WebControlPro.web_interface_problem` is `None` or tells why the interface does not work
any more: three requests in a row (`MAX_FAILURES`) were rejected, not answered or not
understood. A drive that does not answer is no such problem. The next request that works
clears it.

The bodies are JSON combined with a mask, a list of numbers in a script of the web page.
The library contains no mask, it reads the one of the hub from there when it needs it
for the first time (about 25 seconds, commands do not wait for it) and stores it in the
`persist` directory. `WebControlPro.prepare_web_interface()` does this ahead of the
first radio busy answer, for example in the background after the start. It also reads
the rotation limits, see "Rotation limits of slat drives (firmware bug)". When a request
fails and the mask does not fit any more, for example after a new firmware, it is read
again and the request repeated. Only if that does not help either, the request counts as
failed. The tables of the hub that assign a serial number to each destination are read
once and again after a change; if their names do not match the configuration of the API,
the interface is not used.

Failed refreshes are counted per destination (`Destination.stats`, also part of
`diag()`) instead of being logged. `RefreshStats.success_rate` is the share of
refreshes with data in percent, `RefreshStats.last_ok` the time of the last one, and
`WebControlPro.stats` combines all destinations. A warning is logged once when a
destination has failed continuously for `stale_warning_after` (default 24 hours) and
once when it delivers data again.

The statistics also tell:

- `RefreshStats.last_duration`: the seconds the hub took to answer the last status
  request, whatever the answer was. The pause before the request does not count. It is
  `None` when the hub did not answer. The value belongs to one destination,
  `WebControlPro.stats` does not have it.
- `RefreshStats.recent_success_rate`: the share of refreshes with data within the last
  `stats_window` (`WebControlPro(stats_window=...)`, default 24 hours), `None` without
  a refresh in that time. With a `persist` directory these results are stored and
  still count after a restart, all other values of `RefreshStats` start again.
- `RefreshStats.web_interface`: how many of the refreshes with data got it over the web
  interface.
- `RefreshStats.causes`: the results counted for each cause.
  `Destination.refresh(cause=RefreshCause.SCHEDULED)` marks a regular request, the
  default `RefreshCause.COMMAND` one that follows a command.

### Drives that were not executed

The hub accepts a drive without knowing whether the motor received it. The library
compares each drive of a cover with the next status and only counts the result, it does
not send the drive again. `Cover.drive_stats` counts the drives of the last 30 days
(`DRIVE_STATS_WINDOW`), so a counter falls again when old drives drop out. With a
`persist` directory the drives before a restart count as well:

- `reached`: the cover is at the target.
- `missed`: nothing has moved, neither the percentage nor the rotation of the slats,
  which turn first when a drive starts. A warning is logged, `missed_drives` holds the
  last 20 of them with the `drivingCause` of the status.
- `other`: everything else, for example a drive that was stopped with a wall
  transmitter.

A drive is checked if it started from a measured position, goes over 10 % or more and a
status follows within five minutes without another command or scene between. A wind
alarm that blocks the drive also counts as `missed`. So does a cover that was moved back
to its start exactly, for example with a wall transmitter.

## Errors

All errors of the library derive from `WebControlProError`
(`pywmswebcontrolpro.exceptions`):

- `WebControlProConnectionError`: the gateway did not answer (connection error or
  timeout of 5 seconds).
- `WebControlProResponseError`: the gateway answered with an HTTP error or with
  something that is not understood. A configuration that is not understood leaves the
  known destinations unchanged.
- `WebControlProCommandError`: the gateway rejected an action or a scene, for example
  because the radio channel is busy. `errors` holds the codes of the gateway. A
  rejected command is not sent again.

`Destination.refresh()` raises none of them unless `raise_on_error=True` is passed, it
reports them as result `error`. Fields and enumeration values that a newer firmware
adds are accepted, an unknown value becomes `Unknown`.

### Cancelled commands

The commands of `Cover`, `Light`, `Load`, `SlatRotation` and `Destination.identify()`
of one destination are sent one after the other. A caller that is cancelled while its
command still waits for the commands and requests before it stops it, nothing is sent.
Once the command goes to the hub, the hub may have it even without an answer, so
sending, the model and the stored state run to the end. The caller then gets its
`asyncio.CancelledError`, at most the 5 seconds of the request timeout later, and finds
the cover model and the state already up to date. An error of such a command is logged
as a warning. A cancelled caller gets no delay for the status request: request it
yourself, for a cover after the movement of `Cover.model.movement_end`.

## Security

The gateway offers its API only over HTTP without authentication, so the library
cannot encrypt or authenticate the connection. Run the gateway in a trusted network.

## Settings, movement model and stored state

The client keeps the data of the actions in the `persist` directory. Each destination
has a directory of its own, named by its id, with four files:

```
<persist>/<destination id>/settings.json
<persist>/<destination id>/state.json
<persist>/<destination id>/stats.json
<persist>/<destination id>/drives.json
<persist>/web_interface.json
```

- `settings.json`: what was set or learned and cannot be measured again. For a drive
  action (for example `AwningDrive`, `ValanceDrive` or `RollerShutterBlindDrive`) these
  are the travel times for a full drive, open and close, in seconds
  (`Action.set_travel_time`, 0 means unknown), for a rotation action the `overwrites`
  of the rotation limits and the turn times of the slats (`Action.set_turn_time`, see
  below). Only values that differ from the defaults are stored.
- `state.json`: the last known percentage and rotation of a drive action and the
  target of a running drive.
- `stats.json`: the time (Unix timestamp) and the success of each refresh within the
  last `stats_window`, for `RefreshStats.recent_success_rate`. It is written after each
  refresh.
- `drives.json`: the time and the result of each checked drive within the last 30 days
  and the last 20 missed drives, for `Cover.drive_stats`. It is written when a drive was
  checked.
- `web_interface.json`: the key of the web interface of the hub, see "Status over the
  web interface after radio busy".

The settings, the state and the drives of a destination have an entry for each of its
actions, and only for data that differs from the defaults:

```json
{"version": 1, "actions": {"0": {"settings": {"travel_time_open": 39.0, "travel_time_close": 39.0}}, "6": {"overwrites": {"minValue": -70}}}}
```

A file without entries is removed, and with the last file the directory of the
destination.

The settings themselves (`ActionSettings`, `TravelDirection` and `RotationLimits`) are in
`pywmswebcontrolpro/settings.py`. The store of the client (`pywmswebcontrolpro/store.py`)
only reads and writes the files and is the only place that does. It reads the files of a destination once, when
`WebControlPro.refresh()` creates it, an action has its stored data from then on.
Writes are serialized and replace a file atomically, changes that arrive during a write
are stored together with the next one. A drive only writes the `state.json` of its
destination, a refresh its `stats.json` too and, after a drive, its `drives.json`. Files
of destinations that the hub does not report are not touched. Without a persist path
nothing is stored.

`Cover.model` is the movement model of a cover (`CoverModel` in
`pywmswebcontrolpro/travel.py`): `start_move`, `stop`, `set_rotation` and
`apply_measurement` calculate the displayed percentage and rotation, which are replaced
by measured values when the cover stands still. Each drive action has its cover from
the start (`Destination.covers`, by drive action id), so an awning and its valance,
which share a destination, each have their own model (see "Awning and valance" below),
and every model takes each status over. After a restart the state is restored from the
file and marked as `restored` until a measurement arrives.

The library uses the values of the hub only: the percentage of a drive is 0 open and 100
closed, the rotation of slats is in whole degrees, 0 is horizontal. For an awning
(`AwningDrive`) 0 % is retracted and 100 % extended: `Cover.open()` retracts it,
`Cover.close()` extends it, and the travel time of `TravelDirection.OPEN` is the one for
retracting. Scales of a user interface, for example the position and tilt of Home
Assistant, are converted by the application. The commands of `Cover`,
`Cover.apply_measurement` and the setters of the settings store their changes themselves.
`Destination.refresh` stores after a status that it took over, for example a learned
rotation limit. Code that changes a model directly calls `Cover.sync()` afterwards.

## Rotation limits of slat drives (firmware bug)

The hub reports the rotation limits of slat drives as -127 and 127. The drives turn
from -75 to 75, so a scale calculated from the reported limits is wrong: closed slats
(rotation 75) would be shown as 21 % open. Warema knows the bug, a fixed firmware has
not been announced.

The library works around it in `RotationLimits` (`pywmswebcontrolpro/settings.py`),
which `Action` uses for its limits:

- While the hub reports exactly -127 and 127 for a rotation action, `Action.rotation_range`
  is -75 to 75. `Action.reported_rotation_range` returns the limits of the hub.
- A rotation that is measured beyond the range in use widens it. The limits of the hub
  themselves (-127 and 127) are never learned.
- `Action.set_rotation_range` overwrites the limits (finite numbers only, else
  `ValueError`), `Action.reset_rotation_range` returns to the default. Both are stored
  in `settings.json`.
- A learned limit is stored as an overwrite too, so learned and set limits cannot be
  told apart. `Action.reset_rotation_range` removes both.

### Limits from the web interface

The device table that the web page of the hub reads has the real limits, on the hub with
8 slat drives -75 and 75 for each of them. With
`WebControlPro(web_interface_fallback=True)` the library takes them from there:

- `WebControlPro.prepare_web_interface()` reads them, call it once after the start.
  Otherwise they are read with the first radio busy answer of a slat drive, and again
  after a change of the destinations. The hub answers this without the radio.
- They replace the limits that were set or learned and are stored like these in
  `settings.json`, so they also apply when the web interface does not answer or is
  switched off later. `Action.reset_rotation_range` removes them.
- A destination with several drives gets the limits of its first drive, as on the web
  page.
- Limits that are not set, no range or the wrong -127 and 127 are ignored, the ones in
  use stay.

### After a firmware with correct limits

The workaround ends by itself when a firmware reports other limits than -127 and 127:

- The new limits apply with the next `WebControlPro.refresh()`, which reads the
  configuration. A new client is not needed. `Action.reported_rotation_range` returns
  them. Limits that are no range (missing, not finite or minimum not below maximum) are
  ignored, the known ones stay.
- Limits that were set or learned before still have priority, each of minimum and
  maximum on its own. This also holds when the firmware reports a narrower range than
  such a limit.
- `Action.reset_rotation_range` removes them for one rotation action, from then on the
  limits of the hub are used. Call it for every rotation action that had a limit set or
  learned, `Action.diag()` lists these limits as `overwrites`.

The workaround can be removed from the library once such a firmware is available.

## Open and closed slats

A rotation action provides the rotations of open and closed slats with the limits in
use, so they follow the workaround, learned and overwritten limits:

- `Action.open_rotation` is the rotation of open slats: 0 (horizontal) if it lies within
  the limits, else the limit closest to 0.
- `Action.closed_rotations` are the rotations of closed slats: the end where the slats
  lie the flattest, the largest absolute rotation. Slats that turn evenly over the
  horizontal position close at both ends, a slat roof with uneven limits at one:
  `[75, -75]` with -75 and 75, `[80]` with -60 and 80, `[-100]` with -100 and 50. An end
  where the open rotation lies is left out. The first entry is the one to close to: the
  maximum, which the hub also turns the slats to when it closes the cover.

The functions behind them, `open_rotation` and `closed_rotations` in
`pywmswebcontrolpro/travel.py`, take the limits as arguments.

## Cover commands: drive and rotation together

The hub runs only the last command of a destination: a new command aborts a drive or a
rotation that is still running. A rotation sent while a blind drives would stop the
blind where it is. `Destination.cover(<drive action description>)` returns a `Cover`
with commands that keep the two together:

- `move(percentage, rotation=None)`, `open()`, `close()`, `set_rotation(rotation)`,
  `open_slats()`, `close_slats()` and `stop()` send the command,
  update the movement model, store it and return the seconds until the status should be
  requested to check the result. A command that the hub rejects raises a
  `WebControlProError` and leaves the model unchanged.
  `advance()` and `apply_measurement(percentage, rotation)` use the same clock as the
  commands, `apply_measurement` stores a change at once. `Destination.refresh()`
  applies the measured values itself, `apply_measurement` is for values from elsewhere.
  The hub takes whole numbers, so the percentage and the rotation are rounded when they
  are sent, a half rounds up. A percentage outside 0 to 100 or a rotation that is no
  finite number raises `ValueError`, nothing is sent then. The rotation limits are not
  checked.
- A command counts as running while the model drives the cover or turns the slats and
  up to 0.5 seconds after (travel or turn times that are a bit too short). Without a
  travel or turn time (0 seconds) it counts as running up to 0.5 seconds after the hub
  accepted it. Automations and scenes, for example the scenes of Home Assistant, send
  the drive and the rotation right after each other.
- A rotation while a drive runs is sent together with the drive to its target, so the
  blind keeps driving and turns its slats at the end.
- A drive while a rotation runs sends that rotation again, with the value that was
  sent. This also applies to `open()` and `close()`, which otherwise turn the slats to
  the minimum and the maximum rotation like the hub does.
- A new drive while a drive with a rotation runs takes that rotation along.
- `move(percentage, rotation)` sends both in one command.
- `stop()` stops drive and rotation, the hub has one stop command for both. Nothing that
  was sent before is repeated after a stop. A destination without a stop command raises
  `NotImplementedError`, `can_stop` tells beforehand. Whether such destinations exist is
  not known.
- Commands of one destination wait for each other, so the second of two commands that
  arrive together sees the result of the first.

The 0.5 seconds are `COMBINE_WINDOW` in `pywmswebcontrolpro/cover.py`, where `Cover`
keeps the last drive and rotation it sent; the movement model in `travel.py` only
calculates the movement. `Cover.drive_target` is the target of the last accepted
drive, `None` after a stop or a rotation alone. A drive that the library did not
send, for example from a wall switch, is not known and not taken along.

### Awning and valance

An awning and its valance are two drive actions (`AwningDrive`, `ValanceDrive`) of one
destination with one stop command, `Destination.cover` returns a `Cover` for each. How
the hub handles two drives of one destination has not been tested, nobody involved has
an awning with a valance. Until a user reports otherwise, the library assumes that the
hub treats them like a drive and its rotation:

- A command to one drive aborts a running drive of the other. A command to the awning
  while the valance drives therefore sends the drive of the valance to its target again
  in the same command, and the other way round, under the rule for a running command
  above. The model of the other drive keeps running.
- `stop()` of either cover stops both drives, their models freeze where they are. A
  stop of the other cover soon after it is not sent again.

If the hub runs both drives independently, sending the running drive again does not
change it. Please open an issue with what the awning and the valance do if the
behaviour differs.

One motor drives a slat drive and turns its slats. As a drive starts, the slats turn to
the minimum rotation when the cover drives up and to the maximum when it drives down,
while the cover drives; the travel times include this turn. After the target the hub
turns the slats to the rotation sent with the drive; without one it turns them back to
the rotation they had before the drive, also after drives changed while running. A
rotation alone turns the slats in the same way. Like in the device settings of the hub,
the rotation action has a turn time for each direction over the whole rotation range:
`OPEN` for a turn to the minimum rotation, `CLOSE` for a turn to the maximum
(`Action.settings.turn_time`, 1.6 seconds each by default, `Action.set_turn_time`
changes one, 0 turns at once). A turn takes the time of its direction in proportion to
the angle, from an unknown rotation the longer of the two full turn times. Measurements
are ignored until the whole movement has ended, and the settle poll follows 2 seconds
after it, so it does not catch slats that still turn. A stop leaves percentage and
rotation where they are.

## Light and load commands

`Destination.light()` returns a `Light` for a destination with a light switch, with the
dimming action of a dimmer, and `Destination.load()` a `Load` for a destination with a
load switch. Both raise `NotImplementedError` if the destination has no such switch.

- `turn_on()`, `turn_off()` and, for a dimmer, `set_brightness(percentage)` send the
  command and return the seconds until the status should be requested to check the
  result (`SETTLE_AFTER_SWITCH` in `pywmswebcontrolpro/switching.py`). A command that
  the hub rejects raises a `WebControlProError` and leaves the state unchanged.
- `is_on` and `brightness` (0 to 100) are the values of the last status or of the last
  accepted command, whichever came last, also when no status came through before, for
  example after a radio busy answer. They are None while neither is known. The
  brightness of a light without dimming is always None.
- The hub takes whole numbers, so the brightness is rounded when it is sent, a half
  rounds up. Dimming to a brightness above 0 assumes the light on, to 0 off.
- Commands wait for the other commands of the destination, like the cover commands.

## Slats without a slat drive, identify and scenes

`Destination.slat_rotation()` returns a `SlatRotation` for a destination whose slats
only turn: it has a rotation action but no slat drive. A destination with a slat drive
turns its slats with `Destination.cover(SlatDrive).set_rotation()`, so that a running
drive goes on, and `slat_rotation()` raises `NotImplementedError` for it, as for a
destination without a rotation action.

- `set_rotation(rotation)` sends the rotation in whole degrees, a half degree rounds up
  like a measured rotation, and returns the seconds until the status should be
  requested (`TravelSettings.settle_rotation`). A rotation that is no finite number
  raises `ValueError`. A command that the hub rejects raises a `WebControlProError`.
- `rotation` is the rotation of the last status or of the last accepted command,
  whichever came last, None while neither is known.

`Destination.identify()` sends the identify command of the destination. It raises
`NotImplementedError` if the destination has none.

`Scene.execute()` executes a scene and returns the seconds until the status of every
destination should be requested (`SETTLE_AFTER_SCENE` in
`pywmswebcontrolpro/scene.py`). The hub does not tell which destinations a scene moves
or for how long, so it is the delay of a drive of unknown duration
(`TravelSettings.settle_unknown_travel`).

All of these wait for the other commands of the destination, except a scene, which the
hub runs for several destinations.

## Development

```bash
python -m pip install -r requirements_lint.txt -r requirements_test.txt
ruff check . && ruff format --check .
python -m pytest
```

The version is derived from git tags (`hatch-vcs`).

## Release

Changes are collected in `CHANGELOG.md` under `## Unreleased`. To release, a pull
request renames that heading to the version, such as `## 1.2.3`, or `## 1.2.3rc1` for
a pre-release. A final release after pre-releases gets the complete list of changes.

After the merge into `master`, the workflow `release.yaml` sees that there is no tag
for the newest version, runs lint and tests, publishes to Test PyPI and PyPI and then
creates the tag and the GitHub release with the changelog section as text. Do not
create tags or releases by hand. A merge that leaves a released version or
`## Unreleased` on top releases nothing. If a run fails, re-run its failed jobs. If PyPI
already has the version and the fix changes the package, the build no longer matches and
the run stops: release a new version then. The build backend is pinned in
`requirements_build.txt`.
