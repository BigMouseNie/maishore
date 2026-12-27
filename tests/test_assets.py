"""Legacy data migration, membership checks and persistent desktop sticker reuse."""

import hashlib
import sqlite3
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from maishore import chat, media

raw = (root / "web/avatar.jpg").read_bytes()
asset = hashlib.sha256(raw).hexdigest()
html = (root / "desktop/room.html").read_text("utf8")
downloads = []


class Handler(chat.Chat):
    def do_GET(self):
        if self.path == "/":
            return self.reply(html.encode(), 200, "text/html; charset=utf-8")
        if self.path.startswith("/image/"):
            downloads.append(self.path)
        return super().do_GET()


with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / "chat.db"
    legacy = sqlite3.connect(path)
    legacy.executescript("""
        CREATE TABLE rooms(id INTEGER PRIMARY KEY,name TEXT, code TEXT);
        INSERT INTO rooms VALUES(1,'A','AAAABBBBCCCC'),(2,'B','DDDDEEEEFFFF');
        CREATE TABLE room_ai(room INTEGER PRIMARY KEY,uuid TEXT);
        INSERT INTO room_ai VALUES(1,'room-a'),(2,'room-b');
        CREATE TABLE messages(room INTEGER,seq INTEGER,uid TEXT,nick TEXT,body TEXT,stamp TEXT,nonce TEXT,
            kind TEXT,mime TEXT,image BLOB, PRIMARY KEY(room,seq), UNIQUE(room,nonce));
        CREATE TABLE stickers(id INTEGER PRIMARY KEY AUTOINCREMENT,label TEXT UNIQUE NOT NULL,
            allowed INTEGER NOT NULL,mime TEXT NOT NULL,image BLOB NOT NULL);
    """)
    with legacy:
        legacy.execute(
            "INSERT INTO stickers VALUES(1,'happy',1,'image/jpeg',?)", (raw,)
        )
        for seq in range(1, 4):
            legacy.execute(
                "INSERT INTO messages VALUES(1,?,'bot','fish','hello','12:00',?,'sticker','image/jpeg',?)",
                (seq, str(seq), raw),
            )
    legacy.close()
    chat.initialize(path)
    db = chat.db
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert db.execute("SELECT count(*) FROM image_assets").fetchone() == (1,)
        assert all(row[6] == asset for row in chat.page(1)[0])
        assert "image" not in {
            row[1] for row in db.execute("pragma table_info(messages)")
        }
        user, status = chat.accounts.action(
            {
                "cmd": "register",
                "login": "tester",
                "password": "test-example",
                "nick": "tester",
            },
            "",
        )
        assert status == 200
        key = user["key"]
        chat.membership(key, {"code": "AAAABBBBCCCC"})
        url = "http://127.0.0.1:" + str(server.server_port)
        profile = Path(temp) / "profile"
        with sync_playwright() as pw:

            def open_client():
                ctx = pw.chromium.launch_persistent_context(
                    str(profile), channel="msedge", headless=True
                )
                page = ctx.new_page()
                page.set_default_timeout(6000)
                page.goto(url)
                return ctx, page

            ctx, p = open_client()
            auth = {"X-Session": key, "X-Room": "room-b"}
            assert p.request.get(url + "/image/" + asset, headers=auth).status == 403
            chat.membership(key, {"code": "DDDDEEEEFFFF"})
            assert p.request.get(url + "/image/" + asset, headers=auth).status == 404
            downloads.clear()
            p.evaluate(
                "u=>{localStorage.fishSession=u.key;localStorage.fishID=u.uid;sessionStorage.selected='room-a'}",
                user,
            )
            p.reload()
            p.wait_for_function(
                "document.querySelectorAll('.sticker').length===3 && [...document.querySelectorAll('.sticker')].every(i=>i.naturalWidth>0)"
            )
            assert downloads == ["/image/" + asset], downloads
            ctx.close()
            with chat.lock, db:
                body, att = media.choose(db, "[sticker:1]")
                chat.add(2, "bot", "fish", body, "new", att)
                media.change(db, {"action": "delete", "id": 1}, None)
                assert db.execute("select count(*) from image_assets").fetchone() == (
                    1,
                )
            ctx, p = open_client()
            p.evaluate("sessionStorage.selected='room-b'")
            p.reload()
            p.wait_for_function("document.querySelector('.sticker')?.naturalWidth>0")
            assert len(downloads) == 1, downloads
            await_corruption = """async key=>{
              const c=await caches.open('maishore-stickers-v1')
              await c.put('/cached-stickers/'+key,new Response('broken'))
            }"""
            p.evaluate(await_corruption, asset)
            p.reload()
            p.wait_for_function("document.querySelector('.sticker')?.naturalWidth>0")
            assert len(downloads) == 2
            p.reload()
            p.wait_for_function("document.querySelector('.sticker')?.naturalWidth>0")
            assert len(downloads) == 2
            assert p.request.get(url + "/image/1", headers=auth).body() == raw
            ctx.close()
        with chat.lock, db:
            db.execute("DELETE FROM messages WHERE room=1")
            assert db.execute("select count(*) from image_assets").fetchone() == (1,)
            db.execute("DELETE FROM messages WHERE room=2")
            assert db.execute("select count(*) from image_assets").fetchone() == (0,)
    finally:
        server.shutdown()
        server.server_close()
        db.close()
print(
    "One download for 3 messages, cross-room & restart reuse, corruption repair, migration and cleanup OK"
)
