import json
import secrets
import time
from http.server import BaseHTTPRequestHandler

import httpx


class Gateway(BaseHTTPRequestHandler):
    """Route approved requests to the configured providers without exposing API keys."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        vector = self.server.vector if self.path == "/v1/embeddings" else None
        if (
            not vector and self.path != "/v1/chat/completions"
        ) or not secrets.compare_digest(auth, "Bearer " + self.server.token):
            return self.send_error(403)
        room = None
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 4000000:
                return self.send_error(413)
            payload = json.loads(self.rfile.read(size))
            if vector:
                url, model, key = vector
                values = payload.get("input")
                if not isinstance(values, (str, list)):
                    return self.send_error(400)
                payload = {
                    "model": model,
                    "input": values,
                    "encoding_format": "float",
                    "dimensions": 1024,
                }
            else:
                url, key = "https://api.deepseek.com/chat/completions", self.server.key
                payload["model"] = "deepseek-v4-flash"
                room = self.server.search.inject(payload)
            started = time.monotonic()
            with httpx.stream(
                "POST",
                url,
                trust_env=False,
                headers={"Authorization": "Bearer " + key},
                json=payload,
                timeout=90,
            ) as r:
                print(
                    "Qwen HTTP" if vector else "DeepSeek HTTP",
                    r.status_code,
                    flush=True,
                )
                self.send_response(r.status_code)
                self.send_header(
                    "Content-Type", r.headers.get("Content-Type", "application/json")
                )
                self.end_headers()
                for chunk in r.iter_bytes():
                    self.wfile.write(chunk)
                if room:
                    room.record(
                        "对话模型请求",
                        f"HTTP {r.status_code}",
                        ms=round((time.monotonic() - started) * 1000),
                    )
        except (httpx.HTTPError, OSError, TypeError, ValueError, AttributeError) as exc:
            if room:
                room.record("模型连接异常", type(exc).__name__)
            print("模型连接异常", type(exc).__name__, flush=True)
            self.close_connection = True
