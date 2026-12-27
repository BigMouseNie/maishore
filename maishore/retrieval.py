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


def query_text(recent):
    """Use previous turns only when the newest one is a follow-up."""
    lines = [
        re.sub(r"^[＠@](?:大肥鱼|ai\b)\s*", "", line, flags=re.IGNORECASE).strip()
        for line in recent
    ]
    latest = lines[-1] if lines else ""
    if not latest:
        return ""
    if re.fullmatch(
        r"(?:我也[是想要]?|我也是这样|同上|确实|对啊?|然后呢|这个|那个|来一张|再来一张|发个表情包?)[？?！!。]*",
        latest,
    ):
        return "\n".join(lines)[-500:]
    return latest[-350:]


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
        rows, report = self.rank(room, policy)
        room.record(
            "表情检索",
            report["summary"],
            ms=report["ms"],
            candidates=[r["name"] for r in rows],
        )
        return rows

    def rank(self, room, policy, sample=None):
        """Share ranking rules without changing live context during a preview."""
        start = time.monotonic()
        report = {"candidates": [], "filtered": [], "summary": "", "ms": 0}

        def finish(rows, reason):
            report["ms"] = round((time.monotonic() - start) * 1000)
            report["summary"] = reason
            return rows, report

        with chat.lock:
            if room.retired.is_set():
                return finish([], "房间已停用")
            text = query_text([sample] if sample is not None else room.recent)
            if not text:
                return finish([], "没有可检索的文字")
            if not media.multiplier(chat.db):
                return finish([], "全局发图已关闭")
            rows = []
            now = time.time()
            for row in media.catalog(chat.db):
                _, reason = media.eligibility(
                    chat.db, room.number, policy, row["id"], now
                )
                if reason:
                    if sample is not None:
                        report["filtered"].append(
                            {"name": row["name"], "reason": reason}
                        )
                else:
                    rows.append(row)
            if not rows:
                return finish([], "没有可用表情")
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
        query = None
        if vectors:
            if sample is None:
                query = self.query(room, text)
            else:
                try:
                    query = embed(self.config, [text])[0]
                except (
                    httpx.HTTPError,
                    ValueError,
                    KeyError,
                    TypeError,
                    OverflowError,
                ):
                    pass
        words = terms(text)
        results = []
        methods = set()
        for row in rows:
            desc = description(row)
            saved = vectors.get(row["id"])
            semantic = bool(
                query
                and saved
                and saved[0] == signature(self.config, desc)
                and len(saved[1]) == PACK.size
            )
            method = "向量" if semantic else "文字"
            methods.add(method)
            if semantic:
                score = sum(
                    a * b for a, b in zip(query, PACK.unpack(saved[1]), strict=True)
                )
                passed = score >= 0.42
                reason = f"相似度 {score:.3f} 低于 0.42"
            else:
                matches = words & terms(desc)
                score = min(0.8, 0.35 + 0.1 * len(matches))
                passed = bool(matches)
                reason = "文字无重合"
            if not passed:
                if sample is not None:
                    report["filtered"].append({"name": row["name"], "reason": reason})
                continue
            results.append((score + row["preference"] * 0.003, row, score, method))
        results.sort(key=lambda pair: pair[0], reverse=True)
        chosen = []
        with chat.lock:
            if room.retired.is_set() or not media.multiplier(chat.db):
                return finish([], "已停用")
            current = {s["id"]: s for s in media.catalog(chat.db)}
            now = time.time()
            for _, row, score, method in results:
                chance, reason = media.eligibility(
                    chat.db, room.number, policy, row["id"], now
                )
                if current.get(row["id"]) != row:
                    reason = "配置已变化，请重试"
                if reason or len(chosen) >= 5:
                    if sample is not None:
                        report["filtered"].append(
                            {"name": row["name"], "reason": reason or "排名在前五之外"}
                        )
                    continue
                chosen.append(row)
                if sample is not None:
                    report["candidates"].append(
                        {
                            "id": row["id"],
                            "name": row["name"],
                            "method": method,
                            "score": round(score, 3),
                            "percent": round(chance * 100, 2),
                            "label": row["label"],
                            "avoid": row["avoid"],
                        }
                    )
        mode = " / ".join(sorted(methods))
        if vectors and not query:
            mode += "（向量暂不可用）"
        return finish(chosen, f"{mode} · {len(chosen)} 张候选")

    def inject(self, payload):
        from .rooms import directory, rooms

        replacements = {}
        targets = set()
        # MaiBot 1.5's final reply instruction otherwise prohibits sticker markup.
        endings = [
            f"请注意不要输出多余内容(包括不必要的前后缀，冒号，{extra}表情包，at或 @等 )，只输出发言内容就好。\n现在，你说："
            for extra in ("", "括号，")
        ]

        def replace(match):
            bot = match[1]
            if bot not in replacements:
                with chat.lock:
                    room = next((r for r in rooms.values() if r.bot == bot), None)
                result = ""
                if room:
                    targets.add(room)
                    try:
                        result = media.candidate_prompt(
                            self.select(room, settings.participation(directory(bot)))
                        )
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        print("跳过表情检索", type(exc).__name__, flush=True)
                replacements[bot] = result
            return replacements[bot]

        parts = []
        for message in payload.get("messages", []):
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if isinstance(content, str):
                parts.append((message, "content"))
            elif isinstance(content, list):
                parts.extend(
                    (part, "text")
                    for part in content
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                )
        if not any(MARK.search(part[key]) for part, key in parts):
            return
        for part, key in parts:
            part[key] = MARK.sub(replace, part[key])
        target = next(iter(targets)) if len(targets) == 1 else None
        if not any(replacements.values()):
            return target
        for part, key in reversed(parts):
            tail = part[key].rstrip()
            for ending in endings:
                if tail.endswith(ending):
                    part[key] = tail[: -len(ending)] + (
                        "只输出群聊发言。若群友明确想看表情或情绪和候选图很贴切，"
                        "请在同一行文字末尾紧跟一个 [sticker:编号]，编号用上方候选中的数字。"
                        "不合适就只发文字。别说自己已经发图，系统可能因冷却跳过图片。\n现在，你说："
                    )
                    return target
        return target
