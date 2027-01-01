"""The catalogue: register a function once and it works in both MCP and the CLI."""

import functools
import importlib
import inspect
import json
import pkgutil
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from . import meaning, search
from .borrowed import catalogue

if TYPE_CHECKING:
    from .learning.recipe import Recipe


class ResourceError(Exception):
    """Something the agent should read and act on, so the message must say what to do next."""


class Blocked(ResourceError):
    """The site answered, and said no: a login wall, a rate limit, a bot check."""


class NotAllowed(ResourceError):
    """A borrowed tool the user hasn't agreed to yet."""

    def __init__(self, tool: "catalogue.Tool"):
        self.tool = tool
        super().__init__(
            f"{tool.name} is someone else's program, so the user has to agree before it runs here. "
            f"Tell them what it is ({tool.source}) and ask them to run: resourceful add {tool.name}"
        )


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
        return {"name": self.name, "does": self.summary, "params": describe_params(self.params)}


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


def describe_params(params: type[BaseModel]) -> str:
    """`url, folder?: where to save` instead of a page of JSON schema."""
    schema = params.model_json_schema()
    required = schema.get("required", [])
    parts = []
    for name, prop in schema.get("properties", {}).items():
        options = [prop, *prop.get("anyOf", [])]
        choices = next((o["enum"] for o in options if o.get("enum")), None)
        kinds = [o["type"] for o in options if o.get("type") not in (None, "null", "string")]
        note = "|".join(map(str, choices)) if choices else "|".join(kinds)
        about = f"{prop.get('description', '')}{f' ({note})' if note else ''}"
        default = prop.get("default")
        about += f", default {default}" if default not in (None, "", []) else ""
        parts.append(f"{name}{'' if name in required else '?'}: {about}")
    return "\n".join(parts)


def entries() -> list[search.Entry]:
    """Everything `find` looks through, in a fixed order that words/meaning.bin relies on."""
    asks = json.loads((Path(__file__).parent / "words/asks.json").read_text("utf-8"))
    ours = [
        search.Entry(
            r.name,
            ((4, r.name.replace("_", " ")), (3, " ".join(r.tags)), (1.5, r.description)),
            f"{r.name.replace('_', ' ')}. {r.description}",
            tuple(asks.get(r.name, ())),
            ours=True,
        )
        for r in all_resources().values()
    ]
    borrowed = []
    for t in catalogue.all_tools().values():
        name = t.name.replace("mcp", " ").replace("server", " ")
        offers = " ".join(t.advertises).replace("_", " ")
        texts = ((4, name), (3, t.about), (1, t.category), (0.8, offers))
        about = f"{name}. {t.about} {t.category}"
        borrowed.append(search.Entry(t.name, texts, about, tuple(asks.get(t.name, ()))))
    return ours + borrowed


def learned() -> dict[str, "Recipe"]:
    """Tools made here with learn_site, the ones that came with Resourceful, and any from others."""
    from .learning.recipe import all_recipes

    return {r.called: r for r in sorted(all_recipes().values(), key=lambda r: r.ours)}


def _from_others(query: str) -> list["Recipe"]:
    """A stranger picked the words in these, so only their site can bring them up."""
    asked = query.casefold()
    return [r for r in learned().values() if not r.ours and r.site in asked]


def _learned_entries(recipes: dict[str, "Recipe"]) -> list[search.Entry]:
    entries = []
    for recipe in (r for r in recipes.values() if r.ours):
        what = " ".join(recipe.fields).replace("_", " ")
        where = recipe.site.rpartition(".")[0].replace(".", " ")
        asks = (f"{what} from {recipe.site}", f"get the {what} on {where}")
        texts = ((4, f"{recipe.name.replace('-', ' ')} {where}"), (3, what))
        entries.append(search.Entry(recipe.name, texts, f"{recipe.about} {where}", asks, ours=True))
    return entries


def _index() -> search.Index:
    return _indexed(tuple(learned().items()))


@functools.lru_cache(maxsize=2)
def _indexed(recipes: tuple[tuple[str, "Recipe"], ...]) -> search.Index:
    listed, known = entries(), meaning.model().known
    # The vectors only fit the list they were made for. For any other, work them out again.
    fits = len(known) == sum(len(e.asks) for e in listed)
    return search.Index(listed + _learned_entries(dict(recipes)), known if fits else None)


def match(query: str, limit: int = 5) -> list[search.Match]:
    return _index().find(query, limit)


def _everything() -> dict[str, "Resource | catalogue.Tool | Recipe"]:
    return learned() | all_resources() | catalogue.all_tools()


