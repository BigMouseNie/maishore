"""Offline sticker annotation workbench. Never opens the chat database."""

import argparse
import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import media
from .paths import WEB

DEFAULTS = {
    "name": "",
    "emotion": "开心",
    "intensity": 5,
    "label": "",
    "avoid": "",
    "chance": 80,
    "cooldown": 60,
    "minutes": 5,
    "decay": 50,
    "maxUses": 3,
    "preference": 5,
}
RANGES = {
    "intensity": (1, 10),
    "chance": (0, 100),
    "cooldown": (0, 86400),
    "minutes": (1, 1440),
    "decay": (0, 100),
    "maxUses": (0, 100),
    "preference": (1, 10),
}
TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
PORT = 19355


def desktop():
    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 16, None, 0, buf):
        raise OSError("找不到桌面")
    return Path(buf.value)


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Library:
    def __init__(self, folder):
        self.folder = folder.resolve(strict=True)
        self.path = self.folder / "annotations.json"
        self.files = {}
        self.errors = []
        self.records = {}
        self.cursor = ""
        self.revision = secrets.token_hex(8)
        if self.path.exists():
            data = json.loads(self.path.read_text("utf-8-sig"))
            if data["version"] != 1 or not isinstance(data["items"], dict):
                raise ValueError("标注文件格式不匹配")
            self.records = data["items"]
            self.cursor = data.get("cursor", "")
        self.scan()

    def scan(self):
        self.files.clear()
        self.errors.clear()
        for path in sorted(self.folder.rglob("*")):
            if (
                path.suffix.lower()[1:] not in {*TYPES.values(), "jpeg"}
                or not path.is_file()
            ):
                continue
            try:
                if (
                    not path.resolve().is_relative_to(self.folder)
                    or path.stat().st_size > media.MAX_BYTES
                ):
                    raise ValueError
                raw = path.read_bytes()
                key = digest(raw)
                if key in self.files:
                    continue
                import base64

                mime, _ = media.read_image(base64.b64encode(raw).decode())
                self.register(key, path, mime)
            except (ValueError, OSError):
                self.errors.append(path.name)

    def register(self, key, path, mime):
        self.files[key] = (path, mime)
        item = self.records.setdefault(key, {**DEFAULTS, "confirmed": False})
        item["file"] = path.relative_to(self.folder).as_posix()

    def upload(self, data):
        import base64

        mime, _ = media.read_image(data)
        raw = base64.b64decode(data, validate=True)
        key = digest(raw)
        if key not in self.files:
            path = self.folder / f"import-{key[:20]}.{TYPES[mime]}"
            with path.open("xb") as f:
                f.write(raw)
            self.register(key, path, mime)
        return key

    def state(self):
        return {
            "items": [{"id": k, **self.records[k]} for k in self.files],
            "folder": str(self.folder),
            "cursor": self.cursor,
            "errors": self.errors,
            "revision": self.revision,
        }

    def save(self):
        temp = self.path.with_suffix(".tmp-" + secrets.token_hex(5))
        temp.write_text(
            json.dumps(
                {"version": 1, "cursor": self.cursor, "items": self.records},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            "utf8",
        )
        if self.path.exists():
            shutil.copyfile(self.path, self.path.with_suffix(".json.bak"))
        os.replace(temp, self.path)
        self.revision = secrets.token_hex(8)

    def rename_confirmed(self, key):
        path, mime = self.files[key]
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "＿", self.records[key]["name"]).rstrip(
            " ."
        )
        if not name or re.fullmatch(
            r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", name
        ):
            raise ValueError
        target = path.with_name(name + path.suffix)
        if target == path:
            return
        if (
            path.is_symlink()
            or not path.resolve().is_relative_to(self.folder)
            or path.stat().st_size > media.MAX_BYTES
            or digest(path.read_bytes()) != key
        ):
            raise ValueError
        idx = 1
        while target.exists():
            idx += 1
            target = path.with_name(f"{name}（{idx}）{path.suffix}")
        path.rename(target)
        self.register(key, target, mime)

    def update(self, data):
        key = data["id"]
        if key not in self.files or not isinstance(data["confirmed"], bool):
            raise ValueError
        item = self.records[key].copy()
        for field, (low, high) in RANGES.items():
            val = data[field]
            if type(val) is not int or not low <= val <= high:
                raise ValueError
            item[field] = val
        for field, limit in (
            ("name", 40),
            ("emotion", 16),
            ("label", 240),
            ("avoid", 240),
        ):
            val = data[field]
            if not isinstance(val, str) or len(val) > limit:
                raise ValueError
            item[field] = val.strip()
        if data["confirmed"] and not all(item[f] for f in ("name", "emotion", "label")):
            raise ValueError
        item["confirmed"] = data["confirmed"]
        self.records[key] = item


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, value, status=200, mime="application/json"):
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self):
        return (
            self.headers.get("Host") == self.server.host
            and self.client_address[0] == "127.0.0.1"
        )

    def do_GET(self):
        if not self.allowed():
            return self.reply({}, 403)
        self.server.last = time.monotonic()
        lib = self.server.lib
        if self.path == "/":
            return self.reply(
                (WEB / "labeler.html").read_bytes(), 200, "text/html; charset=utf-8"
            )
        if self.headers.get("X-Labeler") != "1":
            return self.reply({}, 403)
        with self.server.lock:
            if self.path == "/library":
                return self.reply(lib.state())
            if self.path.startswith("/image/") and self.path[7:] in lib.files:
                path, mime = lib.files[self.path[7:]]
                if (
                    path.is_file()
                    and path.resolve().is_relative_to(lib.folder)
                    and path.stat().st_size <= media.MAX_BYTES
                ):
                    raw = path.read_bytes()
                    if digest(raw) == self.path[7:]:
                        return self.reply(raw, 200, mime)
        return self.reply({}, 404)

    def do_POST(self):
        if (
            not self.allowed()
            or self.headers.get("Origin") != "http://" + self.server.host
            or self.headers.get("X-Labeler") != "1"
        ):
            return self.reply({}, 403)
        self.server.last = time.monotonic()
        lib = self.server.lib
        try:
            data = media.request(self)
            with self.server.lock:
                if data["revision"] != lib.revision:
                    return self.reply({}, 409)
                if self.path == "/save":
                    key = data["id"]
                    previous = lib.records[key]
                    lib.update(data)
                    if data["confirmed"]:
                        try:
                            lib.rename_confirmed(key)
                        except (OSError, ValueError):
                            lib.records[key] = previous
                            raise
                    lib.cursor = data.get("cursor", data["id"])
                elif self.path == "/upload":
                    lib.cursor = lib.upload(data["image"])
                elif self.path == "/scan":
                    lib.scan()
                else:
                    return self.reply({}, 404)
                lib.save()
                result = lib.state()
            self.reply(result)
        except (ValueError, TypeError, KeyError, AttributeError):
            self.reply({}, 400)
        except OSError:
            self.reply({}, 500)


def serve(folder, port=PORT, launch=True):
    with ThreadingHTTPServer(
        ("127.0.0.1", port), Handler, bind_and_activate=False
    ) as server:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            server.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        server.allow_reuse_address = False
        url = f"http://127.0.0.1:{port}/"
        try:
            server.server_bind()
        except OSError:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=2) as check:
                if b"MaiShore Studio" not in check.read(1000):
                    raise
            if launch:
                webbrowser.open(url)
            return
        server.host = f"127.0.0.1:{server.server_port}"
        server.lib = Library(folder)
        server.lock = threading.RLock()
        server.last = time.monotonic()
        server.timeout = 10
        server.server_activate()
        if launch:
            webbrowser.open(url)
        while time.monotonic() - server.last < 3600:
            server.handle_request()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--folder", type=Path, default=desktop() / "大肥鱼表情包")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        args.folder.mkdir(exist_ok=True)
        serve(args.folder, launch=not args.no_browser)
    except Exception as exc:
        if args.no_browser:
            raise
        ctypes.windll.user32.MessageBoxW(None, str(exc), "MaiShore Studio", 16)
