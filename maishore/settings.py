import json
import threading

import tomlkit
import win32crypt

from . import persona as card

lock = threading.Lock()


def set_stickers(app):
    bot = app / "config/bot_config.toml"
    doc = tomlkit.parse(bot.read_text("utf8"))
    style = doc["chat"]["reply_style"]
    marker = "\n可用表情编号和场景："
    current = style["group_chat_prompt"]
    updated = (
        current.partition(marker)[0].partition("\nMAISHORE_GALLERY_")[0]
        + "\nMAISHORE_GALLERY_"
        + app.name
    )
    if current != updated:
        style["group_chat_prompt"] = updated
        tmp = bot.with_suffix(".new")
        tmp.write_text(tomlkit.dumps(doc), "utf8")
        tmp.replace(bot)


def participation(app):
    path = app / "config/participation.json"
    policy = {
        "silence": "auto",
        "minutes": 15,
        "burst": 0,
        "pictureGap": 0,
        "checkBeforeSend": True,
    }
    if path.exists():
        policy.update(json.loads(path.read_text("utf8")))
    policy.pop("pictureChance", None)
    return policy


def vector_settings(home, body=None):
    path = home / "pc/vector.json"
    v = json.loads(path.read_text("utf8")) if path.exists() else {}
    if body is not None:
        data = json.loads(body)

        def field(key, limit):
            value = data[key].strip()
            if len(value) > limit:
                raise ValueError
            return value

        v.update(
            enabled=data.get("vecEnabled") is True,
            url=field("vecUrl", 500),
            model=field("vecName", 128),
        )
        if v["url"] and not v["url"].startswith("https://"):
            raise ValueError
        if secret := field("vecKey", 1000):
            v["secret"] = win32crypt.CryptProtectData(
                secret.encode(), "dafeiyu", None, None, None, 1
            ).hex()
        if v["enabled"] and (
            not v.get("secret")
            or v["model"] != "qwen3.7-text-embedding-flash"
            or not valid_url(v["url"])
        ):
            raise ValueError
        tmp = path.with_suffix(".new")
        tmp.write_text(json.dumps(v), "utf8")
        tmp.replace(path)
    return {
        "vecEnabled": bool(v.get("enabled")),
        "vecUrl": v.get("url", ""),
        "vecName": v.get("model", ""),
        "hasKey": bool(v.get("secret")),
    }


def settings(home, app, body=None):
    bot = app / "config/bot_config.toml"
    d = tomlkit.parse(bot.read_text("utf8"))
    persona = d["personality"]
    timing = d["chat"]["reply_timing"]
    style = d["expression"]["learning_list"][0]
    jargon = d["jargon"]["learning_list"][0]
    policy = participation(app)
    splitter = d["response_splitter"]
    if body is not None:
        data = json.loads(body)

        def field(key, limit=1200, blank=False):
            value = data[key].strip()
            if len(value) > limit or (not blank and not value):
                raise ValueError
            return value

        talk, count = int(data["talk"]), int(data["contextCount"])
        if not 0 <= talk <= 100 or not 5 <= count <= 150:
            raise ValueError
        sections = card.split(persona["personality"])
        sections.update({k: data[k] for k in card.SECTIONS if k in data})
        persona.update(
            personality=card.compose(sections),
            behavior_style=field("behaviorText"),
            reply_style=field("replyText"),
        )
        gap = int(data.get("pictureGap", policy["pictureGap"]))
        if not 0 <= gap <= 1440:
            raise ValueError
        mode = data["debounce"]
        minutes, burst, split = (
            int(data["minutes"]),
            int(data["burst"]),
            int(data["split"]),
        )
        if (
            mode not in ("off", "fast", "natural", "steady")
            or data["silence"] not in ("off", "auto", "fixed")
            or not 1 <= minutes <= 1440
            or not 0 <= burst <= 10
            or not 1 <= split <= 6
            or (burst and split > burst)
        ):
            raise ValueError
        policy.update(
            silence=data["silence"],
            minutes=minutes,
            burst=burst,
            pictureGap=gap,
            checkBeforeSend=data.get("checkBeforeSend", policy["checkBeforeSend"])
            is True,
        )
        timing.update(
            talk_value=talk / 100,
            message_debounce_mode=mode,
            mentioned_bot_reply=data["mention"] is True,
            inevitable_at_reply=data["atReply"] is True,
            planner_message_steering=data["steer"] is True,
        )
        splitter.update(max_split_num=split, enable=split > 1)
        d["chat"]["max_context_size"] = count
        style["learn"] = data["learnStyle"] is True
        jargon["learn"] = data["learnJargon"] is True
        temp = bot.with_suffix(".new")
        temp.write_text(tomlkit.dumps(d), "utf8")
        temp.replace(bot)
        temp = bot.with_suffix(".policy")
        temp.write_text(json.dumps(policy), "utf8")
        temp.replace(bot.with_name("participation.json"))
    return {
        **policy,
        "split": splitter["max_split_num"] if splitter["enable"] else 1,
        "debounce": timing["message_debounce_mode"],
        "mention": timing["mentioned_bot_reply"],
        "atReply": timing["inevitable_at_reply"],
        "steer": timing["planner_message_steering"],
        **card.split(persona["personality"]),
        "behaviorText": persona["behavior_style"],
        "replyText": persona["reply_style"],
        "talk": round(timing["talk_value"] * 100),
        "contextCount": d["chat"]["max_context_size"],
        "learnStyle": style["learn"],
        "learnJargon": jargon["learn"],
    }


def valid_url(url):
    import re

    return re.fullmatch(
        r"https://(?:ws-[a-z0-9]+[.]cn-beijing[.]maas|dashscope)[.]aliyuncs[.]com/compatible-mode/v1",
        url,
    )


def vector_config(home):
    path = home / "pc/vector.json"
    if not path.exists():
        return None
    v = json.loads(path.read_text("utf8"))
    if not v.get("secret") or not v.get("enabled", False):
        return None
    if not valid_url(v["url"]):
        raise ValueError("请使用百炼北京兼容接口地址")
    if v["model"] != "qwen3.7-text-embedding-flash":
        raise ValueError("MaiShore 仅支持 1024 维的千问 Flash 文本向量")
    key = win32crypt.CryptUnprotectData(
        bytes.fromhex(v["secret"]), None, None, None, 0
    )[1].decode()
    return v["url"] + "/embeddings", v["model"], key
