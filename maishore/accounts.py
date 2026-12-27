"""Persistent accounts and revocable device sessions. Room invitations remain separate."""

import hashlib
import re
import secrets
import sqlite3
import threading
import time

from . import chat

workers = threading.BoundedSemaphore(2)


def init():
    with chat.lock:
        chat.db.executescript("""
        CREATE TABLE IF NOT EXISTS accounts(
            uid TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE COLLATE NOCASE, nick TEXT NOT NULL,
            salt BLOB NOT NULL, verifier BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS retired_ids(uid TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS sessions(
            digest BLOB PRIMARY KEY, uid TEXT REFERENCES accounts(uid) ON DELETE CASCADE, expiry INTEGER NOT NULL);
        """)


def digest(key):
    return hashlib.sha256(key.encode()).digest()


def identity(key):
    if not key:
        return None
    with chat.lock:
        return chat.db.execute(
            "SELECT a.uid,a.nick FROM accounts a JOIN sessions s ON a.uid=s.uid WHERE s.digest=? AND s.expiry>?",
            (digest(key), time.time()),
        ).fetchone()


def nick_ok(name):
    return (
        isinstance(name, str)
        and name.isprintable()
        and 1 <= len(name.strip()) <= 16
        and name.strip() != "大肥鱼"
    )


def action(data, key):
    cmd = data.get("cmd")
    if cmd in ("logout", "profile", "me"):
        with chat.lock, chat.db:
            user = identity(key)
            if not user:
                return {}, 401
            if cmd == "logout":
                chat.db.execute("DELETE FROM sessions WHERE digest=?", (digest(key),))
                chat.lock.notify_all()
                return {}, 200
            if cmd == "profile":
                nick = data.get("nick")
                if not nick_ok(nick):
                    return {}, 400
                chat.db.execute(
                    "UPDATE accounts SET nick=? WHERE uid=?", (nick.strip(), user[0])
                )
            uid, nick = identity(key)
            login = chat.db.execute(
                "SELECT login FROM accounts WHERE uid=?", (uid,)
            ).fetchone()[0]
            return {"uid": uid, "nick": nick, "login": login}, 200
    if cmd not in ("register", "login"):
        return {}, 400
    login, pw = data.get("login"), data.get("password")
    if (
        not isinstance(login, str)
        or not re.fullmatch(r"[A-Za-z0-9_]{3,32}", login)
        or not isinstance(pw, str)
        or not 8 <= len(pw) <= 128
    ):
        return {}, 400
    name = data.get("nick")
    if cmd == "register" and not nick_ok(name):
        return {}, 400
    if not workers.acquire(False):
        return {}, 429
    try:
        with chat.lock:
            row = chat.db.execute(
                "SELECT uid,nick,salt,verifier FROM accounts WHERE login=?", (login,)
            ).fetchone()
        salt = row[2] if row and cmd == "login" else secrets.token_bytes(16)
        value = hashlib.scrypt(
            pw.encode(), salt=salt, n=32768, r=8, p=3, maxmem=67108864
        )
        with chat.lock, chat.db:
            if cmd == "register":
                while True:
                    uid = str(10000000 + secrets.randbelow(90000000))
                    if not chat.db.execute(
                        "SELECT uid FROM retired_ids WHERE uid=? UNION ALL SELECT uid FROM accounts WHERE uid=?",
                        (uid, uid),
                    ).fetchone():
                        break
                nick = name.strip()
                try:
                    chat.db.execute(
                        "INSERT INTO accounts VALUES(?,?,?,?,?)",
                        (uid, login, nick, salt, value),
                    )
                except sqlite3.IntegrityError:
                    return {}, 409
            else:
                if not row or not secrets.compare_digest(row[3], value):
                    return {}, 401
                uid, nick = row[:2]
                if not chat.db.execute(
                    "SELECT 1 FROM accounts WHERE uid=?", (uid,)
                ).fetchone():
                    return {}, 401
            token = secrets.token_urlsafe(32)
            chat.db.execute("DELETE FROM sessions WHERE expiry<=?", (time.time(),))
            chat.db.execute(
                "INSERT INTO sessions VALUES(?,?,?)",
                (digest(token), uid, int(time.time()) + 30 * 86400),
            )
            return {"uid": uid, "nick": nick, "key": token}, 200
    finally:
        workers.release()


def list_users():
    with chat.lock:
        rows = chat.db.execute(
            """SELECT a.uid,a.login,a.nick,count(s.digest)
            FROM accounts a LEFT JOIN sessions s ON s.uid=a.uid AND s.expiry>?
            GROUP BY a.uid ORDER BY a.login""",
            (time.time(),),
        ).fetchall()
        return [{"uid": u, "login": l, "nick": n, "sessions": c} for u, l, n, c in rows]


def delete_user(data):
    uid, login, confirm = (data.get(k) for k in ("uid", "login", "confirm"))
    if (
        not isinstance(uid, str)
        or not re.fullmatch("[0-9]{8}", uid)
        or uid != confirm
        or not isinstance(login, str)
    ):
        raise ValueError
    with chat.lock, chat.db:
        if not chat.db.execute(
            "DELETE FROM accounts WHERE uid=? AND login=?", (uid, login)
        ).rowcount:
            return False
        # Sessions cascade on deletion. Keep the old ID reserved for message attribution.
        chat.db.execute("INSERT INTO retired_ids VALUES(?)", (uid,))
        chat.lock.notify_all()
        return True
