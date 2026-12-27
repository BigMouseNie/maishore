import json
import queue
import re
import secrets
import shutil
import sys
import threading
import time
from collections import deque

import tomlkit
from maim_message.message_base import (
    BaseMessageInfo,
    FormatInfo,
    GroupInfo,
    MessageBase,
    Seg,
    UserInfo,
)
from websockets.sync.client import connect

from . import chat, media, persona, settings
from .paths import APP, HOME, ROOT

PLATFORM = "dafeiyu"
BOT_ID = "900000000"


def configure_bot(bot, new):
    models = bot.with_name("model_config.toml")

    def read(p):
        return tomlkit.parse(p.read_text("utf8"))

    def save(p, data):
        temp = p.with_suffix(".new")
        temp.write_text(tomlkit.dumps(data), "utf8")
        temp.replace(p)

    typo = bot.parent / "builtin_plugins/chinese_typo/config.toml"
    if not typo.exists():
        typo.parent.mkdir(exist_ok=True, parents=True)
        typo.write_text(
            '[plugin]\nenabled = false\nconfig_version = "1.0.0"\n[typo]\nenabled = false\n',
            "utf8",
        )
    if typo.exists():
        cfg = read(typo)
        cfg["plugin"]["enabled"] = cfg["typo"]["enabled"] = False
        save(typo, cfg)
    d = read(bot)
    first = d["bot"]["platform"] != PLATFORM
    d["telemetry"]["enable"] = False
    d["agent"].update(enabled=False, planner_enabled=False)
    d["mcp"]["enable"] = False
    vector = settings.vector_config(HOME)
    d["a_memorix"]["plugin"]["enabled"] = bool(vector)
    d["a_memorix"]["embedding"].update(dimension=1024, model_name="auto")
    d["expression"]["use_vector_expression"] = False
    d["maim_message"].update(enabled=True, enable_api_server=False)
    if (
        new
        or not d["maim_message"]["auth_token"]
        or isinstance(d["maim_message"]["auth_token"], str)
    ):
        d["maim_message"]["auth_token"] = [secrets.token_hex(24)]
    if first:
        d["bot"].update(
            nickname="大肥鱼",
            platform=PLATFORM,
            qq_account=BOT_ID,
            platforms=[PLATFORM + ":" + BOT_ID],
            alias_names=["鲸鲸", "小鲸鱼", "鲸鱼娘"],
        )
        style = (ROOT / "config/persona.txt").read_text("utf8").strip()
        d["personality"].update(
            personality=style,
            behavior_style="像一起聊天的朋友，懂得接梗，知道什么时候不打扰。遇到追问先回看最近群消息，分清谁说的、提到的地点和约定，已有答案就直接回答。",
            reply_style="通常用一两句口语短句，具体接住上一句话，不复读。",
            multiple_probability=0.0,
        )
        d["chat"].update(max_context_size=60, enable_reply_at=False)
        d["chat"]["reply_timing"].update(talk_value=1.0, inevitable_at_reply=True)
        d["response_splitter"]["max_split_num"] = 2
        d["emoji"]["steal_emoji"] = False
    d["personality"]["personality"] = persona.migrate(d["personality"]["personality"])
    save(bot, d)
    model = read(models)
    for name in ("planner", "replyer", "utils", "learner", "fast_model"):
        model["model_task_config"][name]["model_list"] = ["deepseek-v4-flash"]
    for name in ("embedding", "image_embedding", "vlm", "voice", "tts", "memory"):
        model["model_task_config"][name]["model_list"] = []
    if vector:
        model["model_task_config"]["embedding"]["model_list"] = [vector[1]]
        model["model_task_config"]["memory"]["model_list"] = ["deepseek-v4-flash"]
    save(models, model)
    return d["maim_message"]["auth_token"][0]


