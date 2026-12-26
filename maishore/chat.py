import json
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler

from . import accounts
from .paths import WEB

lock = threading.Condition()
db = None


def initialize(path):
    global db
    db = sqlite3.connect(path, check_same_thread=False)
    first_run = not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rooms'"
    ).fetchone()
    db.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS rooms(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, code TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS messages(
            room INTEGER REFERENCES rooms(id), seq INTEGER, uid TEXT, nick TEXT,
            body TEXT, stamp TEXT, nonce TEXT,
            PRIMARY KEY(room,seq), UNIQUE(room,nonce));
    """)
    accounts.init()
    if first_run:
        create_room("朋友群")


def create_room(name):
    with lock, db:
        db.execute(
            "INSERT INTO rooms(name,code) VALUES(?,?)",
            (name, secrets.token_urlsafe(24)),
        )


def list_rooms():
    with lock:
        return db.execute("SELECT name,code FROM rooms ORDER BY id").fetchall()


def page(room, after=0, before=0):
    # A fresh device starts at the tail. Returning devices resume from their cursor.
    if after:
        rows = db.execute(
            "SELECT seq,uid,nick,body,stamp FROM messages WHERE room=? AND seq>? ORDER BY seq LIMIT 31",
            (room, after),
        ).fetchall()
        return rows[:30], len(rows) > 30
    rows = db.execute(
        "SELECT seq,uid,nick,body,stamp FROM messages WHERE room=? AND seq<? ORDER BY seq DESC LIMIT 30",
        (room, before or 2**63 - 1),
    ).fetchall()
    return rows[::-1], False


def add(room, uid, name, body, nonce):
    with db:
        sql = """INSERT INTO messages(room,seq,uid,nick,body,stamp,nonce)
            VALUES(?,(SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE room=?),?,?,?,?,?)
            ON CONFLICT(room,nonce) DO NOTHING"""
        return db.execute(
            sql, (room, room, uid, name, body, time.strftime("%m-%d %H:%M"), nonce)
        ).rowcount


class Chat(BaseHTTPRequestHandler):
    forward_message = None

    def log_message(self, *args):
        pass

    def room(self):
        match = re.fullmatch(
            r"Bearer ([A-Za-z0-9_-]{32})", self.headers.get("Authorization", "")
        )
        if match:
            with lock:
                return db.execute(
                    "SELECT id,name FROM rooms WHERE code=?", (match[1],)
                ).fetchone()

    def reply(self, data, code=200, kind="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(data)
        except ConnectionError:
            pass

    def do_GET(self):
        if self.path == "/avatar.jpg":
            return self.reply((WEB / "avatar.jpg").read_bytes(), 200, "image/jpeg")
        if self.path == "/":
            return self.reply(
                (WEB / "room.html").read_bytes(), 200, "text/html; charset=utf-8"
            )
        if self.path.partition("?")[0] != "/messages":
            return self.reply({}, 404)
        auth = self.room()
        if not auth:
            return self.reply({}, 403)
        room, name = auth
        try:
            after, before = [int(self.headers.get(k, "0")) for k in ("After", "Before")]
            if not 0 <= after < 2**63 or not 0 <= before < 2**63 or (after and before):
                raise ValueError
        except ValueError:
            return self.reply({}, 400)
        with lock:
            session = self.headers.get("X-Session")
            if not accounts.identity(session):
                return self.reply({}, 401)
            if self.room() != auth:
                return self.reply({}, 403)
            rows, more = page(room, after, before)
            if after and not rows and self.headers.get("Wait") == "1":
                lock.wait_for(
                    lambda: (
                        not self.room()
                        or not accounts.identity(session)
                        or db.execute(
                            "SELECT 1 FROM messages WHERE room=? AND seq>?",
                            (room, after),
                        ).fetchone()
                    ),
                    15,
                )
                if not self.room():
                    return self.reply({}, 403)
                if not accounts.identity(session):
                    return self.reply({}, 401)
                rows, more = page(room, after)
        self.reply({"name": name, "rows": rows, "more": more})

    def do_POST(self):
        if self.path == "/account":
            try:
                n = int(self.headers["Content-Length"])
                if not 0 < n <= 2048:
                    raise ValueError
                data = json.loads(self.rfile.read(n))
                if not isinstance(data, dict):
                    raise TypeError
                result, status = accounts.action(data, self.headers.get("X-Session"))
            except (TypeError, ValueError):
                return self.reply({}, 400)
            return self.reply(result, status)
        auth = self.room()
        if self.path != "/messages" or not auth:
            return self.reply({}, 403)
        room = auth[0]
        self.room_code = self.headers["Authorization"][7:]
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16000:
                raise ValueError
            d = json.loads(self.rfile.read(size))
            body, nonce = [d[k].strip() for k in ("body", "nonce")]
            if not re.fullmatch("[a-f0-9]{24}", nonce) or not 1 <= len(body) <= 2000:
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError):
            return self.reply({}, 400)
        with lock:
            user = accounts.identity(self.headers.get("X-Session"))
            if not user:
                return self.reply({}, 401)
            if not self.room():
                return self.reply({}, 403)
            if re.match(r"^[／/]管理", body):
                return self.reply({}, 403)
            uid, name = user
            new = add(room, uid, name, body, nonce)
            if new and self.forward_message:
                self.forward_message(room, auth[1], uid, name, body, nonce)
            lock.notify_all()
        self.reply({"ok": True})
