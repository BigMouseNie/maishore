import json
import secrets
import socket
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from . import chat, media
from . import settings as room_settings
from .paths import HOME, PANEL, WEB
from .rooms import change_room, directory, lifecycle, register_room, rooms

admin_key = secrets.token_urlsafe(32)


class RoomServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Panel(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, code=200):
        html = isinstance(data, str)
        body = (data if html else json.dumps(data)).encode()
        self.send_response(code)
        self.send_header(
            "Content-Type",
            ("text/html" if html else "application/json") + "; charset=utf-8",
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        return (
            self.headers.get("Host") == PANEL[7:]
            and self.client_address[0] == "127.0.0.1"
        )

    def managed(self):
        return self.allowed() and self.headers.get("X-Panel") == admin_key

    def selected(self):
        key = self.headers.get("X-Room", "")
        return next((r for r in rooms.values() if r.uuid == key), None)

    def dashboard(self):
        with chat.lock:
            members = {}
            for rid, uid, nick in chat.db.execute(
                """SELECT m.room,a.uid,a.nick FROM memberships m
                JOIN accounts a ON a.uid=m.uid ORDER BY a.nick,a.uid"""
            ):
                members.setdefault(rid, []).append([uid, nick])
            return [
                {
                    "uuid": r.uuid,
                    "name": name,
                    "code": code,
                    "members": members.get(n, []),
                    "online": r.online.is_set(),
                    "waiting": r.wake.is_set(),
                }
                for n, name, code in chat.db.execute(
                    "SELECT id,name,code FROM rooms ORDER BY id"
                )
                if (r := rooms.get(n))
            ]

    def availability(self):
        with lifecycle, chat.lock:
            room = self.selected()
            if not room:
                return self.reply({}, 404)
            policy = room_settings.participation(directory(room.bot))
            now = time.time()
            data = {
                "rate": media.multiplier(chat.db),
                "items": [
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "emotion": row["emotion"],
                        "percent": round(
                            100
                            * media.probability(
                                chat.db, room.number, policy, row["id"], now
                            ),
                            2,
                        ),
                    }
                    for row in media.catalog(chat.db)
                    if row["allowed"] and row["chance"]
                ],
            }
        return self.reply(data)

    def invitations(self):
        with chat.lock:
            return chat.db.execute("""SELECT r.name,r.code,a.uuid FROM rooms r
                JOIN room_ai a ON a.room=r.id ORDER BY r.id""").fetchall()

    def list_instances(self):
        with chat.lock:
            return [
                {
                    "uuid": r.uuid,
                    "name": name,
                    "online": r.online.is_set(),
                    "waiting": r.wake.is_set(),
                }
                for n, name in chat.db.execute("SELECT id,name FROM rooms ORDER BY id")
                if (r := rooms.get(n))
            ]

    def manage(self):
        if not self.managed():
            return self.reply({}, 403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 512:
                raise ValueError
            value = self.rfile.read(size).decode().strip()
            with lifecycle:
                if self.path == "/rooms":
                    if not 1 <= len(value) <= 24:
                        raise ValueError
                    chat.create_room(value)
                    with chat.lock:
                        rid = chat.db.execute(
                            "SELECT id FROM rooms WHERE name=?", (value,)
                        ).fetchone()[0]
                    register_room(rid)
                else:
                    room = self.selected()
                    if not room:
                        return self.reply({}, 404)
                    with chat.lock:
                        current = chat.db.execute(
                            "SELECT name FROM rooms WHERE id=?", (room.number,)
                        ).fetchone()
                    if not current or current[0] != value:
                        return self.reply({}, 400)
                    if self.path == "/room-code":
                        with chat.lock, chat.db:
                            chat.db.execute(
                                "UPDATE rooms SET code=? WHERE id=?",
                                (chat.new_code(), room.number),
                            )
                    else:
                        change_room(room, self.path == "/room-delete")
            return self.reply({})
        except (TypeError, ValueError, sqlite3.IntegrityError):
            return self.reply({}, 400)
        except (OSError, RuntimeError, sqlite3.Error, KeyError) as exc:
            print("管理失败", type(exc).__name__, flush=True)
            return self.reply({}, 500)

    def settings(self, edit=False):
        if not self.allowed() or self.headers.get("X-Panel") != admin_key:
            return self.reply({}, 403)
        try:
            body = None
            if edit:
                size = int(self.headers["Content-Length"])
                if not 0 < size < 80000:
                    raise ValueError
                body = self.rfile.read(size)
            with lifecycle, room_settings.lock:
                if self.path == "/vector-settings":
                    return self.reply(
                        dict(
                            room_settings.vector_settings(HOME, body),
                            activeVector=bool(self.server.vector),
                        )
                    )
                target = self.selected()
                if target is None:
                    return self.reply({}, 404)
                return self.reply(
                    dict(
                        room_settings.settings(HOME, directory(target.bot), body),
                        activeVector=bool(self.server.vector),
                    )
                )
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            return self.reply({}, 400)

    def diagnostics(self, preview=False):
        if not self.managed():
            return self.reply({}, 403)
        with lifecycle, chat.lock:
            room = self.selected()
            if not room:
                return self.reply({}, 404)
            if not preview:
                version = f"{room.event_epoch}-{room.event_version}"
                events = (
                    None
                    if self.headers.get("X-Event-Version") == version
                    else list(room.events)
                )
            else:
                policy = room_settings.participation(directory(room.bot))
        if not preview:
            return self.reply({"events": events, "version": version})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 4096:
                raise ValueError
            sample = self.rfile.read(size).decode().strip()
            if not 0 < len(sample) <= 350:
                raise ValueError
            _, report = self.server.search.rank(room, policy, sample)
            if room.retired.is_set():
                return self.reply({}, 409)
            return self.reply(report)
        except (ValueError, TypeError):
            return self.reply({}, 400)

    def do_POST(self):
        if self.path == "/sticker-test":
            return self.diagnostics(True)
        if self.path == "/stickers" and self.managed():
            try:
                data = media.request(self)
                image = (
                    media.read_image(data["image"])
                    if data.get("action") == "add"
                    else None
                )
                with chat.lock, chat.db:
                    media.change(chat.db, data, image)
                if search := getattr(self.server, "search", None):
                    search.wake.set()
                return self.reply({})
            except (
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                OverflowError,
                sqlite3.IntegrityError,
            ):
                return self.reply({}, 400)
        if self.path in ("/rooms", "/room-reset", "/room-code", "/room-delete"):
            return self.manage()
        if self.path == "/vector-check":
            if not self.allowed() or self.headers.get("X-Panel") != admin_key:
                return self.reply({}, 403)
            if not self.server.vector:
                return self.reply({}, 409)
            url, model, key = self.server.vector
            try:
                res = httpx.post(
                    url,
                    headers={"Authorization": "Bearer " + key},
                    trust_env=False,
                    json={
                        "model": model,
                        "input": ["本地连通测试"],
                        "encoding_format": "float",
                    },
                    timeout=15,
                )
                res.raise_for_status()
                size = len(res.json()["data"][0]["embedding"])
                return self.reply({"dimension": size}, 200 if size == 1024 else 502)
            except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
                return self.reply({}, 502)
        if self.path in ("/settings", "/vector-settings"):
            return self.settings(True)
        if self.path != "/users/delete" or not self.managed():
            return self.reply({}, 403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 512:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise TypeError
            if not chat.accounts.delete_user(data):
                return self.reply({}, 404)
            return self.reply({"deleted": True})
        except (ValueError, TypeError, sqlite3.IntegrityError):
            return self.reply({}, 400)

    def do_GET(self):
        if self.path == "/room-events":
            return self.diagnostics()
        if self.path in ("/settings", "/vector-settings"):
            return self.settings()
        if self.path == "/instances":
            if not self.managed():
                return self.reply({}, 403)
            return self.reply(self.list_instances())
        if self.path == "/avatar.jpg" and self.allowed():
            data = (WEB / "avatar.jpg").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if self.path == "/" and self.allowed():
            html = (
                (WEB / "admin.html")
                .read_text("utf8")
                .replace("<!-- STICKERS -->", (WEB / "stickers.html").read_text("utf8"))
                .replace(
                    "<!-- DIAGNOSTICS -->", (WEB / "diagnostics.html").read_text("utf8")
                )
                .replace("<!-- SETTINGS -->", (WEB / "settings.html").read_text("utf8"))
            )
            return self.reply(html)
        if not self.managed():
            return self.reply({}, 403)
        if self.path == "/dashboard":
            return self.reply(self.dashboard())
        if self.path == "/availability":
            return self.availability()
        if self.path == "/stickers":
            with chat.lock:
                return self.reply(
                    {
                        "items": media.catalog(chat.db),
                        "chance": media.multiplier(chat.db),
                    }
                )
        if self.path.startswith("/sticker/"):
            with chat.lock:
                row = chat.db.execute(
                    "SELECT a.mime,a.image FROM stickers s JOIN image_assets a ON a.id=s.asset_id WHERE s.id=?",
                    (self.path[9:],),
                ).fetchone()
            if not row:
                return self.reply({}, 404)
            return chat.Chat.reply(self, row[1], 200, row[0])
        if self.path == "/users":
            return self.reply({"users": chat.accounts.list_users()})
        if self.path == "/rooms":
            return self.reply(
                {
                    "status": "MaiShore · 各房间独立运行",
                    "rooms": self.invitations(),
                }
            )
        return self.reply({}, 404)
