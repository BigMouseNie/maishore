"""Shared sticker vectors, room-local query state and a bounded prompt for MaiBot."""

import hashlib
import math
import re
import struct
import threading
import time

import httpx

from . import chat, media, settings

SIZE = 1024
PACK = struct.Struct(f"<{SIZE}f")
MARK = re.compile(r"MAISHORE_GALLERY_([a-f0-9]{32})")


def description(item):
    return f"{item['name']}。情绪{item['emotion']}，强度{item['intensity']}/10。适合{item['label']}"


def signature(config, text):
    url, model, _ = config
    return hashlib.sha256(f"{url}\n{model}\n{SIZE}\n{text}".encode()).hexdigest()


def unit(values):
    if len(values) != SIZE:
        raise ValueError("Unexpected embedding dimension")
    length = math.hypot(*values)
    if not length or not math.isfinite(length):
        raise ValueError("Invalid embedding")
    return tuple(v / length for v in values)


def embed(config, texts):
    url, model, key = config
    result = httpx.post(
        url,
        headers={"Authorization": "Bearer " + key},
        json={
            "model": model,
            "input": texts,
            "dimensions": SIZE,
            "encoding_format": "float",
        },
        trust_env=False,
        timeout=4,
    )
    result.raise_for_status()
    rows = sorted(result.json()["data"], key=lambda r: r["index"])
    if [r["index"] for r in rows] != list(range(len(texts))):
        raise ValueError("Incomplete embeddings")
    return [unit(row["embedding"]) for row in rows]


def terms(text):
    parts = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    return {
        term
        for part in parts
        for term in (
            [part]
            if part.isascii() or len(part) == 1
            else [part[i : i + 2] for i in range(len(part) - 1)]
        )
    }


class Search:
    def __init__(self, config):
        self.config = config
        self.lock = threading.Lock()
        self.retry = 0
        self.wake = threading.Event()

    def start(self):
        if self.config:
            threading.Thread(target=self.run, daemon=True, name="sticker-index").start()
            self.wake.set()

    def run(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            try:
                self.refresh()
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                TypeError,
                OverflowError,
            ) as exc:
                print("表情索引暂不可用", type(exc).__name__, flush=True)
                time.sleep(60)
                self.wake.set()

    def refresh(self):
        if not self.config:
            return
        with self.lock:
            with chat.lock:
                if not media.multiplier(chat.db):
                    return
                rows = media.catalog(chat.db)
                saved = dict(
                    chat.db.execute("SELECT sticker,signature FROM sticker_vectors")
                )
            pending = []
            for item in rows:
                text = description(item)
                sig = signature(self.config, text)
                if item["allowed"] and item["chance"] and saved.get(item["id"]) != sig:
                    pending.append((item["id"], sig, text))
            for start in range(0, len(pending), 8):
                batch = pending[start : start + 8]
                vectors = embed(self.config, [t for _, _, t in batch])
                with chat.lock, chat.db:
                    if not media.multiplier(chat.db):
                        return
                    current = {s["id"]: s for s in media.catalog(chat.db)}
                    for (sid, sig, _), v in zip(batch, vectors, strict=True):
                        row = current.get(sid)
                        if (
                            row
                            and row["allowed"]
                            and signature(self.config, description(row)) == sig
                        ):
                            chat.db.execute(
                                "INSERT OR REPLACE INTO sticker_vectors VALUES(?,?,?)",
                                (sid, sig, PACK.pack(*v)),
                            )

    def query(self, room, text):
        if not self.config or time.monotonic() < self.retry:
            return None
        with room.search_lock:
            if room.search_cache and room.search_cache[0] == text:
                return room.search_cache[1]
            try:
                vector = embed(self.config, [text])[0]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
                self.retry = time.monotonic() + 60
                return None
            room.search_cache = (text, vector)
            return vector

    def select(self, room, policy):
        with chat.lock:
            if (
                room.retired.is_set()
                or not room.recent
                or not media.multiplier(chat.db)
            ):
                return []
            text = "\n".join(room.recent)[-500:]
            now = time.time()
            rows = [
                r
                for r in media.catalog(chat.db)
                if r["allowed"]
                and r["chance"]
                and media.probability(chat.db, room.number, policy, r["id"], now) > 0
            ]
            vectors = (
                {
                    sid: (sig, blob)
                    for sid, sig, blob in chat.db.execute(
                        "SELECT sticker,signature,vector FROM sticker_vectors"
                    )
                }
                if self.config
                else {}
            )
        if not rows or not text.strip():
            return []
        query = self.query(room, text) if vectors else None
        words = terms(text)
        results = []
        for row in rows:
            desc = description(row)
            saved = vectors.get(row["id"])
            if (
                query
                and saved
                and saved[0] == signature(self.config, desc)
                and len(saved[1]) == PACK.size
            ):
                score = sum(
                    a * b for a, b in zip(query, PACK.unpack(saved[1]), strict=True)
                )
                if score < 0.42:
                    continue
            else:
                matches = words & terms(desc)
                if not matches:
                    continue
                score = min(0.8, 0.35 + 0.1 * len(matches))
            results.append((score + row["preference"] * 0.003, row))
        results.sort(key=lambda pair: pair[0], reverse=True)
        chosen = []
        with chat.lock:
            if room.retired.is_set() or not media.multiplier(chat.db):
                return []
            current = {s["id"]: s for s in media.catalog(chat.db)}
            now = time.time()
            for _, row in results:
                if (
                    current.get(row["id"]) == row
                    and media.probability(chat.db, room.number, policy, row["id"], now)
                    > 0
                ):
                    chosen.append(row)
                    if len(chosen) == 5:
                        break
        return chosen

    def inject(self, payload):
        from .rooms import directory, rooms

        replacements = {}

        def replace(match):
            bot = match[1]
            if bot not in replacements:
                with chat.lock:
                    room = next((r for r in rooms.values() if r.bot == bot), None)
                result = ""
                if room:
                    try:
                        result = media.candidate_prompt(
                            self.select(room, settings.participation(directory(bot)))
                        )
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        print("跳过表情检索", type(exc).__name__, flush=True)
                replacements[bot] = result
            return replacements[bot]

        for message in payload.get("messages", []):
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                message["content"] = MARK.sub(replace, content)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        part["text"] = MARK.sub(replace, part["text"])