def configure_gateway():
    host = WORK / "host/config.toml"
    catalog = WORK / "host/model_catalog.toml"
    h = tomlkit.parse(host.read_text("utf8"))
    h["webui"].update(hosts=["127.0.0.1"], port=19353)
    host.write_text(tomlkit.dumps(h), "utf8")
    vector = settings.vector_config(HOME)
    m = tomlkit.parse(catalog.read_text("utf8"))
    provider = next(p for p in m["api_providers"] if p["name"] == "DeepSeek")
    provider["base_url"] = "http://127.0.0.1:19354/v1"
    provider["api_key"] = secrets.token_hex(32)
    for section in ("models", "api_providers"):
        entries = m[section]
        for i in reversed(range(len(entries))):
            if (
                section == "models"
                and entries[i]["name"] == "qwen3.7-text-embedding-flash"
            ) or (
                section == "api_providers"
                and entries[i]["name"] != "DeepSeek"
                and entries[i]["base_url"] == provider["base_url"]
            ):
                del entries[i]
    if vector:
        m["api_providers"].append(
            {
                "name": "MaiShoreVector",
                "base_url": provider["base_url"],
                "api_key": provider["api_key"],
                "auth_type": "bearer",
                "max_retry": 1,
                "timeout": 30,
                "retry_interval": 2,
            }
        )
        m["models"].append(
            {
                "model_type": "embedding",
                "model_identifier": vector[1],
                "name": vector[1],
                "api_provider": "MaiShoreVector",
                "price_in": 0.0,
                "price_out": 0.0,
                "extra_params": {},
            }
        )
    catalog.write_text(tomlkit.dumps(m), "utf8")
    return provider["api_key"]


def make_packet(group, name, uid, nick, body, mid):
    info = BaseMessageInfo(
        platform=PLATFORM,
        message_id=mid,
        time=time.time(),
        group_info=GroupInfo(PLATFORM, group, name),
        user_info=UserInfo(PLATFORM, uid, nick, nick),
        format_info=FormatInfo(["text", "at"], ["text", "reply", "at", "seglist"]),
    )
    match = re.match(r"^[＠@](?:大肥鱼|ai\b)\s*", body, re.IGNORECASE)
    seg = Seg("text", body)
    if match:
        seg = Seg(
            "seglist", [Seg("at", BOT_ID), Seg("text", body[match.end() :] or "大肥鱼")]
        )
    return MessageBase(info, seg, body).to_dict()


def text_of(seg):
    if not isinstance(seg, dict):
        return ""
    if seg.get("type") == "text":
        return str(seg["data"])
    if seg.get("type") == "seglist":
        return "".join(text_of(s) for s in seg["data"])
    return ""


# Each room owns its queue, credentials, worker and data directory.
WORK = HOME / "isolated"
TEMPLATE = HOME / "template"
rooms = {}
lifecycle = threading.RLock()


def directory(bot):
    if not re.fullmatch(r"[a-f0-9]{32}", bot):
        raise ValueError("Bad bot identifier")
    root = WORK / "bots"
    path = root / bot
    if (
        root.resolve() != WORK.resolve() / "bots"
        or path.resolve() != root.resolve() / bot
    ):
        raise ValueError("Unexpected bot directory")
    return path


def registry():
    if str(APP) not in sys.path:
        sys.path.append(str(APP))
    from src.host.registry import Registry

    return Registry(WORK)


def control(action, bot):
    import asyncio

    from src.host.control import control_request

    return asyncio.run(control_request(WORK, action, bot))


def provision(bot, source, new):
    dest = directory(bot)
    if not (dest / "config/bot_config.toml").is_file():
        dest.mkdir(exist_ok=True, parents=True)
        for section in ("logs", "temp", "plugins", "data", "config"):
            (dest / section).mkdir(exist_ok=True)
        for name in (
            "model_config.toml",
            "builtin_plugins/chinese_typo/config.toml",
            "bot_config.toml",
            "participation.json",
        ):
            target = dest / "config" / name
            target.parent.mkdir(exist_ok=True, parents=True)
            if (
                name
                in ("participation.json", "builtin_plugins/chinese_typo/config.toml")
                and not (source / name).exists()
            ):
                continue
            shutil.copyfile(source / name, target)
        new = True
    token = configure_bot(dest / "config/bot_config.toml", new)
    settings.set_stickers(dest)
    reg = registry()
    if bot not in {r.bot_id for r in reg.list_bots()}:
        reg.add_bot(
            "Fish-" + bot[:12],
            dest,
            owned=True,
            initialization="initialized",
            bot_id=bot,
        )
        reg.set_desired_state(bot, "stopped")
    return token


