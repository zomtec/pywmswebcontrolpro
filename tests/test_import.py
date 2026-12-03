"""Tests of the public names of the package and its modules."""

import importlib
import pkgutil
from types import ModuleType

import pytest

import pywmswebcontrolpro
from pywmswebcontrolpro.webcontrol import WebControlPro

MODULES = [
    importlib.import_module(f"pywmswebcontrolpro.{info.name}")
    for info in pkgutil.iter_modules(pywmswebcontrolpro.__path__)
]


def test_package_exports_web_control() -> None:
    assert pywmswebcontrolpro.WebControlPro is WebControlPro


@pytest.mark.parametrize(
    "module", [pywmswebcontrolpro, *MODULES], ids=lambda module: module.__name__
)
def test_public_names_exist(module: ModuleType) -> None:
    """Every module lists its public names in __all__, and all of them exist."""
    assert module.__all__
    assert set(module.__all__) - set(dir(module)) == set()


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.__name__)
def test_package_exports_are_listed_in_their_module(module: ModuleType) -> None:
    """A name of the package is public in the module that defines it."""
    exported = {
        name
        for name in pywmswebcontrolpro.__all__
        if getattr(getattr(pywmswebcontrolpro, name), "__module__", None)
        == module.__name__
    }

    assert exported <= set(module.__all__)
