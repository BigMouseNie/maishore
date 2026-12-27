"""Exercise MaiBot's actual group timer against an isolated room and a fake clock."""

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import timing


async def check(folder):
    modules = {
        "src.config.config": SimpleNamespace(
            BOT_CONFIG_PATH=folder / "bot_config.toml"
        ),
        "src.common.logger": Mock(),
        "src.maisaka.turn_trigger.messages": Mock(),
    }
    with (
        patch.dict(sys.modules, modules),
        patch.object(sys, "path", [str(timing.APP), *sys.path]),
    ):
        from src.maisaka.scenes import group_scheduling as group

        runtime = Mock(
            _running=True,
            _last_message_received_at=100,
            _agent_state="stop",
            _message_turn_scheduled=False,
            _focus_group=None,
        )
        runtime._is_reply_frequency_silent.return_value = False
        runtime._get_effective_reply_frequency.return_value = 1
        runtime._get_message_quiet_period_remaining_seconds.return_value = 0
        scheduler = group.GroupTurnScheduler(runtime)
        scheduler._context_interval = lambda: None
        policy = folder / "participation.json"
        ns = {}
        exec(timing.REPLY_HELPER, ns)  # noqa: S102 - exercise only the bundled hook in isolation
        defer = ns["_maishore_defer"]
        room = SimpleNamespace(
            chat_stream=SimpleNamespace(platform="dafeiyu"),
            _has_pending_messages=lambda: False,
        )
        assert not defer(room)
        room._has_pending_messages = lambda: True
        assert defer(room) and not defer(room)
        room._maishore_resume_at = 0
        policy.write_text(json.dumps({"checkBeforeSend": False}))
        assert not defer(room)
        policy.unlink()
        assert group.group_view_probability(0.5) == 0.25
        assert group._maishore_interval(17) == 17
        policy.write_text(json.dumps({"silence": "off"}))
        scheduler.observe_message()
        assert scheduler._silence_task is None and not scheduler.accept_wait_timeout()
        policy.write_text(json.dumps({"silence": "fixed", "minutes": 7}))
        assert (
            group._maishore_interval(17) == 420 and not scheduler.accept_wait_timeout()
        )
        with patch.object(group, "time", SimpleNamespace(time=lambda: 520)):
            scheduler.observe_message()
            await scheduler._silence_task
            runtime._enqueue_message_turn.assert_called_once()
            assert scheduler.consume_silence_trigger()
            scheduler.observe_message()
            assert scheduler._silence_task is None
        scheduler.close()


with tempfile.TemporaryDirectory() as temp:
    timing.install()
    timing.install_reply_check()
    timing.install_reply_check()
    asyncio.run(check(Path(temp)))
print("Room timer, one-shot wake and frequency OK")
