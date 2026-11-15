"""Fetching, parsing and storing feeds."""
import asyncio
import calendar
import hashlib
import html
import logging
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET

import feedparser
import httpx
import nh3

from .db import db

log = logging.getLogger("reader.feeds")

USER_AGENT = "Mozilla/5.0 (compatible; NAS-Reader/1.0; +https://github.com/)"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MAX_CONCURRENCY = 8
FEED_CONTENT_TYPES = ("xml", "rss", "atom", "rdf", "json")

ALLOWED_TAGS = set(nh3.ALLOWED_TAGS) | {"figure", "figcaption", "picture", "source", "video", "audio", "iframe"}
ALLOWED_ATTRS = {k: set(v) for k, v in nh3.ALLOWED_ATTRIBUTES.items()}
ALLOWED_ATTRS.setdefault("img", set()).update({"src", "srcset", "alt", "title", "width", "height", "loading"})
ALLOWED_ATTRS.setdefault("source", set()).update({"src", "srcset", "type", "media"})
ALLOWED_ATTRS.setdefault("video", set()).update({"src", "controls", "poster", "width", "height"})
ALLOWED_ATTRS.setdefault("audio", set()).update({"src", "controls"})
ALLOWED_ATTRS.setdefault("iframe", set()).update({"src", "width", "height", "allowfullscreen"})
ALLOWED_ATTRS.setdefault("a", set()).update({"href", "title"})
ALLOWED_ATTRS["a"].discard("rel")


class FeedError(Exception):
    pass


# --------------------------------------------------------------------------- helpers

