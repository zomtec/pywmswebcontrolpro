"""Tests for the metadata of the package."""

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"
REPOSITORY = "https://github.com/zomtec/pywmswebcontrolpro"

# The build backend silently ignores any other key of the project table.
PROJECT_KEYS = {
    "authors",
    "classifiers",
    "dependencies",
    "description",
    "dynamic",
    "entry-points",
    "gui-scripts",
    "import-names",
    "import-namespaces",
    "keywords",
    "license",
    "license-files",
    "maintainers",
    "name",
    "optional-dependencies",
    "readme",
    "requires-python",
    "scripts",
    "urls",
    "version",
}


def read_project() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]


def test_no_ignored_keys() -> None:
    assert set(read_project()) <= PROJECT_KEYS


def test_project_urls() -> None:
    assert read_project()["urls"] == {
        "Repository": REPOSITORY,
        "Changelog": f"{REPOSITORY}/blob/master/CHANGELOG.md",
    }
