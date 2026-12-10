# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "mcp==1.30.0",
#   "httpx==0.28.1",
# ]
# ///
"""Blog reader MCP server for voice assistants.

Reads one fixed WordPress blog through its REST API (no arbitrary URLs, so
nothing can be pointed at the LAN) and returns plain text that can be spoken.
The model never sees the whole archive: it browses or searches a few titles at
a time, then reads one post in speakable chunks.

  latest_posts  newest posts first, a page at a time (page 2 goes further back)
  find_posts    search the whole archive, optionally limited to one year
  read_post     one post, by id, title words or "latest", about 220 words per call

Env: BLOG_API_URL (required, e.g. https://public-api.wordpress.com/wp/v2/sites/<site>),
optional BLOG_NAME, BLOG_TZ.
"""

import html
import os
import re
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from mcp.server.fastmcp import FastMCP

API = os.environ["BLOG_API_URL"].rstrip("/")
BLOG_NAME = os.environ.get("BLOG_NAME", "").strip() or "the"
TZ = ZoneInfo(os.environ.get("BLOG_TZ", "Europe/London"))
TIMEOUT = httpx.Timeout(8.0)
CACHE_TTL = 600
CACHE_MAX = 64
PAGE_SIZE = 8
CHUNK_WORDS = 220
WORDS_PER_MINUTE = 150  # comfortable speaking pace
FIELDS = "id,date_gmt,title,content"

SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "figure", "form"}
BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
              "blockquote", "tr"}
LATEST_WORDS = {"", "latest", "newest", "last", "recent", "new", "most recent", "current"}
STOP_WORDS = {"the", "a", "an", "post", "blog", "called", "about", "one", "titled", "named"}
SPEECH_CHARS = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "…": "...", " ": " ",
})

mcp = FastMCP("blog")
_cache: dict[tuple, tuple[float, tuple[Any, dict]]] = {}


