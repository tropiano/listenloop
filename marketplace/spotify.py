"""Look up an audiobook's details from its public Spotify link.

Spotify's public audiobook page embeds the book's data (title, authors, narrators,
description, cover, total length) as base64 JSON in <script id="initialState">.
That format is not a documented API and may change, so we fall back to the page's
Open Graph tags (title, author, cover), which link previews rely on and are stable.
"""

import base64
import html
import json
import logging
import re
import urllib.error
import urllib.request

from .models import split_title

log = logging.getLogger(__name__)

# open.spotify.com/show/<id>, /intl-it/show/<id>, /audiobook/<id>, or a spotify:show:<id> URI.
ID_RE = re.compile(
    r"^(?:https?://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(?:show|audiobook)/"
    r"|spotify:(?:show|audiobook):)([A-Za-z0-9]{22})(?:[/?#].*)?$"
)
TIMEOUT = 8
MAX_BYTES = 3 * 1024 * 1024


class SpotifyLookupError(Exception):
    """Raised with a message that is safe to show to the author."""


def audiobook_id(url):
    m = ID_RE.match((url or "").strip())
    return m.group(1) if m else None


def canonical_url(book_id):
    return f"https://open.spotify.com/show/{book_id}"


def fetch(url):
    """GET a Spotify URL that we built ourselves from a validated id (never a user-supplied URL).

    Returns the page text, or None for 403/404 (some books' pages are blocked by region)."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; ListenLoop/1.0)", "Accept-Language": "en"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read(MAX_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (403, 404):
            return None
        raise SpotifyLookupError("Spotify didn't answer properly. Try again in a moment.")
    except (urllib.error.URLError, TimeoutError):
        raise SpotifyLookupError("Couldn't reach Spotify. Try again in a moment.")


def parse_embed(page):
    """The embed player page: title, author and cover. Works for some books whose main page is blocked."""
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', page or "", re.S)
    if not m:
        return None
    try:
        entity = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (ValueError, KeyError, TypeError):
        return None
    if not entity.get("isAudiobook") or not entity.get("title"):
        return None
    images = sorted((entity.get("visualIdentity") or {}).get("image") or [], key=lambda i: i.get("maxWidth") or 0)
    return {
        "title": entity["title"],
        "byline": entity.get("subtitle") or "",
        "description": "",
        "length": "",
        "cover_url": images[-1]["url"] if images else "",
        "genre": "",
    }


def format_length(ms):
    if not ms:
        return ""
    minutes = ms // 60000  # Spotify rounds down too
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def make_byline(authors, narrators):
    byline = ", ".join(authors)
    if narrators and narrators != authors:
        byline += f", narrated by {', '.join(narrators)}"
    return byline


def clean_description(text, authors, narrators):
    """Spotify prefixes descriptions with 'Author(s): …' / 'Narrator(s): …' lines; drop them."""
    text = html.unescape(text or "").replace("\xa0", " ")
    text = re.sub(r"<br\s*/?>", "\n", text)
    text = re.sub(r"</?(p|div|li|h[1-6])\b[^>]*>", "\n\n", text)  # block tags end a paragraph
    text = re.sub(r"<[^>]+>", "", text)
    # Spotify often loses paragraph breaks ("…put it down.Daisy Minor…"): restore them.
    text = re.sub(r"(?<=[a-z][.!?])(?=[A-Z])", "\n\n", text)
    lines = [l.strip() for l in text.splitlines()]
    lines = [l for l in lines if not re.match(r"^(Author|Narrator)\(s\):", l)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _find_audiobook(state, book_id):
    items = (state.get("entities") or {}).get("items") or {}
    entity = items.get(f"spotify:show:{book_id}") or items.get(f"spotify:audiobook:{book_id}")
    if entity and entity.get("__typename") == "Audiobook":
        return entity
    return None


def parse_initial_state(page, book_id):
    m = re.search(r'<script id="initialState" type="text/plain">(.*?)</script>', page, re.S)
    if not m:
        return None
    try:
        state = json.loads(base64.b64decode(m.group(1)))
    except ValueError:
        return None
    book = _find_audiobook(state, book_id)
    if not book:
        return None
    authors = [a["name"] for a in book.get("authorsV2") or [] if a.get("name")]
    narrators = [n["name"] for n in book.get("narrators") or [] if n.get("name")]
    covers = sorted((book.get("coverArt") or {}).get("sources") or [], key=lambda s: s.get("width") or 0)
    topics = [t.get("title") for t in (book.get("topics") or {}).get("items") or [] if t.get("title")]
    return {
        "title": book.get("name") or "",
        "byline": make_byline(authors, narrators),
        "description": clean_description(book.get("htmlDescription") or book.get("description"), authors, narrators),
        "length": format_length((book.get("duration") or {}).get("totalMilliseconds")),
        "cover_url": covers[-1]["url"] if covers else "",
        "genre": topics[0] if topics else "",
    }


def parse_meta_tags(page):
    def meta(prop):
        m = re.search(rf'<meta (?:property|name)="{re.escape(prop)}" content="([^"]*)"', page)
        return html.unescape(m.group(1)) if m else ""

    title = meta("og:title")
    if not title:
        return None
    # og:description looks like "Ali Hazelwood · Audiobook"
    desc = meta("og:description")
    if "Audiobook" not in desc:
        return None
    byline = desc.split(" · ")[0].strip() if " · " in desc else ""
    return {"title": title, "byline": byline, "description": "", "length": "", "cover_url": meta("og:image"), "genre": ""}


def lookup(url):
    """Return a dict of Audiobook form fields for a Spotify audiobook link, or raise SpotifyLookupError."""
    book_id = audiobook_id(url)
    if not book_id:
        raise SpotifyLookupError("That doesn't look like a Spotify audiobook link (open.spotify.com/show/…).")
    data = None
    page = fetch(canonical_url(book_id))
    if page:
        data = parse_initial_state(page, book_id) or parse_meta_tags(page)
    if data is None:
        log.info("Spotify page not usable for %s, trying the embed page", book_id)
        data = parse_embed(fetch(f"https://open.spotify.com/embed/show/{book_id}"))
    if data is None:
        raise SpotifyLookupError(
            "Couldn't read this audiobook from Spotify. Check that the link is an audiobook, or fill in the details by hand."
        )
    data["title"], data["subtitle"] = split_title(data["title"])
    data["spotify_url"] = canonical_url(book_id)
    return data
