"""NAS Reader – a small self-hosted RSS reader."""
import asyncio
import base64
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import feeds as F
from .db import db, init_db

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("reader")

REFRESH_MINUTES = int(os.environ.get("REFRESH_INTERVAL_MINUTES", "30"))
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "90"))
AUTH_USER = os.environ.get("READER_USER", "admin")
AUTH_PASSWORD = os.environ.get("READER_PASSWORD", "")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


async def scheduler():
    await asyncio.sleep(5)
    while True:
        try:
            new = await F.refresh_all()
            removed = await asyncio.to_thread(F.cleanup, RETENTION_DAYS)
            log.info("Refresh done: %d new entries, %d old entries removed", new, removed)
        except Exception:  # noqa: BLE001
            log.exception("Scheduled refresh failed")
        await asyncio.sleep(max(REFRESH_MINUTES, 5) * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(scheduler()) if REFRESH_MINUTES > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="NAS Reader", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if AUTH_PASSWORD and request.url.path != "/healthz":
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, AUTH_USER) and secrets.compare_digest(pw, AUTH_PASSWORD)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return PlainTextResponse("Anmeldung erforderlich", 401, {"WWW-Authenticate": 'Basic realm="NAS Reader"'})
    return await call_next(request)


@app.exception_handler(F.FeedError)
async def feed_error(_, exc: F.FeedError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.get("/healthz")
def healthz():
    return {"ok": True}


# --------------------------------------------------------------------------- categories

class CategoryIn(BaseModel):
    name: str


@app.get("/api/categories")
def list_categories():
    with db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM categories ORDER BY position, name COLLATE NOCASE")]


def get_or_create_category(conn, name: str | None) -> int | None:
    name = (name or "").strip()
    if not name:
        return None
    row = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
    if row:
        return row["id"]
    pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM categories").fetchone()[0]
    return conn.execute("INSERT INTO categories(name, position) VALUES(?, ?)", (name, pos)).lastrowid


@app.post("/api/categories")
def create_category(body: CategoryIn):
    with db() as conn:
        return {"id": get_or_create_category(conn, body.name)}


@app.patch("/api/categories/{cid}")
def rename_category(cid: int, body: CategoryIn):
    with db() as conn:
        if conn.execute("SELECT 1 FROM categories WHERE name = ? AND id != ?", (body.name.strip(), cid)).fetchone():
            raise HTTPException(400, "Eine Kategorie mit diesem Namen existiert bereits.")
        conn.execute("UPDATE categories SET name = ? WHERE id = ?", (body.name.strip(), cid))
    return {"ok": True}


@app.delete("/api/categories/{cid}")
def delete_category(cid: int):
    with db() as conn:
        conn.execute("DELETE FROM categories WHERE id = ?", (cid,))
    return {"ok": True}


# --------------------------------------------------------------------------- feeds

class FeedIn(BaseModel):
    url: str
    category: str | None = None


class FeedPatch(BaseModel):
    title: str | None = None
    category: str | None = None


@app.get("/api/feeds")
def list_feeds(since: int | None = None):
    with db() as conn:
        rows = conn.execute(
            """SELECT f.id, f.url, f.title, f.site_url, f.category_id, f.last_fetched, f.last_error, f.error_count,
                      f.icon IS NOT NULL AS has_icon,
                      (SELECT COUNT(*) FROM entries e WHERE e.feed_id = f.id AND e.read = 0) AS unread
               FROM feeds f ORDER BY f.title COLLATE NOCASE"""
        ).fetchall()
        starred = conn.execute("SELECT COUNT(*) FROM entries WHERE starred = 1").fetchone()[0]
        today = conn.execute("SELECT COUNT(*) FROM entries WHERE read = 0 AND published >= ?",
                             (since or int(time.time()) - 86400,)).fetchone()[0]
    return {"feeds": [dict(r) for r in rows], "starred": starred, "today": today}


@app.post("/api/feeds")
async def subscribe(body: FeedIn):
    feed_url, parsed = await F.discover(body.url)
    with db() as conn:
        cid = get_or_create_category(conn, body.category)
    feed_id = await asyncio.to_thread(F.add_feed, feed_url, parsed, cid)
    asyncio.create_task(F.refresh_all([feed_id]))  # fetches the favicon in the background
    return {"id": feed_id}


@app.patch("/api/feeds/{fid}")
def update_feed(fid: int, body: FeedPatch):
    with db() as conn:
        if body.title is not None and body.title.strip():
            conn.execute("UPDATE feeds SET title = ? WHERE id = ?", (body.title.strip(), fid))
        if body.category is not None:
            conn.execute("UPDATE feeds SET category_id = ? WHERE id = ?", (get_or_create_category(conn, body.category), fid))
    return {"ok": True}


@app.delete("/api/feeds/{fid}")
def delete_feed(fid: int):
    with db() as conn:
        conn.execute("DELETE FROM feeds WHERE id = ?", (fid,))
    return {"ok": True}


@app.get("/api/feeds/{fid}/icon")
def feed_icon(fid: int):
    with db() as conn:
        row = conn.execute("SELECT icon, icon_type FROM feeds WHERE id = ?", (fid,)).fetchone()
    if not row or not row["icon"]:
        raise HTTPException(404)
    return Response(row["icon"], media_type=row["icon_type"] or "image/x-icon",
                    headers={"Cache-Control": "max-age=86400"})


@app.post("/api/refresh")
async def refresh(feed_id: int | None = None):
    new = await F.refresh_all([feed_id] if feed_id else None, force=bool(feed_id))
    return {"new": new}


# --------------------------------------------------------------------------- entries

def entry_filter(feed_id, category_id, view, q, since):
    where, args = [], []
    if feed_id:
        where.append("e.feed_id = ?"); args.append(feed_id)
    if category_id is not None:
        if category_id == 0:
            where.append("f.category_id IS NULL")
        else:
            where.append("f.category_id = ?"); args.append(category_id)
    if view == "unread":
        where.append("e.read = 0")
    elif view == "starred":
        where.append("e.starred = 1")
    if since:
        where.append("e.published >= ?"); args.append(since)
    if q:
        for word in q.split():
            where.append("(e.title LIKE ? OR e.summary LIKE ?)")
            args += [f"%{word}%", f"%{word}%"]
    return where, args


@app.get("/api/entries")
def list_entries(
    feed_id: int | None = None,
    category_id: int | None = None,
    view: Literal["all", "unread", "starred"] = "all",
    q: str | None = None,
    since: int | None = None,
    order: Literal["newest", "oldest"] = "newest",
    cursor: str | None = None,
    limit: int = Query(40, ge=1, le=200),
):
    where, args = entry_filter(feed_id, category_id, view, q, since)
    if cursor:
        try:
            pub, eid = (int(x) for x in cursor.split(":"))
        except ValueError:
            raise HTTPException(400, "Ungültiger Cursor")
        op = "<" if order == "newest" else ">"
        where.append(f"(e.published {op} ? OR (e.published = ? AND e.id {op} ?))")
        args += [pub, pub, eid]
    direction = "DESC" if order == "newest" else "ASC"
    sql = f"""SELECT e.id, e.feed_id, e.url, e.title, e.author, e.summary, e.image, e.published, e.read, e.starred,
                     f.title AS feed_title
              FROM entries e JOIN feeds f ON f.id = e.feed_id
              {"WHERE " + " AND ".join(where) if where else ""}
              ORDER BY e.published {direction}, e.id {direction} LIMIT ?"""
    with db() as conn:
        rows = [dict(r) for r in conn.execute(sql, args + [limit + 1])]
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = f"{rows[-1]['published']}:{rows[-1]['id']}" if more and rows else None
    return {"entries": rows, "next": next_cursor}


@app.get("/api/entries/{eid}")
def get_entry(eid: int):
    with db() as conn:
        row = conn.execute(
            """SELECT e.*, f.title AS feed_title, f.site_url FROM entries e JOIN feeds f ON f.id = e.feed_id
               WHERE e.id = ?""", (eid,)).fetchone()
    if not row:
        raise HTTPException(404)
    return dict(row)


class EntryPatch(BaseModel):
    read: bool | None = None
    starred: bool | None = None


@app.patch("/api/entries/{eid}")
def update_entry(eid: int, body: EntryPatch):
    with db() as conn:
        if body.read is not None:
            conn.execute("UPDATE entries SET read = ? WHERE id = ?", (int(body.read), eid))
        if body.starred is not None:
            conn.execute("UPDATE entries SET starred = ? WHERE id = ?", (int(body.starred), eid))
    return {"ok": True}


class MarkRead(BaseModel):
    feed_id: int | None = None
    category_id: int | None = None
    view: Literal["all", "unread", "starred"] = "all"
    since: int | None = None
    max_published: int | None = None  # don't mark entries that arrived after the list was loaded


@app.post("/api/entries/mark-read")
def mark_read(body: MarkRead):
    where, args = entry_filter(body.feed_id, body.category_id, body.view, None, body.since)
    where.append("e.read = 0")
    if body.max_published:
        where.append("e.published <= ?"); args.append(body.max_published)
    sql = f"""UPDATE entries SET read = 1 WHERE id IN (
                SELECT e.id FROM entries e JOIN feeds f ON f.id = e.feed_id WHERE {" AND ".join(where)})"""
    with db() as conn:
        n = conn.execute(sql, args).rowcount
    return {"marked": n}


# --------------------------------------------------------------------------- OPML

@app.get("/api/opml")
def export_opml():
    return Response(F.build_opml(), media_type="text/x-opml",
                    headers={"Content-Disposition": f'attachment; filename="abonnements-{time.strftime("%Y-%m-%d")}.opml"'})


@app.post("/api/opml")
async def import_opml(file: UploadFile = File(...)):
    items = F.parse_opml(await file.read())
    with db() as conn:
        existing = {r["url"] for r in conn.execute("SELECT url FROM feeds")}
        added = 0
        for url, title, cat in items:
            if url in existing:
                continue
            cid = get_or_create_category(conn, cat)
            conn.execute("INSERT INTO feeds(url, title, category_id) VALUES(?,?,?)", (url, title or url, cid))
            existing.add(url)
            added += 1
    if added:
        asyncio.create_task(F.refresh_all())
    return {"added": added, "skipped": len(items) - added}


# --------------------------------------------------------------------------- frontend

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(os.path.join(STATIC_DIR, "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-cache"})
