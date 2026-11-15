import http.server
import importlib
import os
import socketserver
import threading
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def server():
    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            name = {"/": "index.html", "/feed.xml": "feed.xml", "/icon.png": "icon.png"}.get(self.path)
            if not name:
                self.send_error(404)
                return
            body = (FIXTURES / name).read_bytes().replace(b"HOST", self.headers["Host"].encode())
            ctype = {"html": "text/html", "xml": "application/rss+xml", "png": "image/png"}[name.rsplit(".", 1)[1]]
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("REFRESH_INTERVAL_MINUTES", "0")
    monkeypatch.setenv("READER_PASSWORD", "")
    from app import db, feeds, main
    importlib.reload(db); importlib.reload(feeds); importlib.reload(main)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


def test_subscribe_via_website_discovery(client, server):
    r = client.post("/api/feeds", json={"url": server + "/", "category": "Technik"})
    assert r.status_code == 200, r.text
    feeds = client.get("/api/feeds").json()["feeds"]
    assert len(feeds) == 1
    assert feeds[0]["title"] == "Testblog"
    assert feeds[0]["unread"] == 2
    assert client.get("/api/categories").json()[0]["name"] == "Technik"

    # duplicate subscription is rejected
    r = client.post("/api/feeds", json={"url": server + "/feed.xml"})
    assert r.status_code == 400


def test_entries_sanitized_and_paginated(client, server):
    client.post("/api/feeds", json={"url": server + "/feed.xml"})
    data = client.get("/api/entries?limit=1").json()
    assert data["entries"][0]["title"] == "Zweiter Artikel über Python"
    assert data["entries"][0]["image"].endswith("/img/thumb.jpg")
    assert data["next"]
    page2 = client.get(f"/api/entries?limit=1&cursor={data['next']}").json()
    assert page2["entries"][0]["title"] == "Erster Artikel"
    assert page2["next"] is None

    full = client.get(f"/api/entries/{page2['entries'][0]['id']}").json()
    assert "<script" not in full["content"] and "onerror" not in full["content"]
    assert "<b>Welt</b>" in full["content"]
    assert full["image"] == server + "/img/a.jpg"

    assert len(client.get("/api/entries?q=python").json()["entries"]) == 1


def test_read_star_and_mark_all(client, server):
    client.post("/api/feeds", json={"url": server + "/feed.xml"})
    entries = client.get("/api/entries").json()["entries"]
    eid = entries[0]["id"]
    client.patch(f"/api/entries/{eid}", json={"read": True, "starred": True})
    assert len(client.get("/api/entries?view=unread").json()["entries"]) == 1
    assert len(client.get("/api/entries?view=starred").json()["entries"]) == 1
    assert client.get("/api/feeds").json()["starred"] == 1
    r = client.post("/api/entries/mark-read", json={"feed_id": entries[0]["feed_id"]}).json()
    assert r["marked"] == 1
    assert client.get("/api/entries?view=unread").json()["entries"] == []


def test_refresh_keeps_state_and_fetches_icon(client, server):
    client.post("/api/feeds", json={"url": server + "/feed.xml"})
    eid = client.get("/api/entries").json()["entries"][0]["id"]
    client.patch(f"/api/entries/{eid}", json={"read": True})
    assert client.post("/api/refresh").json()["new"] == 0
    assert client.get(f"/api/entries/{eid}").json()["read"] == 1
    feed = client.get("/api/feeds").json()["feeds"][0]
    assert feed["has_icon"] == 1
    assert client.get(f"/api/feeds/{feed['id']}/icon").content.startswith(b"\x89PNG")


def test_opml_roundtrip(client, server):
    opml = f"""<?xml version="1.0"?><opml version="1.0"><head/><body>
      <outline text="News"><outline type="rss" text="Test" xmlUrl="{server}/feed.xml"/></outline>
    </body></opml>"""
    r = client.post("/api/opml", files={"file": ("subs.opml", opml, "text/xml")}).json()
    assert r == {"added": 1, "skipped": 0}
    client.post("/api/refresh")
    assert client.get("/api/feeds").json()["feeds"][0]["unread"] == 2
    out = client.get("/api/opml").text
    assert 'text="News"' in out and f'xmlUrl="{server}/feed.xml"' in out


def test_feed_and_category_management(client, server):
    fid = client.post("/api/feeds", json={"url": server + "/feed.xml", "category": "A"}).json()["id"]
    client.patch(f"/api/feeds/{fid}", json={"title": "Umbenannt", "category": "B"})
    feed = client.get("/api/feeds").json()["feeds"][0]
    assert feed["title"] == "Umbenannt"
    cats = {c["name"]: c["id"] for c in client.get("/api/categories").json()}
    assert feed["category_id"] == cats["B"]
    assert len(client.get(f"/api/entries?category_id={cats['B']}").json()["entries"]) == 2
    client.delete(f"/api/categories/{cats['B']}")
    assert client.get("/api/feeds").json()["feeds"][0]["category_id"] is None
    assert len(client.get("/api/entries?category_id=0").json()["entries"]) == 2
    client.delete(f"/api/feeds/{fid}")
    assert client.get("/api/entries").json()["entries"] == []


def test_basic_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setenv("REFRESH_INTERVAL_MINUTES", "0")
    monkeypatch.setenv("READER_PASSWORD", "geheim")
    from app import db, feeds, main
    importlib.reload(db); importlib.reload(feeds); importlib.reload(main)
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        assert c.get("/api/feeds").status_code == 401
        assert c.get("/healthz").status_code == 200
        assert c.get("/api/feeds", auth=("admin", "geheim")).status_code == 200
        assert c.get("/api/feeds", auth=("admin", "falsch")).status_code == 401


def test_find_links_picks_up_feed_anchors():
    from app.feeds import find_links
    page = '<a href="/rss/heise-atom.xml">RSS</a><a href="/news/artikel.html">Artikel</a>'
    assert find_links(page, "https://www.heise.de/").anchors == ["https://www.heise.de/rss/heise-atom.xml"]
