"""One-way import of a confirmed Studio manifest into a stopped local service."""

import argparse
import base64
import hashlib
import json
import sqlite3
from pathlib import Path

from . import media
from .paths import HOME


def import_confirmed(db, manifest):
    folder = manifest.resolve().parent
    data = json.loads(manifest.read_text("utf-8-sig"))
    if data["version"] != 1:
        raise ValueError("Unsupported manifest version")
    added = skipped = 0
    with db:
        db.execute("BEGIN IMMEDIATE")
        media.initialize(db)
        for key, entry in data["items"].items():
            if entry.get("confirmed") is not True:
                continue
            path = (folder / entry["file"]).resolve(strict=True)
            if (
                not path.is_relative_to(folder)
                or not path.is_file()
                or path.stat().st_size > media.MAX_BYTES
            ):
                raise ValueError("Invalid image path or size")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != key:
                raise ValueError("Image changed since annotation")
            if db.execute(
                "SELECT 1 FROM stickers WHERE source_hash=?", (key,)
            ).fetchone():
                skipped += 1
                continue
            mime, _ = media.read_image(base64.b64encode(raw).decode())
            media.change(
                db,
                {**entry, "action": "add", "allowed": True},
                (mime, raw),
                source_hash=key,
            )
            added += 1
    return added, skipped


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    path = HOME / "pc/rooms.sqlite3"
    if not path.is_file():
        raise SystemExit("Start MaiShore once to create the database first.")
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        added, skipped = import_confirmed(conn, args.manifest)
        print(f"Imported {added}, skipped {skipped} existing images.")
    finally:
        conn.close()
