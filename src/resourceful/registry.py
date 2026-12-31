"""The catalogue: register a function once and it works in both MCP and the CLI."""

import importlib
import inspect
import pkgutil
import re
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError, create_model


class ResourceError(Exception):
    """Something the agent should read and act on, so the message must say what to do next."""


class Blocked(ResourceError):
    """The site answered, and said no: a login wall, a rate limit, a bot check."""


BLOCKED_EXIT = 3


def network_policy(host: str) -> Blocked:
    """This machine sits behind a proxy that doesn't allow the site. Common in cloud sessions."""
    return Blocked(
        f"This machine's network settings don't allow {host}. The site itself was never reached. "
        "In Claude Code on the web, the user can fix this for good: edit the cloud environment and "
        "set Network access to Full, or add the site to its allowed domains. Don't look for a way "
        "around it; tell the user."
    )


@dataclass(frozen=True)
class Check:
    """A real call and what a good answer looks like. `resourceful check` runs these."""

    name: str
    params: dict[str, Any]
    expect: Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class Resource:
    name: str
    description: str
    tags: tuple[str, ...]
    fn: Callable[..., dict[str, Any]]
    params: type[BaseModel]
    checks: tuple[Check, ...]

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


def resource(*tags: str, checks: list[Check]):
    """Register a function. Its name, docstring and type hints become the documentation.

    `checks` is required: a resource nobody can prove works doesn't get in.
    """

    def register(fn):
        if not checks:
            raise RuntimeError(f"{fn.__name__} needs at least one check")
        if fn.__name__ in _resources:
            raise RuntimeError(f"Two resources are called {fn.__name__!r}")
        fields = {
            p.name: (p.annotation, ... if p.default is p.empty else p.default)
            for p in inspect.signature(fn, eval_str=True).parameters.values()
        }
        params = create_model(fn.__name__, __config__=ConfigDict(extra="forbid"), **fields)
        _resources[fn.__name__] = Resource(
            fn.__name__, inspect.cleandoc(fn.__doc__ or ""), tags, fn, params, tuple(checks)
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
    | {"of", "on", "or", "the", "to", "want", "with", "find", "show", "please", "can", "you"}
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
    try:
        result = found.fn(**{field: getattr(valid, field) for field in found.params.model_fields})
        _verify_files(result)
    except ResourceError:
        raise
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        raise ResourceError(
            f"{name} hit a bug in Resourceful ({type(e).__name__}: {e}). Your params were fine, so "
            "changing them is unlikely to help. Tell the user it failed."
        ) from e
    return result


def _verify_files(value: Any) -> None:
    """Never hand an agent a path to a file that is missing or empty."""
    if isinstance(value, list):
        for item in value:
            _verify_files(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in ("file", "manifest", "preview", "index"):
                path = Path(item)
                if not path.is_absolute() or not path.is_file() or not path.stat().st_size:
                    raise ResourceError(f"The {key} was not saved correctly: {item}")
            else:
                _verify_files(item)
