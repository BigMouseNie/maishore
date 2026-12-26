"""Exercise the PC interface against disposable rooms without external requests."""

import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import admin, chat, rooms


def serve(handler):
    server = admin.RoomServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, "http://127.0.0.1:" + str(server.server_port)


with (
    tempfile.TemporaryDirectory() as temp,
    patch.object(rooms.Room, "run", lambda self: None),
):
    admin.HOME = rooms.HOME = Path(temp)
    rooms.WORK = Path(temp) / "isolated"
    (rooms.HOME / "pc").mkdir()
    chat.initialize(Path(temp) / "rooms.sqlite3")
    rooms.prepare()
    chat_server, admin.CHAT = serve(rooms.RoomChat)
    panel, admin.PANEL = serve(admin.Panel)
    panel.vector = None
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", args=["--no-proxy-server"])
            p = browser.new_page()
            p.set_default_timeout(5000)
            errors = []
            p.on("pageerror", lambda e: errors.append(e.message))
            p.goto(admin.PANEL)
            p.wait_for_function("!saveSettings.disabled")
            assert p.request.get(admin.PANEL + "/users").status == 403
            p.fill("#titleInput", "Second")
            p.click("#create button")
            p.get_by_text("Second", exact=True).first.wait_for()
            assert len(chat.list_rooms()) == 2
            link = p.locator("#rooms article a").first.get_attribute("href")
            p.goto(link)
            p.click("#toggle")
            p.fill("#account", "tester")
            p.fill("#pass", "local-test-pass")
            p.fill("#nick", "Member")
            p.click("#go")
            p.wait_for_function("state.textContent.includes('已同步')")
            p.fill("#msg", "hello")
            p.click("#submitBtn")
            p.get_by_text("hello", exact=True).wait_for()
            assert len(chat.page(1)[0]) == 1 and not chat.page(2)[0]
            p.goto(admin.PANEL)
            p.click("#userTab")
            p.get_by_text("tester", exact=True).wait_for()
            assert not errors, errors
            browser.close()
    finally:
        for server in (panel, chat_server):
            server.shutdown()
            server.server_close()
        chat.db.close()
print("PC management, registration, room and user checks OK")
