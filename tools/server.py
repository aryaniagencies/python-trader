#!/usr/bin/env python3
"""Run the app on your own Linux server, without Cloudflare. Python 3.11+, standard library only.

The server's public IP must be the static IP registered with Zerodha. Orders go out directly (no relay).
Needs config/secrets.json with PUBLIC_URL added, and an HTTPS proxy (e.g. Caddy) in front.
"""
import asyncio, json, os, pathlib, sys, threading, types, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src")]


class Response:
    def __init__(self, body="", status=200, headers=None):
        self.body, self.status, self.headers = body, status, headers or {}


class _Fetched:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def text(self):
        return self._body


async def fetch(url, method="GET", headers=None, body=None):
    def go():
        request = urllib.request.Request(url, body.encode() if body else None, headers or {}, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as res:
                return _Fetched(res.status, res.read().decode())
        except urllib.error.HTTPError as e:
            return _Fetched(e.code, e.read().decode())
    return await asyncio.to_thread(go)


class Base:
    def __init__(self, ctx=None, env=None):
        self.ctx, self.env = ctx, env


# Stand-ins for the few Cloudflare objects the app uses.
sys.modules["workers"] = types.SimpleNamespace(
    Response=Response, fetch=fetch, WorkerEntrypoint=Base, DurableObject=Base)

import entry  # noqa: E402


class Storage(dict):
    """Key/value store, saved to disk so tokens and the double-submit guard survive restarts."""

    def __init__(self, path=None):
        self.path = path
        super().__init__(json.loads(path.read_text()) if path and path.exists() else {})

    async def get(self, key):
        return dict.get(self, key)

    async def put(self, key, value):
        self[key] = value
        if self.path:
            temp = self.path.with_suffix(".tmp")
            with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                json.dump(self, f)
            os.replace(temp, self.path)


def serve(settings, public_url, port, store_path=None):
    store = entry.Store(types.SimpleNamespace(storage=Storage(store_path)))
    env = types.SimpleNamespace(**settings)
    env.STORE = types.SimpleNamespace(idFromName=lambda name: name, get=lambda _id: store)
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    static = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
              "/style.css": ("style.css", "text/css")}
    security = {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'",
                "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}

    class App(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, fmt, *args):  # keep request tokens out of the logs
            print(self.command, self.path.split("?")[0], args[1] if len(args) > 1 else "")

        def handle_any(self):
            path = self.path.split("?")[0]
            if path.startswith(("/api/", "/auth/")):
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= 65536:
                    return self.send_error(413)
                body = self.rfile.read(length).decode()
                # Client IP as seen by our own proxy (it is the last entry), never a client-sent value.
                ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[-1].strip()
                del self.headers["CF-Connecting-IP"]
                self.headers["CF-Connecting-IP"] = ip

                class Request:
                    url = public_url + self.path
                    method, headers = self.command, self.headers

                    async def text(_):
                        return body

                res = asyncio.run_coroutine_threadsafe(entry.Default(env=env).fetch(Request()), loop).result()
                status, headers, data = res.status, res.headers, res.body.encode()
            elif path in static:
                name, kind = static[path]
                status, headers = 200, {"Content-Type": kind + "; charset=utf-8", **security}
                data = (ROOT / "public" / name).read_bytes()
            else:
                return self.send_error(404)
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = handle_any

    ThreadingHTTPServer(("127.0.0.1", port), App).serve_forever()


if __name__ == "__main__":
    config = json.loads((ROOT / "config/secrets.json").read_text())
    public = str(config.get("PUBLIC_URL", "")).rstrip("/")
    if not public.startswith("https://"):
        raise SystemExit('Add "PUBLIC_URL": "https://your.domain" to config/secrets.json')
    if any(str(v).startswith("change-me") for v in config.values()):
        raise SystemExit("Replace the change-me values in config/secrets.json")
    settings = {"KITE_API": "https://api.kite.trade", "KITE_LOGIN": "https://kite.zerodha.com/connect/login",
                **config, "RELAY_URL": "", "DIRECT_ORDERS": "yes"}
    (ROOT / "data").mkdir(mode=0o700, exist_ok=True)
    print(f"LIVE: {public}  (listening on 127.0.0.1:8788)")
    serve(settings, public, 8788, ROOT / "data/store.json")
