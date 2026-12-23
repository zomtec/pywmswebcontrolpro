"""Tests for the script behind the release workflow."""

from pathlib import Path

import pytest

from script.release_info import release_info, unwrap

ROOT = Path(__file__).parents[1]


def write_changelog(root: Path, text: str) -> None:
    (root / "CHANGELOG.md").write_text(f"# Changelog\n\n{text}", encoding="utf-8")


def test_repository_is_releasable() -> None:
    release_info(ROOT)


@pytest.mark.parametrize("version", ["1.2.3", "1.2.3rc1"])
def test_newest_section(tmp_path: Path, version: str) -> None:
    write_changelog(tmp_path, f"## {version}\n\n- New.\n\n## 1.0.0\n\n- Old.\n")

    assert release_info(tmp_path) == (version, "- New.\n")


def test_unreleased(tmp_path: Path) -> None:
    write_changelog(tmp_path, "## Unreleased\n\n- New.\n\n## 1.0.0\n\n- Old.\n")

    assert release_info(tmp_path) == (None, "")


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "has no"),
        ("## 1.2\n\n- New.\n", "neither a version"),
        ("## 1.2.3 - today\n\n- New.\n", "neither a version"),
        ("## 1.2.3\n", "is empty"),
    ],
)
def test_invalid_changelog(tmp_path: Path, text: str, error: str) -> None:
    write_changelog(tmp_path, text)

    with pytest.raises(ValueError, match=error):
        release_info(tmp_path)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("- One\n  two\n- Three\n", "- One two\n- Three\n"),
        ("Added:\n\n- One\n  - Two\n    three\n", "Added:\n\n- One\n  - Two three\n"),
        ("```python\na\nb\n```\ntext\n", "```python\na\nb\n```\ntext\n"),
        ("### Title\ntext\n| a |\n| b |\n", "### Title\ntext\n| a |\n| b |\n"),
    ],
)
def test_unwrap(text: str, expected: str) -> None:
    assert unwrap(text) == expected
