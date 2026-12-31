"""The catalogue: register a function once and it works in both MCP and the CLI."""

import importlib
import inspect
import pkgutil
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, create_model


class ResourceError(Exception):
    """Something the agent should read and act on, so the message must say what to do next."""


@dataclass(frozen=True)
class Resource:
    name: str
    description: str
    tags: tuple[str, ...]
    fn: Callable[..., dict[str, Any]]
    params: type[BaseModel]

    @property
    def summary(self) -> str:
        return self.description.split("\n\n")[0].replace("\n", " ")

    def describe(self) -> dict[str, Any]:
        schema = self.params.model_json_schema()
        required = schema.get("required", [])
        params = {}
        for name, prop in schema.get("properties", {}).items():
            prop.pop("title", None)
            params[name] = {**prop, "required": name in required}
        return {"name": self.name, "description": self.description, "params": params}


_resources: dict[str, Resource] = {}
_loaded = False


def resource(*tags: str):
    """Register a function. Its name, docstring and type hints become the documentation."""

    def register(fn):
        if fn.__name__ in _resources:
            raise RuntimeError(f"Two resources are called {fn.__name__!r}")
        fields = {
            p.name: (p.annotation, ... if p.default is p.empty else p.default)
            for p in inspect.signature(fn, eval_str=True).parameters.values()
        }
        params = create_model(fn.__name__, __config__=ConfigDict(extra="forbid"), **fields)
        _resources[fn.__name__] = Resource(
            fn.__name__, inspect.cleandoc(fn.__doc__ or ""), tags, fn, params
        )
        return fn

    return register


def all_resources() -> dict[str, Resource]:
    global _loaded
    if not _loaded:
        from . import resources

        for module in pkgutil.iter_modules(resources.__path__):
            importlib.import_module(f"{resources.__name__}.{module.name}")
        _loaded = True
    return dict(sorted(_resources.items()))


_STOPWORDS = frozenset(
    {"a", "an", "and", "any", "for", "from", "get", "i", "in", "is", "it", "me", "my", "need"}
    | {"of", "on", "or", "the", "to", "want", "with"}
)


def _words(text: str) -> set[str]:
    found = re.findall(r"[a-z0-9]+", text.lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in found} - _STOPWORDS


def find(query: str = "", limit: int = 5) -> list[Resource]:
    """Best matches first. An empty query returns everything."""
    wanted = _words(query)
    if not wanted:
        return list(all_resources().values())
    scored = []
    for r in all_resources().values():
        score = (
            4 * len(wanted & _words(r.name.replace("_", " ")))
            + 3 * len(wanted & _words(" ".join(r.tags)))
            + len(wanted & _words(r.description))
        )
        if score:
            scored.append((-score, r.name, r))
    return [r for _, _, r in sorted(scored)[:limit]]


def use(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    found = all_resources().get(name)
    if not found:
        raise ResourceError(f"No resource called {name!r}. Available: {', '.join(all_resources())}")
    try:
        valid = found.params(**(params or {}))
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(map(str, err['loc'])) or 'params'}: {err['msg']}" for err in e.errors()
        )
        accepted = ", ".join(found.params.model_fields)
        raise ResourceError(f"{name}: {problems}. Accepted params: {accepted}") from None
    return found.fn(**{field: getattr(valid, field) for field in found.params.model_fields})
