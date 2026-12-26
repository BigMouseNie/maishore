"""Local annotation workflow with disposable files and no chat server."""

import json
import shutil
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maishore import labeler

with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    src = labeler.WEB / "avatar.jpg"
    shutil.copyfile(src, folder / "before.jpg")
    with ThreadingHTTPServer(("127.0.0.1", 0), labeler.Handler) as srv:
        srv.host = f"127.0.0.1:{srv.server_port}"
        srv.lib = labeler.Library(folder)
        srv.lock = threading.RLock()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge")
            p = browser.new_page()
            p.set_default_timeout(5000)
            errors = []
            p.on("pageerror", lambda err: errors.append(err.message))
            p.goto("http://" + srv.host)
            p.locator("#hero").wait_for()
            assert p.locator("#hero").evaluate(
                "async img=>{await img.decode();return img.naturalWidth>0}"
            )
            p.fill("#name", "开心")
            p.fill("#label", "分享喜讯")
            p.select_option("#preset", "rare")
            expect(p.locator("#status")).to_have_text("草稿已保存")
            p.reload()
            expect(p.locator("#name")).to_have_value("开心")
            assert p.input_value("#cooldown") == "180"
            p.set_input_files("#files", src)
            expect(p.locator("#status")).to_contain_text("已加入")
            assert p.locator("#strip button").count() == 1
            p.click("#confirm")
            expect(p.locator("#flag")).to_have_text("已确认")
            p.evaluate("""async()=>{
             const d=new DataTransfer(), blob=await new Promise(r=>{
               const c=document.createElement('canvas');c.width=12;c.height=12;c.toBlob(r)
             })
             d.items.add(new File([blob],'another.png',{type:'image/png'}))
             window.dispatchEvent(new DragEvent('drop',{dataTransfer:d}))
            }""")
            expect(p.locator("#strip button")).to_have_count(2)
            p.fill("#name", "第二张")
            p.fill("#label", "测试")
            p.select_option("#preset", "last")
            p.keyboard.press("Control+Enter")
            expect(p.locator("#progress")).to_contain_text("2 / 2")
            with p.expect_download() as wait:
                p.click("#download")
            result = json.loads(wait.value.path().read_text("utf8"))
            assert len(result["items"]) == 2
            assert all(
                i["confirmed"] and i["cooldown"] == 180
                for i in result["items"].values()
            )
            assert not errors, errors
            browser.close()
        srv.shutdown()
    assert (folder / "开心.jpg").read_bytes() == src.read_bytes()
    (folder / "开心.jpg").rename(folder / "after.jpg")
    lib = labeler.Library(folder)
    assert lib.records[labeler.digest(src.read_bytes())]["name"] == "开心"
    assert lib.records[labeler.digest(src.read_bytes())]["file"] == "after.jpg"
print("Annotation, autosave, reuse, drag, rename and export OK")
