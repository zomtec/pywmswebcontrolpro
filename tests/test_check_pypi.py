"""Tests for the comparison of a build with PyPI."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError

import pytest

from script import check_pypi

DIGEST = hashlib.sha256(b"built").hexdigest()


@pytest.mark.parametrize(
    ("published", "expected"),
    [
        ({}, []),
        ({"a.whl": DIGEST}, []),
        ({"other.whl": "0"}, []),
        ({"a.whl": "0"}, ["a.whl"]),
    ],
)
def test_differing_files(
    tmp_path: Path, published: dict[str, str], expected: list[str]
) -> None:
    (tmp_path / "a.whl").write_bytes(b"built")

    assert check_pypi.differing_files(tmp_path, published) == expected


def test_published_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    release = {"urls": [{"filename": "a.whl", "digests": {"sha256": "1"}}]}
    monkeypatch.setattr(
        check_pypi,
        "urlopen",
        lambda url, timeout: BytesIO(json.dumps(release).encode()),
    )

    assert check_pypi.published_digests("1.0.0") == {"a.whl": "1"}


def fail_with(code: int) -> None:
    raise HTTPError("url", code, "error", None, None)


def test_unpublished_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_pypi, "urlopen", lambda url, timeout: fail_with(404))

    assert check_pypi.published_digests("1.0.0") == {}


def test_pypi_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_pypi, "urlopen", lambda url, timeout: fail_with(500))

    with pytest.raises(HTTPError):
        check_pypi.published_digests("1.0.0")
