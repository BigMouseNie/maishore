"""Exercise shared indexing and isolated room searches without contacting providers."""

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import chat, media, retrieval, rooms


def fake(config, texts):
    return [retrieval.unit([1, 0] + [0] * 1022) for _ in texts]


with (
    tempfile.TemporaryDirectory() as tmp,
    patch.object(retrieval, "embed", side_effect=fake) as calls,
):
    chat.initialize(Path(tmp) / "gallery.db")
    chat.create_room("second")
    db = chat.db
    first, second = [rooms.Room(i, str(i), str(i) * 32, "test") for i in (1, 2)]
    rooms.rooms[1] = first
    policy = {"pictureGap": 0}
    for i in range(6):
        media.change(
            db,
            {
                "action": "add",
                "label": f"开心{i}",
                "allowed": True,
                "chance": 80,
                "cooldown": 60,
            },
            ("image/jpeg", b"mock"),
        )
    config = ("local", "fake", "unused")
    search = retrieval.Search(config)
    search.refresh()
    media.change(db, {"action": "edit", "id": 1, "chance": 50}, None)
    retrieval.Search(config).refresh()
    assert calls.call_count == 1
    media.change(db, {"action": "edit", "id": 1, "label": "开心大笑"}, None)
    search.refresh()
    assert len(calls.call_args.args[1]) == 1 and calls.call_count == 2
    assert not search.select(first, policy)
    for room in (first, second):
        room.recent.append("开心")
        assert len(search.select(room, policy)) == 5
    assert calls.call_count == 4
    for i in range(1, 7):
        media.record_send(db, 1, i)
    first.recent.append("别的消息")
    assert not search.select(first, policy)
    assert len(search.select(second, policy)) == 5 and calls.call_count == 4
    payload = {"messages": [{"content": "角色 MAISHORE_GALLERY_" + first.bot}]}
    search.inject(payload)
    assert payload["messages"][0]["content"] == "角色 "
    second.recent.append("开心大笑")
    calls.side_effect = ValueError
    assert search.select(second, policy)[0]["id"] == 1
    media.change(db, {"action": "delete", "id": 1}, None)
    assert db.execute("SELECT count(*) FROM sticker_vectors").fetchone()[0] == 5
    media.change(db, {"action": "rate", "chance": 0}, None)
    assert not search.select(second, policy)
    db.close()
print("Sticker retrieval checks passed")