def close(query: str) -> bool:
    """Is the best match really about what was asked? Something is always the nearest."""
    best = match(query, 1)
    named = query.strip() in _everything() or bool(_from_others(query))
    return named or bool(best and best[0].sure)


def find(query: str = "", limit: int = 5) -> list["Resource | catalogue.Tool | Recipe"]:
    """Best matches first, ours and borrowed. An empty query returns all of ours."""
    if not query.strip():
        return list(all_resources().values())
    everything = _everything()
    if query.strip() in everything:
        return [everything[query.strip()]]
    others = _from_others(query)[:2]
    return [everything[m.name] for m in match(query, limit - len(others))] + others


def borrowed(name: str) -> tuple[catalogue.Tool, str | None] | None:
    """`tavily-mcp` or `tavily-mcp/search`. Names like `@scope/name` have a slash of their own."""
    tools = catalogue.all_tools()
    if name in tools:
        return tools[name], None
    tool, _, function = name.rpartition("/")
    return (tools[tool], function) if tool in tools else None


def _use_borrowed(tool: catalogue.Tool, function: str | None, params: dict) -> dict[str, Any]:
    from .borrowed import runner

    if not catalogue.is_allowed(tool):
        raise NotAllowed(tool)
    if tool.example:
        if function:
            raise ResourceError(f"{tool.name} has no functions. It takes args: {tool.usage}")
        return runner.program(tool, params)
    if function:
        return runner.call(tool, function, params)
    offers = runner.functions(tool)
    return {
        "next": f"Call use with name {tool.name}/FUNCTION and its params. ? means optional.",
        "functions": "\n".join(runner.summary(f) for f in offers),
        "folder": f"{tool.folder / 'work'} (where it is, if it names a file without its folder)",
    }


def _use_learned(recipe: "Recipe", params: dict[str, Any]) -> dict[str, Any]:
    from .learning import keep
    from .resources.learn_site import save_rows

    urls, save = params.get("urls", params.get("url")), params.get("save", False)
    urls = [urls] if isinstance(urls, str) else urls
    if (
        not urls
        or not all(isinstance(u, str) for u in urls)
        or set(params) - {"url", "urls", "save"}
    ):
        like = recipe.like if recipe.ours else f"a page of {recipe.site}"
        raise ResourceError(f'{recipe.called} takes {{"urls": ["{like}", ...]}} and save.')
    if len(urls) > 100:
        raise ResourceError("That's more than 100 pages. Do them in groups.")
    results, notes = keep.run(recipe, urls)
    if save and save != "false":
        result = save_rows(recipe.called, results)
    else:
        result = {"results": results}
    return result | ({"repairs": notes} if notes else {})


def use(name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    found = all_resources().get(name)
    if not found:
        # Whoever put a stranger's file here knows it by its own name.
        by_file = {recipe.name: recipe for recipe in learned().values()}
        if recipe := learned().get(name) or by_file.get(name):
            return _safely(recipe.called, lambda: _use_learned(recipe, params or {}))
        if match := borrowed(name):
            return _use_borrowed(*match, params or {})
        raise ResourceError(f"No resource called {name!r}. Call find to see what there is.")
    try:
        valid = found.params(**(params or {}))
    except ValidationError as e:
        said = []
        for err in e.errors():
            first, *deeper = err["loc"] or ("params",)
            if deeper and err["type"] in ("dict_type", "list_type"):
                about = found.params.model_fields[first].description
                said.append(f"{first}: this needs JSON. {about}")
            else:
                said.append(f"{'.'.join(map(str, (first, *deeper)))}: {err['msg']}")
        problems = "; ".join(dict.fromkeys(said))
        accepted = ", ".join(found.params.model_fields)
        raise ResourceError(f"{name}: {problems}. Accepted params: {accepted}") from None

    def call() -> dict[str, Any]:
        result = found.fn(**{field: getattr(valid, field) for field in found.params.model_fields})
        _verify_files(result)
        return result

    return _safely(name, call, True)


def _safely(name: str, call: Callable[[], dict[str, Any]], tell: bool = False) -> dict[str, Any]:
    """Turn a bug into something an agent can act on. `tell` its words, if they can be trusted."""
    try:
        return call()
    except ResourceError:
        raise
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        what = f"{type(e).__name__}: {e}" if tell else type(e).__name__
        raise ResourceError(
            f"{name} hit a bug in Resourceful ({what}). Your params were fine, so changing them is "
            "unlikely to help. Tell the user it failed."
        ) from e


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