class Room:
    def __init__(self, number, uuid, bot, token):
        self.number, self.uuid, self.bot, self.token = number, uuid, bot, token
        self.group = str(int(uuid[:15], 16))
        self.events = deque(maxlen=100)
        self.event_version = 0
        self.event_epoch = secrets.token_hex(8)
        self.last_input = None
        self.recent = deque(maxlen=3)
        self.search_lock = threading.Lock()
        self.search_cache = None
        self.outbox = queue.Queue(maxsize=128)
        self.retired = threading.Event()
        self.online = threading.Event()
        self.wake = threading.Event()
        self.worker = threading.Thread(target=self.run, daemon=True)

    def record(self, title, detail="", **extra):
        # Only operational metadata belongs here. Never store prompts or message bodies.
        with chat.lock:
            if not self.retired.is_set():
                self.event_version += 1
                self.events.appendleft(
                    {"time": time.time(), "title": title, "detail": detail, **extra}
                )

    def receive(self, data):
        info = data.get("message_info") or {}
        group = (info.get("group_info") or {}).get("group_id")
        body = text_of(data.get("message_segment")).strip()
        if str(group) != self.group or not body or info.get("platform") != PLATFORM:
            return
        with chat.lock:
            if self.retired.is_set() or rooms.get(self.number) is not self:
                return
            mid = info.get("message_id") or secrets.token_hex(12)
            policy = settings.participation(directory(self.bot))
            limit = policy["burst"]
            if limit:
                recent = chat.db.execute(
                    "SELECT uid FROM messages WHERE room=? ORDER BY seq DESC LIMIT ?",
                    (self.number, limit),
                ).fetchall()
                if len(recent) == limit and all(r[0] == "bot" for r in recent):
                    self.record("跳过回复", "已达到本房间连续气泡上限")
                    return
            report = {}
            body, attachment = media.choose(chat.db, body, self.number, policy, report)
            if report.get("reason"):
                self.record(
                    "未发图",
                    report["reason"],
                    sticker=report["sticker"],
                    percent=report["percent"],
                )
            if not body:
                return
            added = chat.add(
                self.number, "bot", "大肥鱼", body[:4000], "mai-" + str(mid), attachment
            )
            if added:
                extra = report if attachment else {}
                if self.last_input is not None:
                    extra["sinceInput"] = round(
                        (time.monotonic() - self.last_input) * 1000
                    )
                self.record("已发图" if attachment else "已发文字", **extra)
            chat.lock.notify_all()

    def run(self):
        self.wake.wait()
        retries = 0
        pending = None
        while not self.retired.is_set():
            try:
                if retries % 10 == 0:
                    with lifecycle:
                        if self.retired.is_set():
                            return
                        control("start", self.bot)
                with connect(
                    f"ws://127.0.0.1:19353/maim/{self.bot}/ws",
                    additional_headers={
                        "platform": PLATFORM,
                        "authorization": self.token,
                    },
                    proxy=None,
                    open_timeout=4,
                    close_timeout=1,
                ) as ws:
                    self.online.set()
                    self.record("麦麦已连接")
                    retries = 0
                    while not self.retired.is_set():
                        while pending is not None or not self.outbox.empty():
                            if pending is None:
                                pending = self.outbox.get_nowait()
                            ws.send(json.dumps(pending, ensure_ascii=False))
                            pending = None
                        try:
                            self.receive(json.loads(ws.recv(timeout=0.15)))
                        except TimeoutError:
                            continue
            except Exception as exc:  # noqa: BLE001 - Keep the room bridge alive across worker restarts.
                if self.online.is_set() or not retries:
                    self.record("等待连接", type(exc).__name__)
                self.online.clear()
                print("房间", self.number, "等待连接", type(exc).__name__, flush=True)
                retries += 1 if type(exc).__name__ == "InvalidStatus" else 10
                self.retired.wait(2)


