"""Imports built-in plugins and any module placed in ``extensions/`` (each module registers its plugins on import)."""
from __future__ import annotations

import importlib
import logging
import pkgutil

log = logging.getLogger("seo.plugins")


def load_all() -> None:
    from . import (
        builtin,  # noqa: F401
        extensions,
    )

    for mod in pkgutil.iter_modules(extensions.__path__):
        if mod.name.startswith("_"):
            continue
        try:
            importlib.import_module(f"{extensions.__name__}.{mod.name}")
        except Exception:  # noqa: BLE001 - a broken third-party plugin must not stop the platform from starting
            log.exception("plugin extension %s failed to load", mod.name)
