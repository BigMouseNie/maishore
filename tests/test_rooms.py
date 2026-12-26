"""Offline isolation regression. Use the MaiShore Python environment."""

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import chat
from maishore import rooms as engine

with tempfile.TemporaryDirectory() as tmp:
    engine.WORK = Path(tmp) / "isolated"
    engine.HOME = Path(tmp)
    (engine.HOME / "pc").mkdir()
    chat.initialize(Path(tmp) / "rooms.sqlite3")
    chat.create_room("Second")
    # Never start a worker or call an API in this test.
    with patch.object(engine.Room, "run", lambda self: None):
        engine.prepare()
        a, b = engine.rooms[1], engine.rooms[2]
        assert a.bot != b.bot and a.token != b.token and a.group != b.group
        first = engine.directory(a.bot)
        second = engine.directory(b.bot)
        (first / "data/probe").write_text("A")
        (second / "data/probe").write_text("B")
        packet = engine.make_packet(
            a.group, "A", "10000001", "Member", "Test", "mock-1"
        )
        b.receive(packet)
        assert not chat.page(2)[0]
        a.receive(packet)
        assert len(chat.page(1)[0]) == 1
        with chat.db:
            chat.db.execute("UPDATE rooms SET code='changed' WHERE id=1")
        engine.change_room(a, False)
        new = engine.rooms[1]
        assert a.uuid == new.uuid and a.bot != new.bot and a.token != new.token
        assert (
            not first.exists()
            and not (engine.directory(new.bot) / "data/probe").exists()
        )
        assert (second / "data/probe").read_text() == "B"
        packet["message_info"]["message_id"] = "late"
        a.receive(packet)
        assert len(chat.page(1)[0]) == 1
        engine.change_room(new, True)
        assert not chat.page(1)[0] and not engine.directory(new.bot).exists()
        assert len(chat.list_rooms()) == 1 and engine.rooms[2] is b
    chat.db.close()
print("Room isolation, invitation rotation, reset, late reply and deletion OK")
