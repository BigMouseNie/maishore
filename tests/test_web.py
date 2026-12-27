"""Exercise the PC interface against disposable rooms without external requests."""

import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import admin, chat, retrieval, rooms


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
    chat_server, api = serve(rooms.RoomChat)
    panel, admin.PANEL = serve(admin.Panel)
    panel.vector = None
    panel.search = retrieval.Search(None)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", args=["--no-proxy-server"])
            p = browser.new_page()
            p.set_default_timeout(5000)
            errors = []
            p.on("pageerror", lambda e: errors.append(e.message))
            p.goto(admin.PANEL + "/#" + admin.admin_key)
            p.wait_for_function("!saveSettings.disabled")
            assert p.request.get(admin.PANEL + "/users").status == 403
            assert p.request.get(admin.PANEL + "/dashboard").status == 403
            assert p.request.get(admin.PANEL + "/availability").status == 403
            p.click('nav [data-tab="1"]')
            assert "密钥" not in p.input_value("#roleText")
            assert "密钥" in p.input_value("#secretText")
            p.get_by_text("限制与回应", exact=False).first.click()
            p.fill("#refusalText", "测试独立拒绝语气")
            p.click('nav [data-tab="2"]')
            assert p.is_checked("#checkBeforeSend")
            p.uncheck("#checkBeforeSend")
            p.select_option("#silence", "fixed")
            p.fill("#minutes", "7")
            p.select_option("#burst", "1")

            assert "暂不发送" in p.inner_text("#burstExample")
            p.click('nav [data-tab="4"]')
            p.fill("#pictureGap", "10")
            p.click("#saveSettings")
            p.wait_for_function("settingsNotice.textContent.includes('已保存')")
            p.reload()
            p.wait_for_function("!saveSettings.disabled")
            assert (
                p.input_value("#silence") == "fixed"
                and p.input_value("#minutes") == "7"
                and p.input_value("#split") == "1"
            )
            assert p.input_value("#pictureGap") == "10"
            assert not p.is_checked("#checkBeforeSend")
            assert p.input_value("#refusalText") == "测试独立拒绝语气"
            assert "小鲸鱼" in p.input_value("#roleText")
            assert not (admin.HOME / "pc/vector.json").exists()
            p.click("#modelTab")
            p.click("#saveVector")
            p.wait_for_function("vectorNote.textContent.includes('已保存')")
            p.click("#galleryTab")
            p.click("#upload summary")
            p.set_input_files(
                "#picFile", Path(__file__).resolve().parents[1] / "web/avatar.jpg"
            )
            p.fill("#picLabel", "开心")
            p.fill("#picDraft [name=chance]", "80")
            assert "发过 2 次 20%" in p.inner_text("#picDraft .forecast")
            p.fill("#picDraft [name=chance]", "100")
            p.fill("#picDraft [name=minutes]", "8")
            p.click("#picAdd")
            p.wait_for_function(
                "document.querySelector('#picList img')?.naturalWidth>0"
            )
            p.click("#addRoom")
            p.fill("#titleInput", "Second")
            p.click("#create .primary")
            p.wait_for_function(
                "heading.textContent==='Second' && !saveSettings.disabled"
            )
            assert p.request.get(admin.PANEL + "/room-events").status == 403
            assert (
                p.request.post(admin.PANEL + "/sticker-test", data="开心").status == 403
            )
            p.click('nav [data-tab="6"]')
            p.fill("#probeText", "好开心")
            p.click("#runProbe")
            p.wait_for_function(
                "document.querySelector('#probeResults img')?.naturalWidth>0"
            )
            assert "文字匹配分" in p.inner_text("#probeResults")
            assert not rooms.rooms[2].events and not rooms.rooms[2].recent
            assert not chat.page(2)[0]
            p.click('nav [data-tab="4"]')
            assert p.input_value("#pictureGap") == "0"
            p.locator("#rooms button").first.click()
            p.wait_for_function("!saveSettings.disabled && pictureGap.value==='10'")
            assert p.locator("#availability").is_visible()
            p.click('nav [data-tab="0"]')
            assert len(chat.list_rooms()) == 2
            code = p.inner_text("#invite")
            assert len(code) == 14 and not p.locator("#rooms a").count()
            assert p.request.get(api).status == 404
            assert p.request.get(api + "/rooms").status == 401
            assert admin.admin_key not in p.request.get(admin.PANEL).text()
            html = (
                Path(__file__).resolve().parents[1] / "desktop/room.html"
            ).read_text("utf8")
            p.route(
                api + "/",
                lambda route: route.fulfill(
                    content_type="text/html; charset=utf-8", body=html
                ),
            )
            p.goto(api)
            p.click("#toggle")
            p.fill("#account", "tester")
            p.fill("#pass", "local-test-pass")
            p.fill("#nick", "Member")
            p.click("#go")
            p.click("#rename")
            p.get_by_text("tester", exact=True).wait_for()
            assert len(p.inner_text("#userNumber")) == 8
            p.click("#toggle")
            p.fill("#code", "https://example.org/#" + code)
            p.click("#enter")
            p.wait_for_function("joinError.textContent.includes('12')")
            p.fill("#code", code.lower())
            p.click("#enter")
            p.wait_for_function("state.textContent.includes('已同步')")
            key = p.evaluate("localStorage.fishSession")
            auth = {"X-Session": key, "X-Room": rooms.rooms[2].uuid}
            assert p.request.get(api + "/messages", headers=auth).status == 403
            assert (
                p.request.post(
                    api + "/messages",
                    headers=auth,
                    data={"body": "bad", "nonce": "0" * 24},
                ).status
                == 403
            )
            assert (
                p.request.post(api + "/join", headers=auth, data={"code": code}).status
                == 200
            )
            assert len(p.request.get(api + "/rooms", headers=auth).json()["rooms"]) == 1
            p.fill("#msg", "hello")
            p.click("#submitBtn")
            p.get_by_text("hello", exact=True).wait_for()
            assert len(chat.page(1)[0]) == 1 and not chat.page(2)[0]
            with chat.lock:
                nonce = chat.db.execute(
                    "SELECT nonce FROM messages WHERE room=1"
                ).fetchone()[0]
            sender = {"X-Session": key, "X-Room": rooms.rooms[1].uuid}
            for body, expected in [("hello", 200), ("changed", 409)]:
                assert (
                    p.request.post(
                        api + "/messages",
                        headers=sender,
                        data={"body": body, "nonce": nonce},
                    ).status
                    == expected
                )
            assert len(chat.page(1)[0]) == 1 and rooms.rooms[1].outbox.qsize() == 1
            assert p.request.get(api + "/image/2", headers=auth).status == 403
            auth["X-Room"] = rooms.rooms[1].uuid
            for kind in ("sticker", "image"):
                assert (
                    p.request.post(
                        api + "/messages",
                        headers=auth,
                        data={"body": "fake", "nonce": "a" * 24, kind: 1},
                    ).status
                    == 400
                )
            assert p.request.get(api + "/stickers", headers=auth).status == 404
            room = rooms.rooms[1]
            for mid in ("first", "second"):
                room.receive(
                    rooms.make_packet(
                        room.group, "test", "bot", "bot", "[sticker:1]", mid
                    )
                )
            p.wait_for_function("document.querySelector('.sticker')?.naturalWidth>0")
            assert len(chat.page(1)[0]) == 2
            assert p.request.get(api + "/image/2", headers=auth).status == 200
            with chat.lock:
                policy = {"pictureGap": 10}
                assert chat.media.choose(chat.db, "哈哈[sticker:1]", 1, policy) == (
                    "哈哈",
                    None,
                )
                assert chat.media.choose(chat.db, "[sticker:1]", 2, policy)[1]
            p.goto(admin.PANEL + "/#" + admin.admin_key)
            p.wait_for_function("memberCount.textContent==='1'")
            p.click('nav [data-tab="6"]')
            p.wait_for_function("traceList.textContent.includes('已发图')")
            assert "hello" not in p.inner_text("#traceList")
            for i in range(120):
                room.record("测试", str(i))
            hdr = {"X-Panel": admin.admin_key, "X-Room": room.uuid}
            trace = p.request.get(admin.PANEL + "/room-events", headers=hdr).json()
            assert len(trace["events"]) == 100 and trace["events"][-1]["detail"] == "20"
            hdr["X-Event-Version"] = trace["version"]
            assert (
                p.request.get(admin.PANEL + "/room-events", headers=hdr).json()[
                    "events"
                ]
                is None
            )
            room.record("已发图")
            p.fill("#probeText", "开心")
            p.click("#runProbe")
            p.wait_for_function("excluded.textContent.includes('单图冷却中')")
            p.click("#pauseLog")
            p.locator("#rooms button").last.click()
            p.wait_for_function("traceStatus.textContent.includes('暂无记录')")
            assert not p.input_value("#probeText") and not p.inner_text("#traceList")
            p.locator("#rooms button").first.click()
            p.wait_for_function("traceList.textContent.includes('已发图')")
            p.click('nav [data-tab="0"]')
            p.click("#galleryTab")
            assert p.input_value("#picList [name=minutes]") == "8"
            p.locator("#picList summary").click()
            p.fill("#picList [name=chance]", "50")
            p.fill("#picList [name=emotion]", "开心")
            p.fill("#picList [name=avoid]", "感到难过时")
            p.locator("#picList .secondary").click()
            p.wait_for_function(
                "document.querySelector('#picList .status').textContent==='已保存'"
            )
            p.fill("#pictureChance", "200")
            assert "没发过 100%" in p.inner_text("#picList .forecast")
            p.click("#setRate")
            p.wait_for_function("rateNote.textContent.includes('已保存')")
            assert chat.media.multiplier(chat.db) == 200
            p.fill("#pictureChance", "50")
            assert "没发过 25%" in p.inner_text("#picList .forecast")
            p.click("#setRate")
            p.wait_for_function("rateNote.textContent.includes('已保存')")
            with chat.lock:
                assert chat.media.multiplier(chat.db) == 50
                assert chat.media.catalog(chat.db)[0]["avoid"] == "感到难过时"
            p.locator("#picList input[type=checkbox]").uncheck()
            p.locator("#picList .secondary").click()
            p.wait_for_function("picStatus.textContent.includes('已启用 0')")
            with chat.lock:
                assert chat.media.choose(chat.db, "[表情:1]") == ("", None)
            assert p.request.get(api + "/image/2", headers=auth).status == 200

            def confirm(dialog):
                if dialog.type == "prompt":
                    dialog.accept(dialog.message.split("：")[-1])
                else:
                    dialog.accept()

            p.on("dialog", confirm)
            p.locator("#rooms button").first.click()
            p.click("#rotate")
            p.wait_for_function(
                "old=>document.querySelector('#invite').textContent!==old", arg=code
            )
            assert (
                p.request.post(api + "/join", headers=auth, data={"code": code}).status
                == 404
            )
            account = p.request.post(
                api + "/account",
                data={"cmd": "login", "login": "tester", "password": "local-test-pass"},
            ).json()
            auth = {"X-Session": account["key"], "X-Room": rooms.rooms[1].uuid}
            assert (
                p.request.get(api + "/messages", headers=auth).json()["rows"][0][3]
                == "hello"
            )
            p.goto(api)
            p.click("#back")
            p.locator("#joined button").first.click()
            p.get_by_text("hello", exact=True).wait_for()
            p.goto(admin.PANEL + "/#" + admin.admin_key)
            p.click("#userTab")
            p.get_by_text("tester", exact=True).wait_for()
            p.click("#userRows .danger")
            p.fill("#confirmId", account["uid"])
            p.click("#removeUser")
            p.wait_for_function("userRows.children.length===0")
            for device in [auth, sender]:
                assert p.request.get(api + "/messages", headers=device).status == 401
                assert p.request.get(api + "/image/2", headers=device).status == 403
            new_user = p.request.post(
                api + "/account",
                data={
                    "cmd": "register",
                    "login": "tester",
                    "password": "local-test-pass",
                    "nick": "new",
                },
            ).json()
            assert new_user["uid"] != account["uid"]
            assert not p.request.get(
                api + "/rooms", headers={"X-Session": new_user["key"]}
            ).json()["rooms"]
            assert chat.page(1)[0][0][1] == account["uid"]
            p.locator("#rooms button").last.click()
            p.click('nav [data-tab="3"]')
            p.fill("#contextCount", "42")
            p.remove_listener("dialog", confirm)
            p.once("dialog", lambda d: d.dismiss())
            p.locator("#rooms button").first.click()
            assert (
                p.inner_text("#heading") == "Second"
                and p.input_value("#contextCount") == "42"
            )
            p.on("dialog", confirm)
            p.locator("#rooms button").first.click()
            p.wait_for_function(
                "!saveSettings.disabled && heading.textContent==='朋友群'"
            )
            p.click('nav [data-tab="5"]')
            p.click("#resetBot")
            p.wait_for_function("settingsNotice.textContent.includes('已清空')")
            p.click("#deleteBot")
            p.wait_for_function(
                "heading.textContent==='Second' && !saveSettings.disabled"
            )
            p.click('nav [data-tab="5"]')
            p.click("#deleteBot")
            p.locator("#firstRoom").wait_for()
            p.click("#modelTab")
            p.locator("#vecEnabled").wait_for()
            p.click("#addRoom")
            p.fill("#titleInput", "新房间")
            p.click("#create .primary")
            p.wait_for_function(
                "heading.textContent==='新房间' && !saveSettings.disabled"
            )
            assert not errors, errors
            browser.close()
    finally:
        for server in (panel, chat_server):
            server.shutdown()
            server.server_close()
        chat.db.close()
print("PC management, registration, room and user checks OK")