def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, text/html;q=0.8, */*;q=0.5"},
    )


def sanitize(content: str) -> str:
    if not content:
        return ""
    return nh3.clean(
        content,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRS,
        link_rel="noopener noreferrer nofollow",
        url_schemes={"http", "https", "mailto"},
        set_tag_attribute_values={
            "iframe": {"sandbox": "allow-scripts allow-same-origin allow-popups allow-presentation"},
            "img": {"loading": "lazy"},
        },
    )


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_IMG_RE = re.compile(r"""<img[^>]+src=["']([^"']+)["']""", re.I)


def to_text(content: str, limit: int = 400) -> str:
    text = html.unescape(_TAG_RE.sub(" ", content or ""))
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _entry_time(e) -> int:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = e.get(key)
        if t:
            try:
                return int(calendar.timegm(t))
            except (TypeError, ValueError, OverflowError):
                pass
    return int(time.time())


def _entry_content(e) -> str:
    if e.get("content"):
        best = max(e.content, key=lambda c: len(c.get("value") or ""))
        if best.get("value"):
            return best.value
    return e.get("summary") or e.get("description") or ""


def _entry_image(e, raw_content: str) -> str | None:
    for m in e.get("media_thumbnail") or []:
        if m.get("url"):
            return m["url"]
    for m in e.get("media_content") or []:
        if m.get("url") and (m.get("medium") == "image" or (m.get("type") or "").startswith("image")):
            return m["url"]
    for enc in e.get("enclosures") or []:
        if (enc.get("type") or "").startswith("image") and enc.get("href"):
            return enc["href"]
    for link in e.get("links") or []:
        if (link.get("type") or "").startswith("image") and link.get("href"):
            return link["href"]
    m = _IMG_RE.search(raw_content or "")
    if m and not m.group(1).startswith("data:"):
        return html.unescape(m.group(1))
    return None


def _entry_guid(e) -> str:
    guid = e.get("id") or e.get("link")
    if not guid:
        guid = hashlib.sha1(f"{e.get('title','')}|{e.get('published','')}".encode()).hexdigest()
    return guid[:1000]


def parse_entries(parsed) -> list[dict]:
    now = int(time.time())
    out = []
    for e in parsed.entries:
        raw = _entry_content(e)
        content = sanitize(raw)
        title = to_text(e.get("title") or "", 500) or to_text(raw, 80) or "(ohne Titel)"
        image = _entry_image(e, raw)
        if image and not image.startswith(("http://", "https://")):
            image = urljoin(e.get("link") or "", image) if e.get("link") else None
        out.append({
            "guid": _entry_guid(e),
            "url": e.get("link"),
            "title": title,
            "author": e.get("author"),
            "summary": to_text(raw),
            "content": content,
            "image": image,
            "published": min(_entry_time(e), now),
            "fetched": now,
        })
    return out


def looks_like_feed(parsed) -> bool:
    return bool(parsed.entries) or bool(parsed.feed.get("title") and parsed.get("version"))


# --------------------------------------------------------------------------- discovery

_FEEDISH_RE = re.compile(r"(rss|atom|feed)[^/]*\.(xml|rss|atom)$|/(rss|feed|atom)/?$|[?&]feed=|\.rss$", re.I)


class _LinkFinder(HTMLParser):
    def __init__(self):
        super().__init__()
        self.feeds: list[tuple[str, str]] = []
        self.icons: list[str] = []
        self.anchors: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "a":
            href = a.get("href", "")
            if _FEEDISH_RE.search(href) and len(self.anchors) < 20:
                self.anchors.append(href)
            return
        if tag != "link":
            return
        rel = a.get("rel", "").lower().split()
        typ = a.get("type", "").lower()
        if "alternate" in rel and any(t in typ for t in ("rss", "atom", "feed+json", "rdf")) and a.get("href"):
            self.feeds.append((a["href"], a.get("title", "")))
        if "icon" in rel and a.get("href"):
            self.icons.append(a["href"])


def find_links(page: str, base: str) -> _LinkFinder:
    finder = _LinkFinder()
    try:
        finder.feed(page)
    except Exception:  # broken HTML – keep what we found
        pass
    finder.feeds = [(urljoin(base, h), t) for h, t in finder.feeds]
    finder.icons = [urljoin(base, h) for h in finder.icons]
    finder.anchors = [urljoin(base, h) for h in finder.anchors]
    return finder


async def discover(url: str) -> tuple[str, object]:
    """Return (feed_url, parsed_feed) for a feed URL or a website URL."""
    url = url.strip()
    if not urlparse(url).scheme:
        url = "https://" + url
    async with client() as c:
        try:
            r = await c.get(url)
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise FeedError(f"Konnte {url} nicht laden: {exc}") from exc
        parsed = await asyncio.to_thread(feedparser.parse, r.content, response_headers={"content-location": str(r.url)})
        if looks_like_feed(parsed):
            return str(r.url), parsed
        links = find_links(r.text, str(r.url))
        candidates = [h for h, _ in links.feeds]
        base = f"{r.url.scheme}://{r.url.host}"
        name = r.url.host.removeprefix("www.").split(".")[0]
        candidates += [urljoin(base, p) for p in ("/feed", "/rss", "/feed.xml", "/rss.xml", "/atom.xml", "/index.xml",
                                                   f"/rss/{name}-atom.xml", f"/rss/{name}.rdf")]
        # links in the page body that look like feeds (e.g. heise.de only links its feeds this way)
        same_site = [h for h in links.anchors if urlparse(h).netloc.endswith(r.url.host.removeprefix("www."))]
        candidates += same_site[:10]
        seen = set()
        for cand in candidates:
            if cand in seen:
                continue
            seen.add(cand)
            try:
                r2 = await c.get(cand)
                if r2.status_code != 200:
                    continue
            except httpx.HTTPError:
                continue
            parsed = await asyncio.to_thread(feedparser.parse, r2.content, response_headers={"content-location": str(r2.url)})
            if looks_like_feed(parsed):
                return str(r2.url), parsed
    raise FeedError("Unter dieser Adresse wurde kein RSS- oder Atom-Feed gefunden.")


# --------------------------------------------------------------------------- storing

def store_entries(feed_id: int, entries: list[dict]) -> int:
    if not entries:
        return 0
    with db() as conn:
        count = "SELECT COUNT(*) FROM entries WHERE feed_id = ?"
        before = conn.execute(count, (feed_id,)).fetchone()[0]
        conn.executemany(
            """INSERT INTO entries(feed_id, guid, url, title, author, summary, content, image, published, fetched)
               VALUES(:feed_id, :guid, :url, :title, :author, :summary, :content, :image, :published, :fetched)
               ON CONFLICT(feed_id, guid) DO UPDATE SET
                   title=excluded.title, url=excluded.url, author=excluded.author,
                   summary=excluded.summary, content=excluded.content,
                   image=COALESCE(excluded.image, entries.image)
               WHERE entries.content != excluded.content OR entries.title != excluded.title""",
            [dict(e, feed_id=feed_id) for e in entries],
        )
        return conn.execute(count, (feed_id,)).fetchone()[0] - before


def add_feed(feed_url: str, parsed, category_id: int | None, title: str | None = None) -> int:
    f = parsed.feed
    with db() as conn:
        row = conn.execute("SELECT id FROM feeds WHERE url = ?", (feed_url,)).fetchone()
        if row:
            raise FeedError("Dieser Feed ist bereits abonniert.")
        cur = conn.execute(
            "INSERT INTO feeds(url, title, site_url, category_id, last_fetched) VALUES(?,?,?,?,?)",
            (feed_url, title or to_text(f.get("title") or "", 200) or urlparse(feed_url).netloc,
             f.get("link") or f"{urlparse(feed_url).scheme}://{urlparse(feed_url).netloc}",
             category_id, int(time.time())),
        )
        feed_id = cur.lastrowid
    store_entries(feed_id, parse_entries(parsed))
    return feed_id


# --------------------------------------------------------------------------- refreshing

async def fetch_icon(c: httpx.AsyncClient, feed: dict) -> None:
    site = feed["site_url"] or feed["url"]
    p = urlparse(site)
    candidates = []
    try:
        r = await c.get(site)
        if r.status_code == 200 and "html" in r.headers.get("content-type", ""):
            candidates += find_links(r.text, str(r.url)).icons
    except httpx.HTTPError:
        pass
    candidates.append(f"{p.scheme}://{p.netloc}/favicon.ico")
    icon, icon_type = None, None
    for cand in candidates:
        try:
            r = await c.get(cand)
        except httpx.HTTPError:
            continue
        ctype = r.headers.get("content-type", "").split(";")[0]
        if r.status_code == 200 and r.content and len(r.content) < 512_000 and ("image" in ctype or cand.endswith(".ico")):
            icon, icon_type = r.content, ctype if "image" in ctype else "image/x-icon"
            break
    with db() as conn:
        conn.execute("UPDATE feeds SET icon=?, icon_type=?, icon_fetched=? WHERE id=?",
                     (icon, icon_type, int(time.time()), feed["id"]))


async def refresh_feed(c: httpx.AsyncClient, feed: dict, force: bool = False) -> int:
    headers = {}
    if not force:
        if feed["etag"]:
            headers["If-None-Match"] = feed["etag"]
        if feed["last_modified"]:
            headers["If-Modified-Since"] = feed["last_modified"]
    now = int(time.time())
    try:
        r = await c.get(feed["url"], headers=headers)
        if r.status_code == 304:
            with db() as conn:
                conn.execute("UPDATE feeds SET last_fetched=?, last_error=NULL, error_count=0 WHERE id=?", (now, feed["id"]))
            return 0
        r.raise_for_status()
        parsed = await asyncio.to_thread(feedparser.parse, r.content, response_headers={"content-location": str(r.url)})
        if not looks_like_feed(parsed):
            raise FeedError("Antwort ist kein gültiger Feed")
        entries = await asyncio.to_thread(parse_entries, parsed)
        new = await asyncio.to_thread(store_entries, feed["id"], entries)
        with db() as conn:
            conn.execute(
                """UPDATE feeds SET last_fetched=?, last_error=NULL, error_count=0, etag=?, last_modified=?,
                   site_url=COALESCE(site_url, ?),
                   title=CASE WHEN title = '' OR title = url THEN COALESCE(NULLIF(?, ''), title) ELSE title END
                   WHERE id=?""",
                (now, r.headers.get("etag"), r.headers.get("last-modified"), parsed.feed.get("link"),
                 to_text(parsed.feed.get("title") or "", 200), feed["id"]),
            )
        feed["site_url"] = feed["site_url"] or parsed.feed.get("link")
        if feed["icon_fetched"] is None or now - feed["icon_fetched"] > 30 * 86400:
            await fetch_icon(c, feed)
        return new
    except Exception as exc:  # noqa: BLE001 – record any failure on the feed
        log.warning("Feed %s failed: %s", feed["url"], exc)
        with db() as conn:
            conn.execute("UPDATE feeds SET last_fetched=?, last_error=?, error_count=error_count+1 WHERE id=?",
                         (now, str(exc)[:500], feed["id"]))
        return 0


_refresh_lock = asyncio.Lock()


async def refresh_all(feed_ids: list[int] | None = None, force: bool = False) -> int:
    async with _refresh_lock:
        with db() as conn:
            if feed_ids:
                q = f"SELECT * FROM feeds WHERE id IN ({','.join('?' * len(feed_ids))})"
                feeds = [dict(r) for r in conn.execute(q, feed_ids)]
            else:
                feeds = [dict(r) for r in conn.execute("SELECT * FROM feeds")]
        sem = asyncio.Semaphore(MAX_CONCURRENCY)
        async with client() as c:
            async def one(f):
                async with sem:
                    return await refresh_feed(c, f, force)
            results = await asyncio.gather(*(one(f) for f in feeds))
        return sum(results)


def cleanup(retention_days: int) -> int:
    if retention_days <= 0:
        return 0
    cutoff = int(time.time()) - retention_days * 86400
    with db() as conn:
        # keep the newest 50 entries of each feed so the feed never looks empty
        cur = conn.execute(
            """DELETE FROM entries WHERE read = 1 AND starred = 0 AND published < ?
               AND id NOT IN (SELECT id FROM (
                   SELECT id, ROW_NUMBER() OVER (PARTITION BY feed_id ORDER BY published DESC) rn FROM entries
               ) WHERE rn <= 50)""",
            (cutoff,),
        )
        return cur.rowcount


# --------------------------------------------------------------------------- OPML

def parse_opml(data: bytes) -> list[tuple[str, str, str | None]]:
    """Return list of (url, title, category)."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FeedError(f"Ungültige OPML-Datei: {exc}") from exc
    body = root.find("body")
    if body is None:
        raise FeedError("Ungültige OPML-Datei: kein <body>")
    result = []

    def walk(node, category):
        for o in node.findall("outline"):
            url = o.get("xmlUrl")
            title = o.get("title") or o.get("text") or ""
            if url:
                result.append((url, title, category))
            else:
                walk(o, title or category)

    walk(body, None)
    return result


def build_opml() -> str:
    with db() as conn:
        cats = conn.execute("SELECT * FROM categories ORDER BY position, name").fetchall()
        feeds = conn.execute("SELECT * FROM feeds ORDER BY title COLLATE NOCASE").fetchall()
    root = ET.Element("opml", version="2.0")
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = "NAS Reader Abonnements"
    body = ET.SubElement(root, "body")

    def outline(parent, f):
        ET.SubElement(parent, "outline", type="rss", text=f["title"], title=f["title"],
                      xmlUrl=f["url"], htmlUrl=f["site_url"] or "")

    for cat in cats:
        node = ET.SubElement(body, "outline", text=cat["name"], title=cat["name"])
        for f in feeds:
            if f["category_id"] == cat["id"]:
                outline(node, f)
    for f in feeds:
        if f["category_id"] is None:
            outline(body, f)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
