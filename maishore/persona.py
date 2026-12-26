"""Round-trip the room's editable sections in MaiBot's personality string."""

import hashlib

from .paths import ROOT

DEFAULT = ROOT / "config/persona.txt"
LEGACY = "ff2398763161cd3baab986e566856361670f876c9e9002119b207b338709d6e1"
SECTIONS = {
    "roleText": "身份与外貌",
    "temperText": "性格与情绪",
    "friendsText": "群友关系",
    "contextText": "理解上下文",
    "voiceText": "措辞与节奏",
    "jokesText": "昵称与玩笑",
    "abilityText": "能力边界",
    "privacyText": "个人隐私",
    "secretText": "密钥与内部信息",
    "actionText": "危险操作",
    "refusalText": "遇到越界请求时的回应",
}


def marker(title):
    return f"【{title}】\n"


def migrate(text):
    normalized = text.replace("\r\n", "\n").strip()
    if hashlib.sha256(normalized.encode()).hexdigest() == LEGACY:
        return DEFAULT.read_text("utf8").strip()
    return text


def split(text):
    text = migrate(text)
    result = {}
    for key, title in SECTIONS.items():
        head = marker(title).rstrip()
        if head not in text:
            # Preserve custom cards. Never silently replace a user's own writing.
            return {k: text if k == "roleText" else "" for k in SECTIONS}
        result[key] = text.index(head)
    if list(result.values()) != sorted(result.values()) or result["roleText"] != 0:
        return {k: text if k == "roleText" else "" for k in SECTIONS}
    ends = [*list(result.values())[1:], len(text)]
    return {
        key: text[start + len(marker(SECTIONS[key]).rstrip()) : end].strip()
        for (key, start), end in zip(result.items(), ends, strict=True)
    }


def compose(fields):
    parts = []
    for key, title in SECTIONS.items():
        value = fields[key].strip()
        if len(value) > (6000 if key == "roleText" else 1200) or any(
            marker(t).strip() in value for t in SECTIONS.values()
        ):
            raise ValueError
        parts.append(marker(title) + value)
    result = "\n\n".join(parts).rstrip()
    if not fields["roleText"].strip() or len(result) > 12000:
        raise ValueError
    return result
