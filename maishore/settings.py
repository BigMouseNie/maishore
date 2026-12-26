import json
import threading

import tomlkit
import win32crypt

lock = threading.Lock()


def settings(home, app, body=None):
    bot = app / "config/bot_config.toml"
    path = home / "pc/vector.json"
    v = json.loads(path.read_text("utf8")) if path.exists() else {}
    d = tomlkit.parse(bot.read_text("utf8"))
    persona = d["personality"]
    timing = d["chat"]["reply_timing"]
    style = d["expression"]["learning_list"][0]
    jargon = d["jargon"]["learning_list"][0]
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
        persona.update(
            personality=field("roleText", 6000),
            behavior_style=field("behaviorText"),
            reply_style=field("replyText"),
        )
        timing["talk_value"] = talk / 100
        d["chat"]["max_context_size"] = count
        style["learn"] = data["learnStyle"] is True
        jargon["learn"] = data["learnJargon"] is True
        v.update(
            enabled=data.get("vecEnabled") is True,
            url=field("vecUrl", 500, True),
            model=field("vecName", 128, True),
        )
        if v["url"] and not v["url"].startswith("https://"):
            raise ValueError
        if secret := field("vecKey", 1000, True):
            v["secret"] = win32crypt.CryptProtectData(
                secret.encode(), "dafeiyu", None, None, None, 1
            ).hex()
        if v["enabled"] and (
            not v.get("secret")
            or v["model"] != "qwen3.7-text-embedding-flash"
            or not valid_url(v["url"])
        ):
            raise ValueError
        path.write_text(json.dumps(v), "utf8")
        temp = bot.with_suffix(".new")
        temp.write_text(tomlkit.dumps(d), "utf8")
        temp.replace(bot)
    return {
        "vecEnabled": bool(v.get("enabled")),
        "roleText": persona["personality"],
        "behaviorText": persona["behavior_style"],
        "replyText": persona["reply_style"],
        "talk": round(timing["talk_value"] * 100),
        "contextCount": d["chat"]["max_context_size"],
        "learnStyle": style["learn"],
        "learnJargon": jargon["learn"],
        "vecUrl": v.get("url", ""),
        "vecName": v.get("model", ""),
        "hasKey": bool(v.get("secret")),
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
