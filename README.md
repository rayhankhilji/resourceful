# Resourceful

AI agents can do about 90% of what you ask. Resourceful is the other 10%: an open source toolbox
your agent can reach into when it would otherwise say "I can't access that".

It runs wherever your agent runs, on your laptop or in a cloud container. No account and no
Resourceful server.

## What's in it

| Resource | What it does |
|---|---|
| `download_video` | Video or audio from YouTube, X, TikTok, Instagram, Twitch, SoundCloud, Streamable and many more. Reddit and Vimeo need a login |
| `youtube_thumbnails` | A channel's thumbnails in full resolution, with titles and view counts |
| `image_search` | Search the whole web for images |
| `collect_images` | Turn a query into a clean folder of images: broken files and duplicates removed, sources recorded |
| `page_images` | Every image on a web page, at its largest size |
| `brand_kit` | A company's logos, colours, fonts and social links from its domain |

Tools that save images also return a numbered contact sheet, so the agent can see everything in one
look and pick by number.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). Everything else, including
ffmpeg and the JavaScript runtime YouTube needs, comes with the package.

**Claude Code**

```bash
claude mcp add resourceful -- uvx --from git+https://github.com/rayhankhilji/resourceful resourceful mcp
```

**Any other MCP client**

```json
{
  "mcpServers": {
    "resourceful": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/rayhankhilji/resourceful", "resourceful", "mcp"]
    }
  }
}
```

**Command line**, for you or for any agent with a shell:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful use collect_images query="brutalist staircase" count=24
```

Video sites change often. If downloads start failing, add `--refresh` after `uvx` once.

## How it works

The MCP server has two tools, however many resources exist, so it never fills up the agent's context:

- `find` takes a plain-words need and returns matching resources and their params.
- `use` runs one.

## How it stays reliable

Resourceful depends on websites it doesn't control, so no version of it can promise to work every
time. What it promises is to never pretend:

- **Results are checked before you get them.** Videos are decoded to catch cut-off downloads, images
  are opened, saved files are confirmed, and search results are compared with the query.
- **Passing faults are retried.** Refusals are not. If whole-web image search is down, open-licence
  libraries fill in, and the result says so.
- **Errors say what to do next**, and tell "the site refused" apart from "this is a bug".
- **Every resource must ship with a live check.** It can't be registered without one.
- **Every check runs daily on a cloud machine.** While anything isn't working, a "Health report"
  issue stays open with the details.

Run the checks from your own machine at any time:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful check
```

✅ works, 🚧 the site refused this machine, ❌ needs fixing.

## Settings

All optional environment variables.

| Variable | Purpose |
|---|---|
| `RESOURCEFUL_DIR` | Where files go. Default: `~/Downloads/resourceful` |
| `BRAVE_API_KEY` | Use the [Brave Search API](https://brave.com/search/api/) for web image search instead of free search engines |
| `RESOURCEFUL_COOKIES` | Path to a `cookies.txt` from a signed-in browser, for sites that want a login. It holds your login, so treat it like a password |

## Running in the cloud

Some sites treat datacenter addresses with suspicion:

- **YouTube** may ask for a sign-in on some videos, and **X** sometimes refuses. `RESOURCEFUL_COOKIES` is the setting for this.
- **Free image search** sometimes returns unrelated pictures. Resourceful detects this and falls back
  to open-licence libraries. `BRAVE_API_KEY` avoids it.
- **Open-licence search** (Openverse and Wikimedia) can be rate limited when many machines share an address.

## Add a resource

Drop one file in `src/resourceful/resources/`. The function's name, docstring and type hints become
its documentation, and it appears in both MCP and the command line.

```python
from typing import Annotated, Any

from pydantic import Field

from ..registry import Check, resource


@resource(
    "extra",
    "words",
    "people",
    "might",
    "search",
    checks=[
        Check("a real example", {"url": "https://example.com"}, lambda r: r["result"] == "...")
    ],
)
def my_resource(
    url: Annotated[str, Field(description="What this is")],
) -> dict[str, Any]:
    """One sentence an agent will use to decide whether this is what it needs."""
    return {"result": ...}
```

The bar for adding one: **an agent with a shell and a browser can't easily do it alone.** Return a
`preview` path if there is an image the agent should look at. Raise `ResourceError` with a message
that says what to do next.

```bash
uv run pytest                          # offline tests
uv run resourceful check my_resource   # against the real website
```

## Use it responsibly

Images from web search usually belong to someone. The manifest records where each came from; use
`source="open_license"` when you need reuse rights. Only download videos you have the right to, and
follow each site's terms.

MIT licensed.
