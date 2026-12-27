"""Small, version-checked extension of the local MaiBot 1.5.0 group scheduler."""

import hashlib

from .paths import APP

ORIGINAL = "9ac10565544ddab80fb1621328b3cd0ada724d601da0dade151f36d49a1519c8"
HELPER = """
# MaiShore: per-room timing override for MaiBot 1.5.0
def _maishore_interval(default):
    import json
    from src.config.config import BOT_CONFIG_PATH

    try:
        options = json.loads(BOT_CONFIG_PATH.with_name("participation.json").read_text("utf8"))
    except (OSError, ValueError):
        return default
    mode = options.get("silence")
    if mode == "off":
        return None
    if mode == "fixed":
        return options["minutes"] * 60
    return default
"""
CHANGES = [
    (
        "        if interval is not None:\n            self._silence_task",
        "        interval = _maishore_interval(interval)\n        if interval is not None:\n            self._silence_task",
    ),
    (
        "                if (\n                    runtime._last_message_received_at != received_at",
        """                if _maishore_interval(interval) != interval:
                    self._arm_silence_check()
                    return
                if (
                    runtime._last_message_received_at != received_at""",
    ),
    (
        "    def accept_wait_timeout(self) -> bool:\n        runtime = self._runtime",
        """    def accept_wait_timeout(self) -> bool:
        if _maishore_interval(-1) != -1:
            return False
        runtime = self._runtime""",
    ),
]


def install(root=APP):
    path = root / "src/maisaka/scenes/group_scheduling.py"
    source = path.read_bytes()
    if source.endswith(HELPER.encode()):
        return
    if hashlib.sha256(source).hexdigest() != ORIGINAL:
        raise RuntimeError("麦麦调度器版本不匹配，未修改文件")
    code = source.decode()
    for old, new in CHANGES:
        if code.count(old) != 1:
            raise RuntimeError("麦麦调度器不兼容")
        code = code.replace(old, new)
    code += HELPER
    compile(code, str(path), "exec")
    temp = path.with_suffix(".new")
    temp.write_bytes(code.encode())
    temp.replace(path)


# Keep this hook inside the engine so discarded text never enters its sent history.
REPLY_HASH = "ba51d8e4f6630a731791b7c3f73c9d18a26bbf703a9c37025006edfd40529c4c"
REPLY_ANCHOR = "            previous_sent_message = None\n            for index, reply_item in enumerate(reply_items):"
REPLY_CHECK = """            if _maishore_defer(tool_ctx.runtime):
                return tool_ctx.build_success_result(
                    "reply", "有新群消息，旧草稿未发送。请结合待处理消息再决定是否回复。",
                    structured_content={"msg_id": target_message_id, "reply_text": "",
                                        "reply_segments": [], "send_results": [], "deferred": True},
                    metadata={"deferred": True},
                )
"""
REPLY_HELPER = """
# MaiShore: check the room inbox once before sending the first bubble.
def _maishore_defer(runtime):
    import json
    import time
    from src.config.config import BOT_CONFIG_PATH

    if runtime.chat_stream.platform != "dafeiyu" or not runtime._has_pending_messages():
        return False
    now = time.monotonic()
    if now < getattr(runtime, "_maishore_resume_at", 0):
        return False
    try:
        policy = json.loads(BOT_CONFIG_PATH.with_name("participation.json").read_text("utf8"))
    except FileNotFoundError:
        policy = {}
    except (OSError, ValueError):
        return False
    if not policy.get("checkBeforeSend", True):
        return False
    runtime._maishore_resume_at = now + 12
    return True
"""


def install_reply_check(root=APP):
    path = root / "src/maisaka/builtin_tool/reply.py"
    source = path.read_bytes()
    if source.endswith(REPLY_HELPER.encode()) and REPLY_CHECK.encode() in source:
        return
    if (
        hashlib.sha256(source).hexdigest() != REPLY_HASH
        or source.count(REPLY_ANCHOR.encode()) != 1
    ):
        raise RuntimeError("麦麦回复模块版本不匹配，未修改文件")
    code = (
        source.decode().replace(REPLY_ANCHOR, REPLY_CHECK + REPLY_ANCHOR) + REPLY_HELPER
    )
    compile(code, str(path), "exec")
    tmp = path.with_suffix(".new")
    tmp.write_bytes(code.encode())
    tmp.replace(path)
