<img src="brand/crow.svg" alt="" width="320" align="right">

# Resourceful

AI agents can do about 90% of what you ask. Resourceful is the other 10%: an open source toolbox
your agent can reach into when it would otherwise say "I can't access that".

It runs wherever your agent runs, on your laptop or in a cloud container. No account and no
Resourceful server.

## What's in it

**Video**

| Resource | What it does |
|---|---|
| `watch_video` | See any video as labelled frames in one picture, and read what is said. Works on screen recordings too |
| `video_transcript` | What is said in any video, podcast or audio file. Uses captions, or listens if there are none |
| `download_video` | Video or audio from YouTube, X, TikTok, Instagram, Twitch, SoundCloud, Streamable and many more. Reddit and Vimeo need a login |
| `youtube_search` | Search YouTube, with view counts and lengths |
| `youtube_thumbnails` | A channel's thumbnails in full resolution, with titles and view counts |

**Web**

| Resource | What it does |
|---|---|
| `read_page` | Any page as clean Markdown, including pages that need JavaScript |
| `read_site` | A whole site, such as someone's docs, as a folder of Markdown |
| `screenshot_page` | See any page, on desktop or phone, light or dark |
| `old_page` | A page as it was in the past, or one that was deleted |
| `page_images` | List every image on a page, without downloading |
| `brand_kit` | A company's logos, colours, fonts, button style and social links from its domain |

**Images and design**

| Resource | What it does |
|---|---|
| `image_search` | Search the whole web for images |
| `collect_images` | Build organised folders of full-size images on any subject, or many at once. Sorts by shape, colour, size or site |
| `download_images` | Save every image from any page or whole site, tracking down the full-size originals |
| `find_icons` | SVG icons from 200+ open source sets, with licences |
| `app_store` | An iPhone app's screenshots, rating, details and latest reviews |

Anything visual comes back as a picture the agent can look at, so it can see everything at once and
pick by number or time.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). Everything else comes with
the package. It's large, over 1 GB with the browser and speech model, so download it all first:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful setup
```

Then connect your agent.

**Claude Code**, as a plugin:

```
/plugin install resourceful --marketplace rayhankhilji/resourceful
```

Or as a plain MCP server:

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
| `RESOURCEFUL_BROWSER` | Path to a Chromium-based browser, if you don't want the one found or downloaded for you |
| `RESOURCEFUL_COOKIES` | Path to a `cookies.txt` from a signed-in browser, for sites that want a login. It holds your login, so treat it like a password |

## Running in the cloud

**On Claude Code on the web, set Network access to Full** in your cloud environment. The default only
allows a short list of sites, so most resources can't reach anything. If you forget, Resourceful
says so instead of failing mysteriously. To have it ready in every session, add this setup script:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful setup
```

Some sites treat datacenter addresses with suspicion:

- **YouTube** may ask for a sign-in on some videos, and **X** sometimes refuses. `RESOURCEFUL_COOKIES` is the setting for this.
- **Live image search** sometimes returns unrelated pictures. Resourceful spots this and relies on its
  own image index, which never refuses anyone.
- **The Wayback Machine** cuts off busy networks. `old_page` then looks in a second archive.

## How image search stays free and unlimited

There is no search server to pay for or to run out. Resourceful has its own index of 16.9 million
images, published as small static files at index.resourceful.ink. A search downloads the few files
its words need, and your machine does the matching. Your agent also searches the live web and
opens the pages it finds, to catch what's new.

The index combines [PD12M](https://huggingface.co/datasets/Spawning/PD12M), public domain images,
with the best of [COYO-700M](https://huggingface.co/datasets/kakaobrain/coyo-700m), a crawl of the
open web. The scripts in `scripts/index/` rebuild it. To host your own copy, set `RESOURCEFUL_INDEX` to
its address.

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

`read_site` obeys robots.txt. Web pages, captions and reviews are written by strangers, and some try to
give agents orders; Resourceful tells your agent to treat them as information only.

Images from web search usually belong to someone. The manifest records where each came from; use
`source="open_license"` when you need reuse rights. Only download videos you have the right to, and
follow each site's terms.

MIT licensed.