def register_room(rid):
    with chat.lock, chat.db:
        chat.db.execute(
            "INSERT OR IGNORE INTO room_ai VALUES(?,?,?)",
            (rid, secrets.token_hex(16), secrets.token_hex(16)),
        )
        uid, bot = chat.db.execute(
            "SELECT uuid,bot FROM room_ai WHERE room=?", (rid,)
        ).fetchone()
    token = provision(bot, template, False)
    with chat.lock:
        rooms[rid] = Room(rid, uid, bot, token)
        rooms[rid].worker.start()


def prepare():
    global template
    (template,) = (TEMPLATE / "bots").glob("*/config")
    (WORK / "host").mkdir(parents=True, exist_ok=True)
    for name in ("model_catalog.toml", "config.toml"):
        dest = WORK / "host" / name
        if not dest.exists():
            shutil.copyfile(TEMPLATE / "host" / name, dest)
    reg = registry()
    if not reg.exists():
        reg.create()
    with chat.lock, chat.db:
        chat.db.execute("""CREATE TABLE IF NOT EXISTS room_ai(
            room INTEGER PRIMARY KEY REFERENCES rooms(id) ON DELETE CASCADE,
            uuid TEXT NOT NULL UNIQUE,bot TEXT NOT NULL UNIQUE)""")
        ids = [r[0] for r in chat.db.execute("SELECT id FROM rooms ORDER BY id")]
    for record in reg.list_bots():
        reg.set_desired_state(record.bot_id, "stopped")
    for rid in ids:
        register_room(rid)
    return configure_gateway()


def change_room(room, delete):
    # Caller holds lifecycle. Reject late responses even after SQLite reuses a room number.
    with chat.lock:
        room.retired.set()
        room.wake.set()
    try:
        if (
            room.online.is_set()
            or registry().get_bot(room.bot).desired_state == "running"
        ):
            control("stop", room.bot)
        if not delete:
            bot = secrets.token_hex(16)
            token = provision(bot, directory(room.bot) / "config", True)
        with chat.lock, chat.db:
            if delete:
                chat.db.execute("DELETE FROM messages WHERE room=?", (room.number,))
                chat.db.execute("DELETE FROM rooms WHERE id=?", (room.number,))
                del rooms[room.number]
            else:
                chat.db.execute(
                    "UPDATE room_ai SET bot=? WHERE room=?", (bot, room.number)
                )
                current = Room(room.number, room.uuid, bot, token)
                rooms[room.number] = current
                current.worker.start()
            chat.lock.notify_all()
    except Exception:
        with chat.lock:
            if rooms.get(room.number) is room:
                restored = Room(room.number, room.uuid, room.bot, room.token)
                rooms[room.number] = restored
                restored.worker.start()
        raise
    old = directory(room.bot)
    reg = registry()
    if reg.get_bot(room.bot).directory.resolve() != old.resolve():
        raise ValueError("Unexpected registration")
    reg.remove_bot(room.bot)
    shutil.rmtree(old)


class RoomChat(chat.Chat):
    def forward_message(self, room, title, uid, name, body, nonce):
        target = rooms.get(room)
        try:
            if target is None or target.retired.is_set():
                raise queue.Full
            target.outbox.put_nowait(
                make_packet(target.group, title, uid, name, body, nonce)
            )
            target.last_input = time.monotonic()
            target.record(
                "收到提及"
                if re.match(r"^[＠@](?:大肥鱼|ai\b)", body, re.IGNORECASE)
                else "收到普通消息",
                "等待实例启动" if not target.wake.is_set() else "已加入队列",
            )
            target.recent.append(body[-350:])
            target.wake.set()
        except queue.Full:
            if target:
                target.record("队列已满", "未转发给麦麦")
            chat.add(room, "bot", "大肥鱼", "服务繁忙，消息未转发。", nonce + "-full")