class _NoSuchPage(Exception):
    """Page number past the end of the archive."""


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        if tag in BLOCK_TAGS:
            self.out.append("\n\n")

    def handle_startendtag(self, tag, attrs):
        if tag in BLOCK_TAGS:
            self.out.append("\n\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self.skip:
            self.skip -= 1
        if tag in BLOCK_TAGS:
            self.out.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def _speakable(text: str) -> str:
    """Plain Latin text: curly punctuation straightened, emoji, symbols and
    footnote asterisks dropped (a voice would read them out)."""
    return re.sub(r"[^\x00-ɏ]|[*`]", "", text.translate(SPEECH_CHARS))


def _to_text(markup: str) -> list[str]:
    """HTML to a list of plain-text paragraphs."""
    parser = _Text()
    parser.feed(markup)
    parser.close()
    text = _speakable("".join(parser.out))
    paras = (re.sub(r"\s+", " ", p).strip() for p in text.split("\n\n"))
    return [p for p in paras if p]


def _chunks(paragraphs: list[str]) -> list[str]:
    """Group paragraphs into chunks of about CHUNK_WORDS, splitting long ones on sentences."""
    units: list[str] = []
    for para in paragraphs:
        if len(para.split()) <= CHUNK_WORDS:
            units.append(para)
        else:
            units.extend(s for s in re.split(r"(?<=[.!?])\s+", para) if s)
    chunks: list[str] = []
    current: list[str] = []
    count = 0
    for unit in units:
        words = len(unit.split())
        if current and count + words > CHUNK_WORDS:
            chunks.append(" ".join(current))
            current, count = [], 0
        current.append(unit)
        count += words
    if current:
        chunks.append(" ".join(current))
    return chunks


def _post(item: dict) -> dict:
    title = " ".join(_speakable(html.unescape(re.sub(r"<[^>]+>", "", item["title"]["rendered"]))).split())
    try:
        posted = datetime.fromisoformat(item["date_gmt"]).replace(tzinfo=UTC).astimezone(TZ)
    except (KeyError, ValueError):
        posted = None
    paragraphs = _to_text(item.get("content", {}).get("rendered", ""))
    return {
        "id": item["id"],
        "title": title or "Untitled",
        "date": posted,
        "chunks": _chunks(paragraphs),
        "words": sum(len(p.split()) for p in paragraphs),
    }


async def _get(path: str, **params) -> tuple[Any, dict] | str:
    """Cached API GET returning (json, headers), or a speakable error string.
    A stale copy beats a failure. Raises _NoSuchPage past the last page."""
    key = (path, tuple(sorted(params.items())))
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
            resp = await client.get(
                f"{API}{path}", params=params, headers={"User-Agent": "blog-voice-mcp/1.0"}
            )
        if resp.status_code == 400 and "invalid_page_number" in resp.text:
            raise _NoSuchPage
        if resp.status_code == 404:
            return ({}, {"status": "404"})
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        value = (resp.json(), dict(resp.headers))
    except (httpx.HTTPError, ValueError) as err:
        if hit:
            return hit[1]
        return f"The blog could not be reached right now ({type(err).__name__})."
    if len(_cache) >= CACHE_MAX:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (time.monotonic(), value)
    return value


async def _list(page: int, per_page: int, search: str = "", year: int = 0):
    """(posts, total, error). posts is empty past the last page."""
    params = {"per_page": per_page, "page": max(1, page), "_fields": FIELDS}
    if search:
        params["search"] = search
    if year:
        params["after"] = f"{year}-01-01T00:00:00"
        params["before"] = f"{year + 1}-01-01T00:00:00"
    try:
        got = await _get("/posts", **params)
    except _NoSuchPage:
        return [], 0, None
    if isinstance(got, str):
        return [], 0, got
    data, headers = got
    total = int({k.lower(): v for k, v in headers.items()}.get("x-wp-total", len(data)))
    return [_post(i) for i in data], total, None


def _when(post: dict) -> str:
    d = post["date"]
    return f"{d.day} {d:%B %Y}" if d else "date unknown"


def _minutes(post: dict) -> int:
    return max(1, round(post["words"] / WORDS_PER_MINUTE))


def _line(post: dict) -> str:
    return (
        f"{post['id']}: {post['title']}, posted {_when(post)}, "
        f"about {_minutes(post)} minutes to read aloud."
    )


async def _page_of_posts(
    page: int, per_page: int, search: str = "", year: int = 0, what: str = "newest first"
) -> str:
    posts, total, err = await _list(page, per_page, search, year)
    if err:
        return err
    scope = f"in {year}" if year else "in all"
    if not posts:
        if page > 1:
            return f"There are no more posts: only {total} {scope}."
        return f"No posts found{' for ' + repr(search) if search else ''}{' in ' + str(year) if year else ''}."
    first = (page - 1) * per_page + 1
    last = first + len(posts) - 1
    noun = f"posts match '{search}'" if search else f"posts {scope}"
    lines = [
        f"Source: {BLOG_NAME} blog. {total} {noun}, {what}. Showing {first} to {last}.",
        *(_line(p) for p in posts),
    ]
    lines.append(
        f"More: call again with page {page + 1}."
        if last < total
        else "That is the end of the list."
    )
    return "\n".join(lines)


async def _resolve(post: str) -> dict | list[dict] | str | None:
    """A post, a list of candidates when the words do not clearly name one,
    an error string, or None when an id does not exist."""
    key = post.strip().lower()
    if key in LATEST_WORDS:
        posts, _, err = await _list(1, 1)
        return err or (posts[0] if posts else None)
    if key.isdigit():
        got = await _get(f"/posts/{int(key)}", _fields=FIELDS)
        if isinstance(got, str):
            return got
        data, _ = got
        return _post(data) if data.get("id") else None
    words = [w for w in re.findall(r"[a-z0-9']+", key) if w not in STOP_WORDS] or re.findall(
        r"[a-z0-9']+", key
    )
    posts, _, err = await _list(1, 10, search=" ".join(words))
    if err:
        return err
    query = set(words)
    scored = sorted(
        ((len(query & set(re.findall(r"[a-z0-9']+", p["title"].lower()))), p) for p in posts),
        key=lambda s: -s[0],  # stable: ties keep the API's relevance order
    )
    if scored and scored[0][0] >= max(1, len(query) // 2 + len(query) % 2):
        return scored[0][1]
    return [p for _, p in scored[:5]] or None


@mcp.tool()
async def latest_posts(count: int = 5, page: int = 1) -> str:
    """List blog posts newest first, each with its id, title, date and roughly how
    long it takes to read aloud. Use this when the user asks what has been posted
    lately. count is how many to list (up to 8); call again with page 2, 3 and so on
    to go further back. To read one, call read_post with its id."""
    count = max(1, min(count, PAGE_SIZE))
    return await _page_of_posts(page, count)


@mcp.tool()
async def find_posts(search: str = "", year: int = 0, page: int = 1) -> str:
    """Find posts anywhere in the whole blog archive. search is a few words about
    the topic or title (the best matches come first, and the words may match the
    body of the post, not just the title). year limits it to one year, for example
    2019. With neither, it lists everything newest first. Each result has an id for
    read_post. Pick the post that fits, and ask the user only if several fit equally.
    If the result says more follows, call again with the next page."""
    return await _page_of_posts(
        page, PAGE_SIZE, search.strip(), year,
        what="best matches first" if search.strip() else "newest first",
    )


@mcp.tool()
async def read_post(post: str = "latest", part: int = 1) -> str:
    """Get the text of one blog post to read aloud, in parts of about two minutes.
    post is the id from latest_posts or find_posts (best), a few words from the
    title, or "latest" for the newest post. Read the returned text out word for
    word. part starts at 1; when the result says more follows and the user wants
    it, call again with the same post and the next part."""
    found = await _resolve(post)
    if isinstance(found, str):
        return found
    if found is None:
        return f"No post matched '{post}'. Try find_posts to search the archive."
    if isinstance(found, list):
        options = "; ".join(f"{p['id']}: {p['title']}" for p in found)
        return f"No title clearly matched '{post}'. Closest posts: {options}. Ask which one, then call read_post with its id."
    chunks = found["chunks"]
    if not chunks:
        return f"The post '{found['title']}' has no readable text."
    total = len(chunks)
    if not 1 <= part <= total:
        return f"'{found['title']}' only has {total} part{'s' if total != 1 else ''}."
    header = f"Source: {BLOG_NAME} blog. '{found['title']}' (id {found['id']}), posted {_when(found)}."
    if total > 1:
        header += f" Part {part} of {total}."
    footer = (
        f"More follows: offer to read part {part + 1}."
        if part < total
        else "That is the end of the post."
    )
    return f"{header}\n\n{chunks[part - 1]}\n\n{footer}"


if __name__ == "__main__":
    mcp.run()
