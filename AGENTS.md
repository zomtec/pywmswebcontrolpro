# AGENTS.md

Binding rules for AI agents working on this repository. They take precedence over
default agent behavior. When a rule conflicts with a user request, say so and ask.

## Project

Python library for the Warema WMS WebControl pro gateway, package and import name
`pywmswebcontrolpro`. Its main user is the Home Assistant integration
[`wms_webcontrol_pro`](https://github.com/zomtec/ha_wms_webcontrol_pro), which has an
`AGENTS.md` of its own. The library is a fork of `pywmspro`. Keep the license
(Apache 2.0) and the credit to the original author in `README.md`.

## Architecture rules

The library holds the protocol, the movement model with the calculated position, the
handling of "radio busy", the polling statistics, the stored data and the workarounds for
device bugs. The integration holds the coordinator, the entities, the config flow and the
translations, and has no logic of its own for the device state.

Several of the rules below come from the review of the core pull request
[#145005](https://github.com/home-assistant/core/pull/145005).

1. The library is a building block of its own and never imports `homeassistant`.
2. It only uses the values of the hub: the percentage of a drive is 0 open and 100 closed,
   rotations are in degrees. Scales of Home Assistant are converted in the integration.
3. Everything the integration needs is a public method or property, listed in `__all__`.
   It must never need private members.
4. Workarounds for device bugs belong into the library, not into the integration.
5. Persistent data is stored by the library as JSON, in one directory per destination.
   The application passes the path. Only `store.py` reads and writes these files, and it
   protects them against concurrent writes.
6. The library locks parallel requests and does not retry on "radio busy" by default. The
   application decides when to poll. Intervals and retries are backed by measurements.
7. Small, separately reviewable changes. Extensions come in follow-up changes.
8. Document vendor bugs in the code and in `README.md` where a workaround is needed: what
   the bug is, where it was reported and when the workaround can go.

The gateway reports the rotation limits of slat drives as -127 and 127 instead of -75 and
75. Warema knows the bug, it is not fixed. The workaround stays until a firmware reports
correct limits. Do not change it before that without the owner's approval.

## Working rules

- Read the affected code and its tests before changing anything.
- Make the smallest change that solves the task. No unrequested refactoring.
- Every commit leaves a working state in which all tests pass.
- Ask before architectural changes, dependency changes, breaking changes (public API,
  format of the stored files), raising the minimum Python version, or changing
  `.github/workflows/` or `ruff.toml`.

## Threads and reviews

- One thread per pull request. A thread takes care of a single pull request, including
  its review findings and CI fixes. Once it is merged, the thread reports the result and
  any open items and is closed. The next pull request starts in a new thread, even if it
  belongs to the same plan.
- A plan for larger changes may have its own thread that manages the plan. That thread
  does not implement any pull requests itself.
- Have larger or complex changes reviewed by a second, independent Claude in a separate
  review thread before merging.

## Code rules

- Python 3.14: `except A, B:` without parentheses where no `as` is used, annotations
  without quotes. Full type annotations everywhere.
- Ruff and mypy are the source of formatting and lint rules (`ruff.toml`, `mypy.ini`).
  Never add `# noqa` or `# type: ignore` without a one-line reason.
- Comments are short and explain why, never what. No section dividers, no hints at
  earlier states of the code.
- `try` blocks as small as possible. A guaranteed key is read directly with `data["key"]`.
- Language of code, comments, commits, branch names, issues and pull requests is English.

## Tests

- `pytest` with `pytest-asyncio`, no real hardware or network. The gateway is a fake
  `aiohttp` session that replays answers (`tests/conftest.py`).
- Type annotations on all test parameters, `usefixtures` for unused fixtures, no
  branches in tests, `parametrize` instead of duplicates.
- Every behavior change comes with a test.

Run before declaring work done:

```bash
ruff check .
ruff format --check .
mypy
python -m pytest
```

When handing over, report the real results of these runs and say briefly what was not
checked, for example that nothing ran on a real gateway.

## Limits outside this repository

- Push branches and commits only to the owner's repositories. Never push to
  `mback2k/pywmspro` or Home Assistant Core and never open pull requests there, the owner
  does that.
- Write access to a Home Assistant instance, a gateway or its devices needs the owner's
  explicit approval for that specific action.

## Release

Merging a new version in `CHANGELOG.md` into `master` releases it, see "Release" in
`README.md`. That publishes the library to PyPI, so merge such a pull request only when
the owner asked for the release. Do not create tags or releases by hand. Fix pull
requests add their entry under `## Unreleased`. The versions follow semantic versioning,
a breaking change needs a new major version.
