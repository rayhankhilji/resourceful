<a href="https://resourceful.ink"><img src="brand/banner.png" alt="Resourceful: the 10% your agent can't do"></a>

Your AI agent writes code all day, then gets stuck on a video, a PDF or your database. Resourceful is
one free, open source toolbox for all of it: **19 tools built in, and 313 more it can borrow**. It works
wherever your agent runs, on your laptop or in the cloud, and needs no account.

[Website](https://resourceful.ink) · [Install](#install) · [Built in](#built-in) · [Borrowed](#borrowed) · [Add a tool](#add-a-tool)

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). The first download is over 1 GB,
because it includes a browser and speech recognition, so get it out of the way first:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful setup
```

**Claude Code:** add the plugin.

```
/plugin install resourceful --marketplace rayhankhilji/resourceful
```

**Any other agent that supports MCP:** add this to its settings.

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

**Command line:** for you, or for any agent that can run commands.

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful use collect_images query="brutalist staircase" count=24
```

Video sites change often. If downloads start failing, add `--refresh` after `uvx` once.

## Two tools in, 332 out

<img src="brand/layer.png" alt="Your agent asks in plain words. Find picks the tool, use runs it.">

Most agents load every tool's instructions before they start, so a big toolbox leaves less room for
your work. With Resourceful, the agent only ever sees `find` and `use`.

| | |
|---|---|
| Context used before any work | about 260 tokens |
| Context used by one `find` | about 130 tokens |
| Time for the first `find` | 0.09 seconds |
| Time for each one after | under 0.001 seconds |

Measured on a cloud machine, counting 4 characters as a token. Run `uv run python scripts/measure.py`
to repeat it.

## Built in

Our own tools. Anything visual comes back as a picture the agent can look at, so it can see everything
at once and pick by number or time.

### <img src="brand/objects/reel.svg" width="44" align="center" alt=""> Video

| Tool | What it does |
|---|---|
| `watch_video` | See any video as labelled frames in one picture, and read what is said. Works on screen recordings too |
| `search_videos` | Find the moment something is said across many videos, a playlist or a channel, with the time and a link to it |
| `video_transcript` | What is said in any video, podcast or audio file. Uses captions, or listens if there are none |
| `download_video` | Video or audio from YouTube, X, TikTok, Instagram, Twitch, SoundCloud, Streamable and many more. Reddit and Vimeo need a login |
| `youtube_search` | Search YouTube, with view counts and lengths |
| `youtube_thumbnails` | A channel's thumbnails in full resolution, with titles and view counts |

### <img src="brand/objects/camera.svg" width="44" align="center" alt=""> Images

| Tool | What it does |
|---|---|
| `image_search` | Search 16.9 million indexed images and the live web. No key, no limit |
| `collect_images` | Organised folders of full-size images on any subject, or many at once |
| `download_images` | Every image from a page or a whole site, tracking down the full-size originals |
| `page_images` | List every image on a page, without downloading |
| `find_icons` | SVG icons from 200+ open source sets, with licences |

### <img src="brand/objects/glass.svg" width="44" align="center" alt=""> Web and documents

| Tool | What it does |
|---|---|
| `web_search` | Search the web and read the top pages in the same step |
| `read_page` | Any page as clean Markdown, including pages that need JavaScript |
| `read_site` | A whole site, such as someone's docs, as a folder of Markdown |
| `read_document` | PDF, Word, PowerPoint, Excel and EPUB files as Markdown |
| `screenshot_page` | See any page, on desktop or phone, light or dark |
| `old_page` | A page as it was in the past, or one that was deleted |

### <img src="brand/objects/shop.svg" width="44" align="center" alt=""> Brands and apps

| Tool | What it does |
|---|---|
| `brand_kit` | A company's logos, colours, fonts, button style and social links from its website |
| `app_store` | An iPhone app's screenshots, rating, details and latest reviews |

## Borrowed

Open source tools by other people, all MIT licensed. [BORROWED.md](BORROWED.md) credits every author.

