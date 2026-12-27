import json
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler

from . import accounts, media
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
    with lock, db:
        media.initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS memberships(
            uid TEXT NOT NULL REFERENCES accounts(uid) ON DELETE CASCADE,
            room INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            PRIMARY KEY(uid,room))""")
        # Retire legacy bearer tokens without changing the room or bot identity.
        for (rid,) in db.execute(
            "SELECT id FROM rooms WHERE length(code)!=12"
        ).fetchall():
            db.execute("UPDATE rooms SET code=? WHERE id=?", (new_code(), rid))
    if first_run:
        create_room("朋友群")


ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_code():
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(12))
        if not db.execute("SELECT 1 FROM rooms WHERE code=?", (code,)).fetchone():
            return code


def membership(key, data=None):
    with lock, db:
        user = accounts.identity(key)
        if not user:
            return {}, 401
        uid = user[0]
        if data is not None:
            value = data.get("code")
            if not isinstance(value, str) or not value.isascii():
                return {}, 400
            value = value.strip().upper()
            if not re.fullmatch(r"(?:[A-Z2-9]{4}-){2}[A-Z2-9]{4}|[A-Z2-9]{12}", value):
                return {}, 400
            row = db.execute(
                """SELECT r.id,a.uuid,r.name FROM rooms r
                JOIN room_ai a ON a.room=r.id WHERE r.code=?""",
                (value.replace("-", ""),),
            ).fetchone()
            if not row:
                return {}, 404
            db.execute("INSERT OR IGNORE INTO memberships VALUES(?,?)", (uid, row[0]))
            return {"uuid": row[1], "name": row[2]}, 200
        rows = db.execute(
            """SELECT a.uuid,r.name FROM memberships m
            JOIN rooms r ON r.id=m.room JOIN room_ai a ON a.room=r.id
            WHERE m.uid=? ORDER BY r.id""",
            (uid,),
        ).fetchall()
        return {"rooms": [{"uuid": k, "name": n} for k, n in rows]}, 200


def create_room(name):
    with lock, db:
        db.execute(
            "INSERT INTO rooms(name,code) VALUES(?,?)",
            (name, new_code()),
        )


def list_rooms():
    with lock:
        return db.execute("SELECT name,code FROM rooms ORDER BY id").fetchall()


def page(room, after=0, before=0):
    # A fresh device starts at the tail. Returning devices resume from their cursor.
    if after:
        rows = db.execute(
            "SELECT seq,uid,nick,body,stamp,kind,asset_id FROM messages WHERE room=? AND seq>? ORDER BY seq LIMIT 31",
            (room, after),
        ).fetchall()
        return rows[:30], len(rows) > 30
    rows = db.execute(
        "SELECT seq,uid,nick,body,stamp,kind,asset_id FROM messages WHERE room=? AND seq<? ORDER BY seq DESC LIMIT 30",
        (room, before or 2**63 - 1),
    ).fetchall()
    return rows[::-1], False


def add(room, uid, name, body, nonce, attachment=None):
    with db:
        sql = """INSERT INTO messages(room,seq,uid,nick,body,stamp,nonce,kind,asset_id)
            VALUES(?,(SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE room=?),?,?,?,?,?,?,?)
            ON CONFLICT(room,nonce) DO NOTHING"""
        added = db.execute(
            sql,
            (
                room,
                room,
                uid,
                name,
                body,
                time.strftime("%m-%d %H:%M"),
                nonce,
                *(attachment[:2] if attachment else (None, None)),
            ),
        ).rowcount
        if added and attachment:
            media.record_send(db, room, attachment[2])
        return added


class Chat(BaseHTTPRequestHandler):
    forward_message = None

    def log_message(self, *args):
        pass

    def room(self):
        key = self.headers.get("X-Room", "")
        with lock:
            user = accounts.identity(self.headers.get("X-Session"))
            if user:
                return db.execute(
                    """SELECT r.id,r.name FROM rooms r
                    JOIN room_ai a ON a.room=r.id JOIN memberships m ON m.room=r.id
                    WHERE a.uuid=? AND m.uid=?""",
                    (key, user[0]),
                ).fetchone()

    def reply(self, data, code=200, kind="application/json"):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("X-Content-Type-Options", "nosniff")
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
        if self.path == "/rooms":
            return self.reply(*membership(self.headers.get("X-Session")))
        if self.path.startswith("/image/"):
            with lock:
                auth = self.room()
                if not auth:
                    return self.reply({}, 403)
                value = self.path[7:]
                if re.fullmatch("[0-9a-f]{64}", value):
                    # An asset ID alone never grants access to the gallery.
                    pic = db.execute(
                        """SELECT mime,image FROM image_assets WHERE id=?
                        AND EXISTS(SELECT 1 FROM messages WHERE room=? AND asset_id=?)""",
                        (value, auth[0], value),
                    ).fetchone()
                else:
                    # Legacy clients and pre-migration cached rows use room sequence numbers.
                    pic = db.execute(
                        """SELECT a.mime,a.image FROM messages m
                        JOIN image_assets a ON m.asset_id=a.id WHERE m.room=? AND m.seq=?""",
                        (auth[0], value),
                    ).fetchone()
            if not pic:
                return self.reply({}, 404)
            return self.reply(pic[1], 200, pic[0])
        if self.path.partition("?")[0] != "/messages":
            return self.reply({}, 404)
        if not accounts.identity(self.headers.get("X-Session")):
            return self.reply({}, 401)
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
            if not before and not rows and self.headers.get("Wait") == "1":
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
                if not accounts.identity(session):
                    return self.reply({}, 401)
                if self.room() != auth:
                    return self.reply({}, 403)
                rows, more = page(room, after)
        self.reply({"name": name, "rows": rows, "more": more})

    def do_POST(self):
        if self.path in ("/account", "/join"):
            try:
                n = int(self.headers["Content-Length"])
                if not 0 < n <= 2048:
                    raise ValueError
                data = json.loads(self.rfile.read(n))
                if not isinstance(data, dict):
                    raise TypeError
                if self.path == "/join":
                    return self.reply(*membership(self.headers.get("X-Session"), data))
                result, status = accounts.action(data, self.headers.get("X-Session"))
            except (TypeError, ValueError):
                return self.reply({}, 400)
            return self.reply(result, status)
        if not accounts.identity(self.headers.get("X-Session")):
            return self.reply({}, 401)
        auth = self.room()
        if self.path != "/messages" or not auth:
            return self.reply({}, 403)
        room = auth[0]
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16000:
                raise ValueError
            d = json.loads(self.rfile.read(size))
            if (
                not isinstance(d, dict)
                or set(d) != {"body", "nonce"}
                or not isinstance(d["body"], str)
            ):
                raise ValueError
            body, nonce = d["body"].strip(), d["nonce"]
            if not re.fullmatch("[a-f0-9]{24}", nonce) or not 1 <= len(body) <= 2000:
                raise ValueError
        except (KeyError, AttributeError, TypeError, ValueError):
            return self.reply({}, 400)
        with lock:
            user = accounts.identity(self.headers.get("X-Session"))
            if not user:
                return self.reply({}, 401)
            if self.room() != auth:
                return self.reply({}, 403)
            if re.match(r"^[／/]管理", body):
                return self.reply({}, 403)
            uid, name = user
            new = add(room, uid, name, body, nonce)
            if not new:
                existing = db.execute(
                    "SELECT uid,body FROM messages WHERE room=? AND nonce=?",
                    (room, nonce),
                ).fetchone()
                if existing != (uid, body):
                    return self.reply({}, 409)
            if new and self.forward_message:
                self.forward_message(room, auth[1], uid, name, body, nonce)
            lock.notify_all()
        self.reply({"ok": True})
