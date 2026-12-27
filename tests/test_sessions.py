"""Exercise two active chat clients against a disposable local database."""

import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import chat

with tempfile.TemporaryDirectory() as tmp:
    chat.initialize(Path(tmp) / "session.db")
    with chat.db:
        chat.db.execute("CREATE TABLE room_ai(room INTEGER PRIMARY KEY, uuid TEXT)")
        chat.db.execute("INSERT INTO room_ai VALUES(1,'test-room')")
    server = ThreadingHTTPServer(("127.0.0.1", 0), chat.Chat)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with (
            httpx.Client(
                base_url=f"http://127.0.0.1:{server.server_port}",
                trust_env=False,
                timeout=4,
            ) as client,
            ThreadPoolExecutor(2) as pool,
        ):
            devices = []
            for name in ("alice", "bob"):
                user = (
                    client.post(
                        "/account",
                        json={
                            "cmd": "register",
                            "login": name,
                            "nick": name,
                            "password": "test-example",
                        },
                    )
                    .raise_for_status()
                    .json()
                )
                headers = {"X-Session": user["key"], "X-Room": "test-room"}
                client.post(
                    "/join", headers=headers, json={"code": chat.list_rooms()[0][1]}
                ).raise_for_status()
                devices.append(headers)
            a, b = devices
            waiting = threading.Event()
            original = chat.lock.wait_for

            def observe(*args, **kwargs):
                waiting.set()
                return original(*args, **kwargs)

            with patch.object(chat.lock, "wait_for", side_effect=observe):
                pending = pool.submit(
                    client.get, "/messages", headers={**b, "After": "0", "Wait": "1"}
                )
                assert waiting.wait(2)
                data = {"body": "hello", "nonce": "1" * 24}
                client.post("/messages", headers=a, json=data).raise_for_status()
                assert pending.result().json()["rows"][0][3] == "hello"
                assert client.post("/messages", headers=b, json=data).status_code == 409
                waiting.clear()
                pending = pool.submit(
                    client.get, "/messages", headers={**b, "After": "1", "Wait": "1"}
                )
                assert waiting.wait(2)
                assert chat.accounts.delete_user(
                    {"login": "bob", "uid": user["uid"], "confirm": user["uid"]}
                )
                assert pending.result().status_code == 401
                assert client.post("/messages", headers=b, json=data).status_code == 401
                assert len(client.get("/messages", headers=a).json()["rows"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        chat.db.close()
print("Two-client delivery, conflicting retries and deletion while waiting OK")
