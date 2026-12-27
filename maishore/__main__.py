import argparse
import os
import secrets
import socket
import subprocess
import sys
import threading
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx

from . import chat, retrieval, settings, timing
from .admin import Panel, RoomServer, admin_key
from .gateway import Gateway
from .paths import APP, HOME, PANEL
from .rooms import WORK, RoomChat, prepare


def main():
    import win32api
    import win32crypt
    import win32job

    parser = argparse.ArgumentParser()
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-sticker-vectors", action="store_true")
    args = parser.parse_args()
    panel_file = HOME / "pc/admin.dpapi"
    if not args.no_browser:
        try:
            if httpx.get(PANEL, timeout=1, trust_env=False).status_code == 200:
                saved = win32crypt.CryptUnprotectData(
                    panel_file.read_bytes(), None, None, None, 0
                )[1].decode()
                webbrowser.open(PANEL + "/#" + saved)
                return
        except httpx.HTTPError:
            pass
    (HOME / "pc").mkdir(parents=True, exist_ok=True)
    chat.initialize(HOME / "pc/rooms.sqlite3")
    key = os.getenv("DEEPSEEK_API_KEY")
    saved_key = Path(os.environ["LOCALAPPDATA"]) / "ChatAI/deepseek.dpapi"
    if not key and not saved_key.is_file():
        import getpass

        key = getpass.getpass("DeepSeek API Key (仅本次运行): ").strip()
        if not key:
            raise SystemExit("未配置 DeepSeek 密钥")
    if not key:
        raw = saved_key.read_text("ascii")
        key = win32crypt.CryptUnprotectData(bytes.fromhex(raw), None, None, None, 0)[
            1
        ].decode("utf-16-le")
    with (
        ThreadingHTTPServer(("127.0.0.1", 19354), Gateway) as gateway,
        RoomServer(("127.0.0.1", 19352), Panel) as admin,
        RoomServer(("127.0.0.1", 19351), RoomChat) as server,
    ):
        with socket.socket() as check:
            check.bind(("127.0.0.1", 19353))
        panel_file.write_bytes(
            win32crypt.CryptProtectData(admin_key.encode(), None, None, None, None, 0)
        )
        timing.install()
        timing.install_reply_check()
        gateway.token = prepare()
        gateway.key = key
        admin.vector = gateway.vector = settings.vector_config(HOME)
        admin.search = gateway.search = retrieval.Search(
            None if args.no_sticker_vectors else gateway.vector
        )
        gateway.search.start()
        (HOME / "pc/pid").write_text(str(os.getpid()), "ascii")
        job = win32job.CreateJobObject(None, "dafeiyu-" + secrets.token_hex(16))
        conf = win32job.QueryInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation
        )
        conf["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        win32job.SetInformationJobObject(
            job, win32job.JobObjectExtendedLimitInformation, conf
        )
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        with (HOME / "engine.log").open("a", encoding="utf8") as log:
            env = dict(
                os.environ,
                NO_PROXY="localhost,127.0.0.1",
                MAIBOT_INSTANCE_DIR=str(WORK),
            )
            env.pop("DEEPSEEK_API_KEY", None)
            proc = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-u", "bot.py"],
                cwd=APP,
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                env=env,
            )
            for srv in (gateway, admin):
                threading.Thread(target=srv.serve_forever, daemon=True).start()

            print(
                "MaiShore",
                PANEL,
                "千问向量已启用" if gateway.vector else "向量关闭",
                "· Ctrl+C 停止",
                flush=True,
            )
            if not args.no_browser:
                webbrowser.open(PANEL + "/#" + admin_key)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                proc.terminate()


if __name__ == "__main__":
    main()
