"""Check rolling per-room sticker probabilities without network or image generation."""

import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import chat, media

with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "test.db"
    with sqlite3.connect(path) as legacy:
        legacy.execute(
            "CREATE TABLE gallery_settings(id INTEGER PRIMARY KEY CHECK(id=1),chance INTEGER NOT NULL CHECK(chance BETWEEN 0 AND 100))"
        )
        legacy.execute("INSERT INTO gallery_settings VALUES(1,67)")
    legacy.close()
    chat.initialize(path)
    assert media.multiplier(chat.db) == 67
    media.change(chat.db, {"action": "rate", "chance": 100}, None)
    chat.create_room("second")
    db = chat.db
    policy = {"pictureGap": 0}
    with db:
        for label in ("开心", "难过"):
            media.change(
                db,
                {
                    "action": "add",
                    "label": label,
                    "allowed": True,
                    "chance": 80,
                    "minutes": 5,
                    "decay": 50,
                },
                ("image/jpeg", b"mock"),
            )

    def rate(now):
        return media.probability(db, 1, policy, 1, now)

    def deliver(now, nonce):
        with (
            patch("time.time", return_value=now),
            patch.object(media.secrets, "randbelow", return_value=0),
        ):
            body, attachment = media.choose(db, "[sticker:1]", 1, policy)
            return chat.add(1, "bot", "bot", body, nonce, attachment)

    assert rate(1000) == 0.8
    assert deliver(1000, "first") and not deliver(1001, "first")
    assert rate(1010) == 0.4
    media.change(db, {"action": "rate", "chance": 200}, None)
    assert rate(1010) == 0.8
    assert media.probability(db, 2, policy, 1, 1010) == 1
    for invalid in (-1, 201):
        try:
            media.change(db, {"action": "rate", "chance": invalid}, None)
        except ValueError:
            continue
        raise AssertionError("invalid multiplier accepted")
    media.change(db, {"action": "rate", "chance": 100}, None)
    assert media.probability(db, 2, policy, 1, 1010) == 0.8
    assert media.probability(db, 1, policy, 2, 1010) == 0.8
    assert deliver(1100, "second")
    assert rate(1200) == 0.2
    media.change(db, {"action": "rate", "chance": 50}, None)
    assert rate(1200) == 0.1
    media.change(
        db,
        {"action": "edit", "id": 1, "chance": 50, "cooldown": 60, "maxUses": 2},
        None,
    )
    assert rate(1150) == 0
    assert rate(1200) == 0
    assert media.probability(db, 2, policy, 1, 1200) == 0.25
    assert rate(1300) == 0.125
    media.change(db, {"action": "rate", "chance": 0}, None)
    assert not media.prompt(db) and rate(1400) == 0
    media.change(db, {"action": "rate", "chance": 100}, None)
    media.change(
        db, {"action": "edit", "id": 1, "chance": 80, "cooldown": 0, "maxUses": 0}, None
    )
    assert media.probability(db, 1, dict(policy, pictureGap=5), 1, 1200) == 0
    with (
        patch("time.time", return_value=1200),
        patch.object(media.secrets, "randbelow", return_value=900000),
    ):
        assert media.choose(db, "你好[sticker:1]", 1, policy) == ("你好", None)
    db.close()
    chat.initialize(path)
    db = chat.db
    assert rate(1299) == 0.2 and rate(1300) == 0.4 and rate(1400) == 0.8
    with db:
        for decay, expected in [(0, 0.8), (100, 0)]:
            media.change(
                db,
                {
                    "action": "edit",
                    "id": 1,
                    "label": "开心",
                    "allowed": True,
                    "chance": 80,
                    "minutes": 5,
                    "decay": decay,
                },
                None,
            )
            assert rate(1200) == expected
        media.change(db, {"action": "delete", "id": 1}, None)
        assert db.execute("select count(*) from sticker_sends").fetchone() == (0,)
        assert db.execute(
            "select count(*) from messages where asset_id is not null"
        ).fetchone() == (2,)
    db.close()
print("Sticker history, duplicate suppression, isolation, expiry and limits OK")
