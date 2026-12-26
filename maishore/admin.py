import json
import secrets
import socket
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from . import chat
from . import settings as room_settings
from .paths import CHAT, HOME, PANEL, WEB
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
                if not 0 < size < 48000:
                    raise ValueError
                body = self.rfile.read(size)
            with lifecycle, room_settings.lock:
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

    def do_POST(self):
        if self.path in ("/rooms", "/room-reset", "/room-delete"):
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
        if self.path == "/settings":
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
        if self.path == "/settings":
            return self.settings()
        if self.path == "/instances":
            if not self.managed():
                return self.reply({}, 403)
            return self.reply(self.list_instances())
        if self.path == "/" and self.allowed():
            html = (
                (WEB / "admin.html")
                .read_text("utf8")
                .replace("<!-- SETTINGS -->", (WEB / "settings.html").read_text("utf8"))
            )
            return self.reply(
                html.replace("LOCAL_BASE", CHAT).replace("ADMIN_KEY", admin_key)
            )
        if not self.managed():
            return self.reply({}, 403)
        if self.path == "/users":
            return self.reply({"users": chat.accounts.list_users()})
        if self.path == "/rooms":
            return self.reply(
                {
                    "address": CHAT,
                    "status": "MaiShore · 各房间独立运行",
                    "rooms": chat.list_rooms(),
                }
            )
        return self.reply({}, 404)
