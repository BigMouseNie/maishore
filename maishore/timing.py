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
