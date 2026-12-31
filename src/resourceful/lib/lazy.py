"""Import a heavy library only when something is really used, so answering `find` stays instant."""

import importlib
from typing import Any


class Lazy:
    def __init__(self, module: str):
        self._module = module

    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module(self._module), name)