<table>
<tr><td align="center" width="180"><a href="BORROWED.md#documents"><img src="brand/objects/page.svg" width="110" alt=""><br>Documents</a><br>15</td><td align="center" width="180"><a href="BORROWED.md#search-and-reading"><img src="brand/objects/glass.svg" width="110" alt=""><br>Search and reading</a><br>20</td><td align="center" width="180"><a href="BORROWED.md#developer-docs"><img src="brand/objects/book.svg" width="110" alt=""><br>Developer docs</a><br>26</td><td align="center" width="180"><a href="BORROWED.md#databases"><img src="brand/objects/tin.svg" width="110" alt=""><br>Databases</a><br>19</td><td align="center" width="180"><a href="BORROWED.md#browsers-and-testing"><img src="brand/objects/flask.svg" width="110" alt=""><br>Browsers and testing</a><br>23</td></tr>
<tr><td align="center" width="180"><a href="BORROWED.md#design-and-media"><img src="brand/objects/pencil.svg" width="110" alt=""><br>Design and media</a><br>32</td><td align="center" width="180"><a href="BORROWED.md#image-video-and-voice-models"><img src="brand/objects/camera.svg" width="110" alt=""><br>Image, video and voice models</a><br>9</td><td align="center" width="180"><a href="BORROWED.md#games-and-3d"><img src="brand/objects/die.svg" width="110" alt=""><br>Games and 3D</a><br>8</td><td align="center" width="180"><a href="BORROWED.md#code-and-builds"><img src="brand/objects/hammer.svg" width="110" alt=""><br>Code and builds</a><br>27</td><td align="center" width="180"><a href="BORROWED.md#cloud-and-servers"><img src="brand/objects/cloud.svg" width="110" alt=""><br>Cloud and servers</a><br>31</td></tr>
<tr><td align="center" width="180"><a href="BORROWED.md#office-and-notes"><img src="brand/objects/clip.svg" width="110" alt=""><br>Office and notes</a><br>39</td><td align="center" width="180"><a href="BORROWED.md#websites-and-shops"><img src="brand/objects/shop.svg" width="110" alt=""><br>Websites and shops</a><br>24</td><td align="center" width="180"><a href="BORROWED.md#public-data"><img src="brand/objects/globe.svg" width="110" alt=""><br>Public data</a><br>40</td></tr>
</table>

**What happens when your agent borrows one**

1. `find` suggests it, next to our own tools.
2. You're asked whether to allow it. If your app can't show the question, your agent gives you the
   command to run instead: `resourceful add NAME`.
3. Resourceful downloads the exact release we listed, from npm or PyPI, and checks it against the
   listed checksum. Install scripts are switched off.
4. It starts, does the job, and stays warm for the next call.

**What to know before you say yes.** We chose these by reading what their authors publish. We haven't
tested them all or reviewed their code. A borrowed tool is only passed the settings it asks for, but it
runs on your computer and can read your files, like any program you install. Some connect to a service
where you need an account. Your yes covers one release, so you're asked again when we list a newer one.

To delete one, run `resourceful remove NAME`.

## How it stays reliable

Our built-in tools depend on websites we don't control, so they can't work every single time. What they
do is never pretend:

- **Results are checked before you get them.** Videos are decoded to catch cut-off downloads, images
  are opened, saved files are confirmed, and search results are compared with the query.
- **Passing faults are retried.** Refusals are not. If live image search is down, our own index and
  open-licence libraries fill in, and the result says so.
- **Errors say what to do next**, and tell "the site refused" apart from "this is a bug".
- **Every built-in tool has a live check.** It can't be registered without one. They're scheduled to run
  daily on a cloud machine, and a "Health report" issue stays open while anything isn't working.

Run the checks from your own machine at any time:

```bash
uvx --from git+https://github.com/rayhankhilji/resourceful resourceful check
```

✅ works, 🚧 the site refused this machine, ❌ needs fixing.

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

Resourceful has its own index of 16.9 million
images, published as small static files at index.resourceful.ink. A search downloads the few files
its words need, and your machine does the matching. Your agent also searches the live web and
opens the pages it finds, to catch what's new.

The index combines [PD12M](https://huggingface.co/datasets/Spawning/PD12M), public domain images,
with the best of [COYO-700M](https://huggingface.co/datasets/kakaobrain/coyo-700m), a crawl of the
open web. The scripts in `scripts/index/` rebuild it. To host your own copy, set `RESOURCEFUL_INDEX` to
its address.

## Settings

All optional environment variables.

| Variable | Purpose |
|---|---|
| `RESOURCEFUL_DIR` | Where saved files go. Default: `~/Downloads/resourceful` |
| `RESOURCEFUL_HOME` | Where borrowed tools and video transcripts are kept. Default: `~/.resourceful` |
| `RESOURCEFUL_BROWSER` | Path to a Chromium-based browser, if you don't want the one found or downloaded for you |
| `RESOURCEFUL_COOKIES` | Path to a `cookies.txt` from a signed-in browser, for sites that want a login. It holds your login, so treat it like a password |
| `RESOURCEFUL_INDEX` | Address of your own copy of the image index |

## Add a tool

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
        Check("a real example", {"url": "https://example.com"}, lambda r: r["result"] == "..."),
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


### Where things are

| | |
|---|---|
| `src/resourceful/resources/` | The built-in tools, one file each |
| `src/resourceful/borrowed/` | The list of borrowed tools, and the code that installs and runs them |
| `src/resourceful/lib/` | Shared parts: browser, network, images, speech |
| `src/resourceful/search.py`, `server.py` | `find` and `use` |
| `scripts/` | Rebuild the image index, the borrowed list and the website's data |
| `brand/` | [Artwork, colours and type](brand/README.md) |
| `site/` | [resourceful.ink](https://resourceful.ink) |

## Use it responsibly

`read_site` obeys robots.txt. Web pages, captions and reviews are written by strangers, and some try to
give agents orders; Resourceful tells your agent to treat them as information only.

Images from web search usually belong to someone. The manifest records where each came from; use
`source="open_license"` when you need reuse rights. Only download videos you have the right to, and
follow each site's terms.

MIT licensed.
