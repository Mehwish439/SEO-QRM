"""Plugin / integration architecture.

A plugin is a class that declares its credential fields and implements ``test`` (and optionally ``import_data`` / ``notify``). Register it
with ``@register``. Built-in plugins live in ``builtin.py``; drop a module into ``extensions/`` to add one without touching the core.
"""
from .base import REGISTRY, Plugin, PluginError, PluginField, register  # noqa: F401
from .loader import load_all

load_all()
